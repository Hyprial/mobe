#![cfg(feature = "native-tailcat")]
//! Live 5-journey mobile E2E test against real Stack A daemons, sidecars, and labrelay.
//!
//! Decisions (W4c feat/mobile-packaging-verify, 2026-12-07):
//! - Marked `#[ignore]` and gated on `MOBE_LIVE_MOBILE_E2E=1` + `MOBE_E2E_CONFIG`
//!   so offline unit tests never spawn daemons or touch relays.
//! - Exercises real `MobileController` + WP5 `TailcatMobileTransport` with a thin
//!   reply-drop fault wrapper only for Journey 3, while driving PC-A/PC-B via
//!   real `mobe` CLI invocations, and emits a redacted JSON evidence report.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use mobe_client_core::{
    derive_client_keypair, parse_intro_carrier, AtomicJsonStore, CursorKey, CursorStore,
    FramedStream, OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport,
    WIRE_VERSION,
};
use mobe_mobile_bridge::{
    BridgeError, InMemoryVault, MobileController, MobileControllerConfig, PublicDescriptor,
    ReconcileSummary, SecretVault, ShellState, TailcatMobileClient, TailcatMobileStream,
    TailcatMobileTransport,
};
use serde::Deserialize;
use serde_json::{json, Map, Value};

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct PcSpec {
    home: PathBuf,
    agent_uri: String,
    owner_scope: String,
    owner_uri: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct LiveE2eConfig {
    python_exe: PathBuf,
    python_path: PathBuf,
    work_dir: PathBuf,
    pc_a: PcSpec,
    pc_b: PcSpec,
}

#[derive(Clone)]
struct FaultTx {
    inner: TailcatMobileTransport,
    drop_next: Arc<AtomicBool>,
}

impl FaultTx {
    fn new() -> Self {
        Self {
            inner: TailcatMobileTransport::new(false, Duration::from_secs(15)),
            drop_next: Arc::new(AtomicBool::new(false)),
        }
    }
    fn arm(&self) {
        self.drop_next.store(true, Ordering::Release);
    }
}

struct FaultClient(TailcatMobileClient, Arc<AtomicBool>);
struct FaultStream(TailcatMobileStream, Arc<AtomicBool>, bool);

impl TunnelTransport for FaultTx {
    type Client = FaultClient;
    fn open(&self, p: &OpenParams) -> Result<Self::Client, TransportError> {
        Ok(FaultClient(
            self.inner.open(p)?,
            Arc::clone(&self.drop_next),
        ))
    }
}
impl TunnelClient for FaultClient {
    type Stream = FaultStream;
    fn dial(&self, port: u16, ms: u64) -> Result<Self::Stream, TransportError> {
        Ok(FaultStream(
            self.0.dial(port, ms)?,
            Arc::clone(&self.1),
            false,
        ))
    }
    fn close(&mut self) -> Result<(), TransportError> {
        self.0.close()
    }
}
impl TunnelStream for FaultStream {
    fn read(&mut self, buf: &mut [u8], ms: u64) -> Result<usize, TransportError> {
        if self.2 {
            self.2 = false;
            thread::sleep(Duration::from_millis(350));
            let _ = self.0.close();
            return Err(TransportError::Timeout);
        }
        self.0.read(buf, ms)
    }
    fn write(&mut self, buf: &[u8], ms: u64) -> Result<usize, TransportError> {
        let n = self.0.write(buf, ms)?;
        if buf.windows(12).any(|w| w == b"message.send") && self.1.swap(false, Ordering::AcqRel) {
            self.2 = true;
        }
        Ok(n)
    }
    fn close_write(&mut self) -> Result<(), TransportError> {
        self.0.close_write()
    }
    fn close(&mut self) -> Result<(), TransportError> {
        self.0.close()
    }
}

type Ctrl<T> = MobileController<T, InMemoryVault, AtomicJsonStore>;

fn cli(cfg: &LiveE2eConfig, home: &Path, args: &[&str]) -> Value {
    let out = Command::new(&cfg.python_exe)
        .args(["-m", "mobe.cli"])
        .args(args)
        .env("MOBE_HOME", home)
        .env("PYTHONPATH", &cfg.python_path)
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("NO_PROXY", "127.0.0.1,localhost,::1")
        .env_remove("HTTP_PROXY")
        .env_remove("HTTPS_PROXY")
        .env_remove("http_proxy")
        .env_remove("https_proxy")
        .output()
        .unwrap();
    let s = String::from_utf8_lossy(&out.stdout);
    assert!(
        out.status.success(),
        "cli {args:?}: {s}\n{}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_str(&s).unwrap()
}

fn redact(v: &Value) -> Value {
    match v {
        Value::Object(m) => Value::Object(
            m.iter()
                .map(|(k, x)| {
                    let lo = k.to_ascii_lowercase();
                    let nv = if lo.contains("bearer")
                        || lo.contains("secret")
                        || lo.contains("token")
                        || lo == "address"
                    {
                        x.as_str().map_or(json!("<redacted>"), |s| {
                            json!(format!("<redacted len={}>", s.len()))
                        })
                    } else {
                        redact(x)
                    };
                    (k.clone(), nv)
                })
                .collect::<Map<_, _>>(),
        ),
        Value::Array(a) => Value::Array(a.iter().map(redact).collect()),
        other => other.clone(),
    }
}

fn read_redacted(p: &Path) -> Value {
    redact(&serde_json::from_str(&fs::read_to_string(p).unwrap()).unwrap())
}

fn assert_no_plaintext(dir: &Path, secrets: &[&str]) {
    for e in fs::read_dir(dir).unwrap() {
        let p = e.unwrap().path();
        if p.is_file() {
            let t = fs::read_to_string(&p).unwrap_or_default();
            for s in secrets {
                assert!(!s.is_empty() && !t.contains(s), "secret in {}", p.display());
            }
        }
    }
}

fn ok_conn(st: ShellState, host: &str) -> (PublicDescriptor, Option<ReconcileSummary>) {
    match st {
        ShellState::Connected {
            target_host,
            descriptor,
            last_reconcile,
            ..
        } => {
            assert_eq!(target_host, host);
            (descriptor, last_reconcile)
        }
        other => panic!("expected Connected({host}), got {other:?}"),
    }
}

fn call_ok<T: TunnelTransport + Clone>(c: &Ctrl<T>, h: &str, g: &str, m: &str, p: Value) -> Value {
    c.invoke(h, g, m, p).unwrap()
}

fn call_err<T: TunnelTransport + Clone>(
    c: &Ctrl<T>,
    h: &str,
    g: &str,
    m: &str,
    p: Value,
) -> BridgeError {
    c.invoke(h, g, m, p).unwrap_err()
}

fn raw_wire(intro_raw: &str, master: &[u8; 32], frames: &[Value]) -> Vec<Value> {
    let i = parse_intro_carrier(intro_raw).unwrap();
    let mut c = TailcatMobileTransport::default()
        .open(&OpenParams {
            address: i.address,
            master_private: *master,
            expected_server_public: i.server_public,
            timeout_ms: 15_000,
        })
        .unwrap();
    let mut f = FramedStream::new(c.dial(i.port, 15_000).unwrap());
    let out = frames
        .iter()
        .map(|msg| {
            f.write_frame(&serde_json::to_vec(msg).unwrap(), 15_000)
                .unwrap();
            serde_json::from_str(&f.read_frame(15_000).unwrap()).unwrap()
        })
        .collect();
    let _ = f.close();
    let _ = c.close();
    out
}

fn hist_len(cfg: &LiveE2eConfig, pc: &PcSpec, conv: &str) -> usize {
    cli(
        cfg,
        &pc.home,
        &[
            "message",
            "history",
            "--from",
            &pc.owner_uri,
            "--conversation",
            conv,
            "--limit",
            "100",
            "--json",
        ],
    )["entries"]
        .as_array()
        .map_or(0, Vec::len)
}

fn pair_host<T: TunnelTransport + Clone>(
    cfg: &LiveE2eConfig,
    pc: &PcSpec,
    ctrl: &Ctrl<T>,
    vault: &InMemoryVault,
    label: &str,
    dev: &str,
) -> (String, String, PublicDescriptor, Option<ReconcileSummary>) {
    let pair = cli(cfg, &pc.home, &["mobile", "pair", "--json"]);
    let (h, sc, ir) = (
        pair["targetHost"].as_str().unwrap().to_string(),
        pair["shortCode"].as_str().unwrap(),
        pair["introCode"].as_str().unwrap(),
    );
    let intro = parse_intro_carrier(ir).unwrap();
    ctrl.import_intro(ir, Some(label)).unwrap();
    ctrl.start_pairing(Some(&h), sc, dev).unwrap();
    let pk = derive_client_keypair(
        &vault.get_or_create_master_key().unwrap(),
        &intro.server_public,
    )
    .unwrap()
    .public_nodekey();
    cli(cfg, &pc.home, &["mobile", "confirm", &pk, "--json"]);
    let (desc, rec) = ok_conn(ctrl.poll_pairing().unwrap(), &h);
    (h, pk, desc, rec)
}

#[test]
#[ignore]
fn live_five_journeys_against_real_stack_a() {
    assert_eq!(std::env::var("MOBE_LIVE_MOBILE_E2E").as_deref(), Ok("1"));
    let cfg: LiveE2eConfig = serde_json::from_str(
        &fs::read_to_string(std::env::var("MOBE_E2E_CONFIG").unwrap()).unwrap(),
    )
    .unwrap();
    let (p1, p2, hj) = (
        cfg.work_dir.join("p1"),
        cfg.work_dir.join("p2"),
        cfg.work_dir.join("hj"),
    );
    for d in [&p1, &p2, &hj] {
        fs::create_dir_all(d).unwrap();
    }

    let tx = FaultTx::new();
    let v1 = InMemoryVault::new();
    let ctrl = Ctrl::open_in_dir(
        tx.clone(),
        v1.clone(),
        &p1,
        MobileControllerConfig::default(),
    )
    .unwrap();

    let pa = cli(&cfg, &cfg.pc_a.home, &["mobile", "pair", "--json"]);
    let (ha, sca, ira) = (
        pa["targetHost"].as_str().unwrap().to_string(),
        pa["shortCode"].as_str().unwrap().to_string(),
        pa["introCode"].as_str().unwrap().to_string(),
    );
    let ia = parse_intro_carrier(&ira).unwrap();
    let intro_err = ctrl
        .start_pairing(Some(&ha), &sca, "W4c Phone")
        .unwrap_err();
    assert_eq!(intro_err.code, "INTRO_REQUIRED");
    let st0 = cli(&cfg, &cfg.pc_a.home, &["mobile", "status", "--json"]);
    assert!(
        st0["pending"]["clientPublic"].is_null() && st0["pending"]["installationName"].is_null()
    );

    ctrl.import_intro(&ira, Some("PC-A")).unwrap();
    assert_no_plaintext(&p1, &[&ia.address]);
    assert!(matches!(
        ctrl.start_pairing(Some(&ha), &sca, "W4c Phone").unwrap(),
        ShellState::PairingPending { .. }
    ));
    let m1 = v1.get_or_create_master_key().unwrap();
    let p1_pub = derive_client_keypair(&m1, &ia.server_public)
        .unwrap()
        .public_nodekey();
    let st1 = cli(&cfg, &cfg.pc_a.home, &["mobile", "status", "--json"]);
    assert_eq!(
        (
            st1["pending"]["status"].as_str(),
            st1["pending"]["installationName"].as_str(),
            st1["pending"]["clientPublic"].as_str()
        ),
        (
            Some("PENDING_CONFIRM"),
            Some("W4c Phone"),
            Some(p1_pub.as_str())
        )
    );
    assert!(
        matches!(
            ctrl.poll_pairing().unwrap(),
            ShellState::PairingPending { .. }
        ) && v1.load_bearer(&ha).unwrap().is_none()
    );

    let hjc = Ctrl::open_in_dir(
        TailcatMobileTransport::default(),
        InMemoryVault::new(),
        &hj,
        MobileControllerConfig::default(),
    )
    .unwrap();
    hjc.import_intro(&ira, Some("PC-A")).unwrap();
    let hj_err = hjc.start_pairing(Some(&ha), &sca, "Hijacker").unwrap_err();
    assert_eq!(hj_err.code, "CALLER_NOT_AUTHORIZED");
    assert_eq!(
        cli(&cfg, &cfg.pc_a.home, &["mobile", "status", "--json"])["pending"]["clientPublic"],
        p1_pub
    );

    assert_eq!(
        cli(
            &cfg,
            &cfg.pc_a.home,
            &["mobile", "confirm", &p1_pub, "--json"]
        )["status"],
        "confirmed"
    );
    let (da, _) = ok_conn(ctrl.poll_pairing().unwrap(), &ha);
    let b1 = v1.load_bearer(&ha).unwrap().unwrap();
    assert_eq!(b1.len(), 43);
    assert_no_plaintext(&p1, &[&ia.address, &b1]);
    let acc_confirm = read_redacted(&cfg.pc_a.home.join("state/mobile-access.json"));

    ctrl.disconnect_host().unwrap();
    let rep_err = hjc.start_pairing(Some(&ha), &sca, "Replay").unwrap_err();
    assert_eq!(rep_err.code, "PREVIEW_EXPIRED");
    let ga = ok_conn(ctrl.connect_host(&ha).unwrap(), &ha).0.generation;

    assert!(
        da.catalog_digest.starts_with("sha256:")
            && da.capabilities.iter().any(|c| c == "method-metadata-v1")
            && da
                .methods
                .iter()
                .any(|m| m.name == "conversations.get" && m.callable && !m.mutates)
            && da.owner_scope == cfg.pc_a.owner_scope
    );
    for (name, mutates) in [("agent.list", false), ("auth.logout", true)] {
        assert!(da
            .methods
            .iter()
            .any(|m| m.name == name && m.mutates == mutates));
    }
    assert!(
        da.verified_writes.iter().any(|m| m == "message.send")
            && da.verified_writes.iter().any(|m| m == "conversations.post")
    );
    assert_eq!(
        call_ok(&ctrl, &ha, &ga, "daemon.status", json!({}))["running"],
        true
    );

    let ca = call_ok(&ctrl, &ha, &ga, "conversations.list", json!({"limit": 10}))["conversations"]
        [0]["conversationId"]
        .as_str()
        .unwrap()
        .to_string();
    let head = call_ok(
        &ctrl,
        &ha,
        &ga,
        "conversations.history",
        json!({"conversationId": ca, "mode": "tail", "limit": 20}),
    )["headCursor"]
        .as_str()
        .unwrap()
        .to_string();
    cli(
        &cfg,
        &cfg.pc_a.home,
        &[
            "message",
            "send",
            "--from",
            &cfg.pc_a.owner_uri,
            "--to",
            &cfg.pc_a.agent_uri,
            "--summary",
            "delta",
            "--json",
            "delta-pc-a",
        ],
    );
    let delta_n = call_ok(
        &ctrl,
        &ha,
        &ga,
        "conversations.history",
        json!({"conversationId": ca, "mode": "after", "cursor": head, "limit": 20}),
    )["entries"]
        .as_array()
        .unwrap()
        .len();
    assert_eq!(delta_n, 1);

    CursorStore::open(AtomicJsonStore::new(p1.join("history-cursors.json")))
        .unwrap()
        .advance(
            CursorKey::history(&cfg.pc_a.owner_scope, &ha, &ca),
            "bad-cursor".into(),
            1,
            1,
        )
        .unwrap();
    drop(ctrl);

    let pre_t = hist_len(&cfg, &cfg.pc_a, &ca);
    let tmp = raw_wire(
        &ira,
        &m1,
        &[
            json!({"wire": WIRE_VERSION, "type": "hello", "requestId": "h_tamper0000000000000001", "interfaceVersion": 1, "targetHost": ha, "bearer": b1}),
            json!({"wire": WIRE_VERSION, "type": "request", "requestId": "r_spoof_actor00000000001", "method": "conversations.list", "params": {"actor": "user:evil"}}),
            json!({"wire": WIRE_VERSION, "type": "request", "requestId": "r_spoof_from000000000001", "method": "conversations.list", "params": {"from": "user:evil"}}),
            json!({"wire": WIRE_VERSION, "type": "request", "requestId": "r_spoof_owner00000000001", "method": "conversations.list", "params": {"owner": "evil"}}),
            json!({"wire": WIRE_VERSION, "type": "request", "requestId": "r_tamper0000000000000001", "method": "message.send", "revision": format!("sha256:{}", "f".repeat(64)), "operationKey": "TamperRevisionOpKey000000000000000000000001", "params": {"to": [cfg.pc_a.agent_uri], "message": "blocked", "summary": "tampered", "idempotencyKey": "TamperRevisionOpKey000000000000000000000001"}}),
        ],
    );
    assert_eq!(tmp[0]["ok"], true);
    let legacy = tmp[0]["methods"].as_array().unwrap();
    assert_eq!(legacy.len(), 8);
    assert!(legacy.iter().any(|m| m["name"] == "conversations.get"));
    assert!(legacy
        .iter()
        .all(|m| m["name"] != "agent.list" && m["name"] != "auth.logout"));
    for r in &tmp[1..=3] {
        assert_eq!(
            (r["code"].as_str(), r["dispatch"].as_str()),
            (Some("INVALID_ARGUMENT"), Some("not-dispatched"))
        );
    }
    assert_eq!(
        (tmp[4]["code"].as_str(), tmp[4]["dispatch"].as_str()),
        (Some("VERSION_MISMATCH"), Some("not-dispatched"))
    );
    assert_eq!(hist_len(&cfg, &cfg.pc_a, &ca), pre_t);

    let ctrl = Ctrl::open_in_dir(
        tx.clone(),
        v1.clone(),
        &p1,
        MobileControllerConfig::default(),
    )
    .unwrap();
    let ga = ok_conn(ctrl.connect_host(&ha).unwrap(), &ha).0.generation;
    let rec_n = call_ok(
        &ctrl,
        &ha,
        &ga,
        "conversations.history",
        json!({"conversationId": ca, "mode": "after", "limit": 20}),
    )["entries"]
        .as_array()
        .unwrap()
        .len();
    assert!(rec_n >= 2);
    let e = call_err(&ctrl, &ha, &ga, "unknown.method", json!({}));
    assert_eq!(
        (e.code.as_str(), e.dispatch.as_str()),
        ("METHOD_NOT_FOUND", "not-dispatched")
    );
    for f in ["actor", "from", "owner"] {
        assert_eq!(
            call_err(&ctrl, &ha, &ga, "conversations.list", json!({f: "u.evil"})).dispatch,
            "not-dispatched"
        );
    }

    let pre_j3 = hist_len(&cfg, &cfg.pc_a, &ca);
    tx.arm();
    let drop_e = call_err(
        &ctrl,
        &ha,
        &ga,
        "message.send",
        json!({"to": [cfg.pc_a.agent_uri], "message": "j3-drop", "summary": "j3"}),
    );
    assert_eq!(
        (drop_e.code.as_str(), drop_e.dispatch.as_str()),
        ("IPC_TIMEOUT", "unknown")
    );
    assert!(matches!(
        ctrl.shell_state(),
        ShellState::Disconnected { .. }
    ));
    let stale_j3 = call_err(&ctrl, &ha, &ga, "daemon.status", json!({}));
    assert_eq!(stale_j3.code, "BACKEND_CONNECTION_RETIRED");
    let l_before = read_redacted(&p1.join("write-ledger.json"));
    assert_eq!(hist_len(&cfg, &cfg.pc_a, &ca), pre_j3 + 1);

    let (dj3, rj3) = ok_conn(ctrl.connect_host(&ha).unwrap(), &ha);
    let rj3 = rj3.unwrap();
    assert_eq!((rj3.settled_count, rj3.still_unknown_count), (1, 0));
    let l_after = read_redacted(&p1.join("write-ledger.json"));
    assert_eq!(hist_len(&cfg, &cfg.pc_a, &ca), pre_j3 + 1);

    tx.arm();
    assert_eq!(
        call_err(
            &ctrl,
            &ha,
            &dj3.generation,
            "message.send",
            json!({"to": [cfg.pc_a.agent_uri], "message": "j4-pending", "summary": "j4"})
        )
        .dispatch,
        "unknown"
    );
    let (hb, _, db, rb) = pair_host(&cfg, &cfg.pc_b, &ctrl, &v1, "PC-B", "W4c Phone");
    if let Some(r) = &rb {
        assert_eq!((r.settled_count, r.still_unknown_count), (0, 0));
    }
    let stale_a = call_err(&ctrl, &ha, &dj3.generation, "daemon.status", json!({}));
    assert_eq!(stale_a.code, "BACKEND_CONNECTION_RETIRED");
    let cb = call_ok(
        &ctrl,
        &hb,
        &db.generation,
        "conversations.list",
        json!({"limit": 10}),
    )["conversations"][0]["conversationId"]
        .as_str()
        .unwrap()
        .to_string();
    assert_ne!(ca, cb);

    let r_back = ok_conn(ctrl.switch_host(&ha).unwrap(), &ha).1.unwrap();
    assert_eq!(r_back.settled_count, 1);
    let stale_b = call_err(&ctrl, &hb, &db.generation, "daemon.status", json!({}));
    assert_eq!(stale_b.code, "BACKEND_CONNECTION_RETIRED");
    let pca_ok = cli(&cfg, &cfg.pc_a.home, &["daemon", "status", "--json"])["ok"]
        .as_bool()
        .unwrap();
    assert!(
        pca_ok
            && read_redacted(&cfg.pc_a.home.join("settings.json"))["homeAccount"]["owner"]
                == "alice"
    );

    ctrl.disconnect_host().unwrap();
    let v2 = InMemoryVault::new();
    let ph2 = Ctrl::open_in_dir(
        TailcatMobileTransport::default(),
        v2.clone(),
        &p2,
        MobileControllerConfig::default(),
    )
    .unwrap();
    let (_, p2_pub, _, _) = pair_host(&cfg, &cfg.pc_a, &ph2, &v2, "PC-A", "W4c Phone 2");
    ph2.disconnect_host().unwrap();
    let acc_pre = read_redacted(&cfg.pc_a.home.join("state/mobile-access.json"));

    let gj5 = ok_conn(ctrl.connect_host(&ha).unwrap(), &ha).0.generation;
    assert_eq!(
        cli(
            &cfg,
            &cfg.pc_a.home,
            &["mobile", "revoke", "--client-public", &p1_pub, "--json"]
        )["revoked"],
        true
    );
    let acc_post = read_redacted(&cfg.pc_a.home.join("state/mobile-access.json"));

    let rev_e = call_err(&ctrl, &ha, &gj5, "daemon.status", json!({}));
    assert!(
        rev_e.code == "CALLER_NOT_AUTHORIZED"
            && rev_e.revoked
            && v1.load_bearer(&ha).unwrap().is_none()
            && matches!(ctrl.shell_state(), ShellState::Unpaired { .. })
    );
    let old_b = raw_wire(
        &ira,
        &m1,
        &[
            json!({"wire": WIRE_VERSION, "type": "hello", "requestId": "h_revoked000000000000001", "interfaceVersion": 1, "targetHost": ha, "bearer": b1}),
        ],
    );
    assert_eq!(
        (
            old_b[0]["code"].as_str(),
            old_b[0]["data"]["reason"].as_str()
        ),
        (Some("CALLER_NOT_AUTHORIZED"), Some("binding-revoked"))
    );

    let gp2 = ok_conn(ph2.connect_host(&ha).unwrap(), &ha).0.generation;
    let p2_ok = call_ok(&ph2, &ha, &gp2, "daemon.status", json!({}))["running"]
        .as_bool()
        .unwrap();
    assert!(p2_ok);
    ph2.disconnect_host().unwrap();
    let gb2 = ok_conn(ctrl.connect_host(&hb).unwrap(), &hb).0.generation;
    let p1_b_ok = call_ok(&ctrl, &hb, &gb2, "daemon.status", json!({}))["running"]
        .as_bool()
        .unwrap();
    assert!(p1_b_ok);

    let report = json!({
        "ok": true,
        "journey1": {"status": "PASS", "introRequiredCode": intro_err.code, "targetHostA": ha, "phone1ClientPublic": p1_pub, "hijackErrorCode": hj_err.code, "replayErrorCode": rep_err.code, "bearerLength": b1.len(), "mobileAccessAfterConfirm": acc_confirm},
        "journey2": {"status": "PASS", "catalogDigest": da.catalog_digest, "methodCount": da.methods.len(), "verifiedWrites": da.verified_writes, "ownerScope": da.owner_scope, "conversationA": ca, "afterDeltaCount": delta_n, "badCursorRecoveredCount": rec_n, "spoofServerCode": tmp[1]["code"], "tamperedRevisionCode": tmp[4]["code"], "tamperedRevisionDispatch": tmp[4]["dispatch"]},
        "journey3": {"status": "PASS", "dropErrorCode": drop_e.code, "dropDispatch": drop_e.dispatch, "staleGenerationCode": stale_j3.code, "reconcileSettledCount": rj3.settled_count, "reconcileStillUnknownCount": rj3.still_unknown_count, "historyCountBefore": pre_j3, "historyCountAfter": pre_j3 + 1, "writeLedgerBefore": l_before, "writeLedgerAfter": l_after},
        "journey4": {"status": "PASS", "targetHostB": hb, "conversationB": cb, "stalePcACode": stale_a.code, "stalePcBCode": stale_b.code, "pcAReconciledOnSwitchBack": r_back.settled_count, "pcADaemonOk": pca_ok},
        "journey5": {"status": "PASS", "phone2ClientPublic": p2_pub, "revokedActiveErrorCode": rev_e.code, "revokedActiveFlag": rev_e.revoked, "revokedReconnectCode": old_b[0]["code"], "revokedReconnectReason": old_b[0]["data"]["reason"], "phone2Healthy": p2_ok, "phone1PcBHealthy": p1_b_ok, "mobileAccessBeforeRevoke": acc_pre, "mobileAccessAfterRevoke": acc_post}
    });
    if let Ok(path) = std::env::var("MOBE_E2E_REPORT") {
        fs::write(&path, serde_json::to_string_pretty(&report).unwrap()).unwrap();
    }
    println!("{}", serde_json::to_string_pretty(&report).unwrap());
}
