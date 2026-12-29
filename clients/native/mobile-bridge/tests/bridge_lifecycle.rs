//! Host-side integration tests for `mobe-mobile-bridge`.
//!
//! Covers intro import without secret disk leaks, `INTRO_REQUIRED` zero-network
//! guard, short-code & QR pairing, `SecretVault` bearer storage, host switching
//! with generation retirement, write drop -> `unknown` -> reconnect `key_lookup`
//! reconciliation, revocation purge, protocol version mismatch, revision skew,
//! history cursor sync, and Tailcat adapter key/error mapping.

use std::collections::{BTreeMap, VecDeque};
use std::sync::{Arc, Mutex};

use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, derive_target_host, MethodDescriptor,
    OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport, INTERFACE_VERSION,
    WIRE_VERSION,
};
use mobe_mobile_bridge::vault_android::{decode_hex, encode_hex, ANDROID_KEYSTORE_ALIAS};
use mobe_mobile_bridge::vault_ios::IOS_KEYCHAIN_SERVICE;
use mobe_mobile_bridge::{
    format_master_private_key, map_tailcat_error, InMemoryVault, MobileController,
    MobileControllerConfig, SecretVault, ShellState, UpgradeSide,
};
use mobe_tailcat_mobile::Error as TailcatError;
use serde_json::{json, Value};
use tempfile::TempDir;
#[path = "bridge_lifecycle/pairing.rs"]
mod pairing;
#[path = "bridge_lifecycle/transport.rs"]
mod transport;
type Responder = Box<dyn FnMut(&Value) -> StreamReply + Send>;

enum StreamReply {
    Json(Value),
    DropStream,
    ReadError(TransportError),
}

#[derive(Default)]
struct FakeBus {
    open_count: usize,
    seen_methods: Vec<String>,
    streams_closed: usize,
    responders: BTreeMap<String, VecDeque<Responder>>,
}

#[derive(Clone, Default)]
struct ScriptedTransport {
    bus: Arc<Mutex<FakeBus>>,
}

impl ScriptedTransport {
    fn push_host(&self, expected_server_public: &str, responder: Responder) {
        let mut guard = self.bus.lock().unwrap();
        guard
            .responders
            .entry(expected_server_public.to_string())
            .or_default()
            .push_back(responder);
    }

    fn open_count(&self) -> usize {
        self.bus.lock().unwrap().open_count
    }

    fn seen_methods(&self) -> Vec<String> {
        self.bus.lock().unwrap().seen_methods.clone()
    }

    fn streams_closed(&self) -> usize {
        self.bus.lock().unwrap().streams_closed
    }
}

struct ScriptedClient {
    server_public: String,
    bus: Arc<Mutex<FakeBus>>,
}

struct ScriptedStream {
    server_public: String,
    bus: Arc<Mutex<FakeBus>>,
    write_buf: Vec<u8>,
    read_buf: VecDeque<u8>,
    read_error: Option<TransportError>,
    closed: bool,
}

impl TunnelTransport for ScriptedTransport {
    type Client = ScriptedClient;

    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        let mut guard = self.bus.lock().unwrap();
        guard.open_count += 1;
        Ok(ScriptedClient {
            server_public: params.expected_server_public.clone(),
            bus: Arc::clone(&self.bus),
        })
    }
}

impl TunnelClient for ScriptedClient {
    type Stream = ScriptedStream;

    fn dial(&self, _port: u16, _timeout_ms: u64) -> Result<Self::Stream, TransportError> {
        Ok(ScriptedStream {
            server_public: self.server_public.clone(),
            bus: Arc::clone(&self.bus),
            write_buf: Vec::new(),
            read_buf: VecDeque::new(),
            read_error: None,
            closed: false,
        })
    }

    fn close(&mut self) -> Result<(), TransportError> {
        Ok(())
    }
}

impl TunnelStream for ScriptedStream {
    fn read(&mut self, buf: &mut [u8], _timeout_ms: u64) -> Result<usize, TransportError> {
        if self.closed {
            return Err(TransportError::Closed);
        }
        if let Some(error) = self.read_error.take() {
            return Err(error);
        }
        if self.read_buf.is_empty() {
            return Ok(0);
        }
        let n = buf.len().min(self.read_buf.len());
        for slot in buf.iter_mut().take(n) {
            *slot = self.read_buf.pop_front().unwrap();
        }
        Ok(n)
    }

    fn write(&mut self, buf: &[u8], _timeout_ms: u64) -> Result<usize, TransportError> {
        if self.closed {
            return Err(TransportError::Closed);
        }
        self.write_buf.extend_from_slice(buf);
        while self.write_buf.len() >= 4 {
            let len = u32::from_be_bytes([
                self.write_buf[0],
                self.write_buf[1],
                self.write_buf[2],
                self.write_buf[3],
            ]) as usize;
            if self.write_buf.len() < 4 + len {
                break;
            }
            let payload: Vec<u8> = self.write_buf.drain(..4 + len).skip(4).collect();
            let req: Value = serde_json::from_slice(&payload).unwrap();
            let mut guard = self.bus.lock().unwrap();
            if let Some(method) = req.get("method").and_then(Value::as_str) {
                guard.seen_methods.push(method.to_string());
            }
            let maybe_fn = guard
                .responders
                .get_mut(&self.server_public)
                .and_then(VecDeque::pop_front);
            drop(guard);
            let mut responder = maybe_fn.expect("unexpected request frame without responder");
            match responder(&req) {
                StreamReply::Json(reply) => {
                    let bytes = serde_json::to_vec(&reply).unwrap();
                    let header = (bytes.len() as u32).to_be_bytes();
                    self.read_buf.extend(header);
                    self.read_buf.extend(bytes);
                }
                StreamReply::DropStream => {
                    self.closed = true;
                }
                StreamReply::ReadError(error) => self.read_error = Some(error),
            }
        }
        Ok(buf.len())
    }

    fn close_write(&mut self) -> Result<(), TransportError> {
        Ok(())
    }

    fn close(&mut self) -> Result<(), TransportError> {
        if !self.closed {
            self.closed = true;
            self.bus.lock().unwrap().streams_closed += 1;
        }
        Ok(())
    }
}
fn server_pub(byte: u8) -> String {
    format!("nodekey:{:064x}", byte)
}
fn intro_json(owner_uid: &str, byte: u8, addr: &str) -> (String, String, String) {
    let sp = server_pub(byte);
    let host = derive_target_host(owner_uid, &sp).unwrap();
    let raw = json!({
        "v": 1,
        "kind": "mobe-mobile-intro",
        "targetHost": host,
        "address": addr,
        "serverPublic": sp,
        "port": 7448
    })
    .to_string();
    (host, sp, raw)
}
fn whitelist_methods(corrupt_send_revision: bool) -> (Vec<MethodDescriptor>, String) {
    let defs = [
        ("conversations.history", false),
        ("conversations.list", false),
        ("conversations.post", true),
        ("daemon.status", false),
        ("message.send", true),
        ("message.send.key_lookup", false),
    ];
    let mut methods: Vec<MethodDescriptor> = defs
        .into_iter()
        .map(|(name, mutates)| {
            let mut desc = MethodDescriptor {
                name: name.into(),
                callable: true,
                state: "available".into(),
                mutates,
                mode: None,
                revision: String::new(),
                params_schema: json!({"type": "object"}),
                result_schema: json!({"type": "object"}),
                confirmation: None,
                preview: None,
                preview_of: None,
                timeout_ms: None,
            };
            if matches!(name, "message.send" | "conversations.post") {
                desc.params_schema["properties"] = json!({"idempotencyKey": {"type": "string"}});
            }
            let (rev, _) = compute_method_revision(&desc).unwrap();
            desc.revision = if corrupt_send_revision && name == "message.send" {
                format!("sha256:{}", "f".repeat(64))
            } else {
                rev
            };
            desc
        })
        .collect();
    methods.sort_by(|a, b| a.name.cmp(&b.name));
    let digest = compute_catalog_digest(&methods).unwrap();
    (methods, digest)
}
fn hello_ok_reply(req: &Value, owner: &str, generation: u64, corrupt_send_revision: bool) -> Value {
    let (methods, digest) = whitelist_methods(corrupt_send_revision);
    json!({
        "wire": WIRE_VERSION,
        "type": "hello-ok",
        "requestId": req["requestId"].as_str().unwrap(),
        "ok": true,
        "interfaceVersion": INTERFACE_VERSION,
        "generation": generation,
        "ownerScope": owner,
        "daemonVersion": "0.5.5.4",
        "catalogDigest": digest,
        "methods": methods,
        "verifiedWrites": ["conversations.post", "message.send"]
    })
}
fn push_hello(
    transport: &ScriptedTransport,
    sp: &str,
    owner: &'static str,
    generation: u64,
    corrupt_send: bool,
) {
    transport.push_host(
        sp,
        Box::new(move |req| {
            assert_eq!(req["type"], "hello");
            StreamReply::Json(hello_ok_reply(req, owner, generation, corrupt_send))
        }),
    );
}
#[test]
fn pairing_vault_protection_host_switch_and_disconnect_never_logout() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();

    let missing = controller.start_pairing(None, "4821-3057", "My Phone");
    assert_eq!(missing.unwrap_err().code, "INTRO_REQUIRED");
    assert_eq!(transport.open_count(), 0);

    let (host_a, sp_a, intro_a) = intro_json("u:owner-a", 1, "tcSECRETADDRESSHOSTA");
    let (host_b, sp_b, intro_b) = intro_json("u:owner-b", 2, "tcSECRETADDRESSHOSTB");
    controller
        .import_intro(&intro_a, Some("Studio PC"))
        .unwrap();
    controller.import_intro(&intro_b, Some("Work PC")).unwrap();

    let known_disk = std::fs::read_to_string(dir.path().join("known-hosts.json")).unwrap();
    assert!(!known_disk.contains("tcSECRETADDRESSHOSTA"));
    assert!(!known_disk.contains("tcSECRETADDRESSHOSTB"));
    assert_eq!(
        vault.load_intro_address(&host_a).unwrap().as_deref(),
        Some("tcSECRETADDRESSHOSTA")
    );

    let bearer_a = "A".repeat(43);
    let bearer_a_clone = bearer_a.clone();
    transport.push_host(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["type"], "pair");
            assert_eq!(req["secret"], "code:48213057");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "pair-response",
                "requestId": req["requestId"],
                "ok": true,
                "status": "pending",
                "generation": 1,
                "expiresAtMs": 1_794_412_800_000i64,
                "daemonVersion": "0.5.5.4"
            }))
        }),
    );
    let pending = controller
        .start_pairing(Some(&host_a), "4821 3057", "My Phone")
        .unwrap();
    assert!(matches!(pending, ShellState::PairingPending { .. }));

    transport.push_host(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["type"], "pair-status");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "pair-status-response",
                "requestId": req["requestId"],
                "ok": true,
                "status": "pending",
                "generation": 1,
                "expiresAtMs": 1_794_412_800_000i64,
                "daemonVersion": "0.5.5.4"
            }))
        }),
    );
    assert!(matches!(
        controller.poll_pairing().unwrap(),
        ShellState::PairingPending { .. }
    ));

    transport.push_host(
        &sp_a,
        Box::new(move |req| {
            assert_eq!(req["type"], "pair-status");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "pair-status-response",
                "requestId": req["requestId"],
                "ok": true,
                "status": "confirmed",
                "generation": 2,
                "expiresAtMs": 1_794_412_800_000i64,
                "bearer": bearer_a_clone,
                "daemonVersion": "0.5.5.4"
            }))
        }),
    );
    push_hello(&transport, &sp_a, "u:owner-a", 2, false);

    let connected_a = controller.poll_pairing().unwrap();
    let serialized_a = serde_json::to_string(&connected_a).unwrap();
    assert!(!serialized_a.contains(&bearer_a));
    assert!(!serialized_a.contains("tcSECRETADDRESSHOSTA"));
    assert_eq!(vault.load_bearer(&host_a).unwrap(), Some(bearer_a));

    let gen_a = match connected_a {
        ShellState::Connected {
            ref target_host,
            ref descriptor,
            ..
        } => {
            assert_eq!(target_host, &host_a);
            assert_eq!(descriptor.owner_scope, "u:owner-a");
            descriptor.generation.clone()
        }
        other => panic!("expected connected state, got {other:?}"),
    };

    let bearer_b = "B".repeat(43);
    vault.store_bearer(&host_b, &bearer_b).unwrap();
    push_hello(&transport, &sp_b, "u:owner-b", 5, false);
    let closed_before = transport.streams_closed();
    let connected_b = controller.switch_host(&host_b).unwrap();
    assert!(transport.streams_closed() > closed_before);

    let gen_b = match connected_b {
        ShellState::Connected {
            ref target_host,
            ref descriptor,
            ..
        } => {
            assert_eq!(target_host, &host_b);
            descriptor.generation.clone()
        }
        other => panic!("expected connected host B, got {other:?}"),
    };
    assert_ne!(gen_a, gen_b);

    let stale = controller
        .invoke(&host_a, &gen_a, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");

    transport.push_host(
        &sp_b,
        Box::new(|req| {
            assert_eq!(req["method"], "daemon.status");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "daemon.status",
                "dispatch": "dispatched",
                "result": { "running": true, "phase": "ready", "version": "0.5.5.4" }
            }))
        }),
    );
    let status = controller
        .invoke(&host_b, &gen_b, "daemon.status", json!({}))
        .unwrap();
    assert_eq!(status["running"], json!(true));

    let disconnected = controller.disconnect_host().unwrap();
    assert!(matches!(disconnected, ShellState::Disconnected { .. }));
    assert!(!transport
        .seen_methods()
        .iter()
        .any(|method| method == "auth.logout"));
}

#[test]
fn write_drop_records_unknown_and_reconciles_on_reconnect_after_restart() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let (host_a, sp_a, intro_a) = intro_json("u:owner-a", 3, "tcWRITEHOSTADDR");
    let bearer = "C".repeat(43);

    {
        let ctrl = MobileController::open_in_dir(
            transport.clone(),
            vault.clone(),
            dir.path(),
            MobileControllerConfig::default(),
        )
        .unwrap();
        ctrl.import_intro(&intro_a, Some("Primary PC")).unwrap();
        vault.store_bearer(&host_a, &bearer).unwrap();
        push_hello(&transport, &sp_a, "u:owner-a", 1, false);
        let state = ctrl.connect_host(&host_a).unwrap();
        let gen = match state {
            ShellState::Connected { descriptor, .. } => descriptor.generation,
            other => panic!("expected connected, got {other:?}"),
        };

        transport.push_host(
            &sp_a,
            Box::new(|req| {
                assert_eq!(req["method"], "message.send");
                StreamReply::DropStream
            }),
        );
        let op_key = "K".repeat(43);
        let err = ctrl
            .invoke(
                &host_a,
                &gen,
                "message.send",
                json!({
                    "to": ["agent://a1"],
                    "conversationId": "c.conv1",
                    "message": "hello",
                    "summary": "hello",
                    "idempotencyKey": op_key
                }),
            )
            .unwrap_err();
        assert_eq!(err.dispatch, "unknown");
    }

    let restarted = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();
    push_hello(&transport, &sp_a, "u:owner-a", 2, false);
    transport.push_host(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["method"], "message.send.key_lookup");
            assert_eq!(req["params"]["operationKey"], "K".repeat(43));
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "message.send.key_lookup",
                "dispatch": "dispatched",
                "result": {
                    "status": "accepted",
                    "commandId": "cmd-1",
                    "conversationId": "c.conv1",
                    "messageId": "m-1"
                }
            }))
        }),
    );

    let reconnected = restarted.connect_host(&host_a).unwrap();
    match reconnected {
        ShellState::Connected { last_reconcile, .. } => {
            let summary = last_reconcile.expect("reconcile summary present");
            assert_eq!(summary.settled_count, 1);
            assert_eq!(summary.still_unknown_count, 0);
        }
        other => panic!("expected connected after restart, got {other:?}"),
    }
    let send_count = transport
        .seen_methods()
        .iter()
        .filter(|m| m.as_str() == "message.send")
        .count();
    assert_eq!(send_count, 1);
}

#[test]
fn revocation_purges_vault_and_blocks_subsequent_calls() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();

    let (host, sp, intro) = intro_json("u:owner-rev", 4, "tcREVHOSTADDR");
    ctrl.import_intro(&intro, Some("Revoke PC")).unwrap();
    vault.store_bearer(&host, &"D".repeat(43)).unwrap();
    push_hello(&transport, &sp, "u:owner-rev", 1, false);
    let gen = match ctrl.connect_host(&host).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    transport.push_host(
        &sp,
        Box::new(|req| {
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": false,
                "method": "daemon.status",
                "dispatch": "not-dispatched",
                "code": "CALLER_NOT_AUTHORIZED",
                "message": "binding revoked",
                "data": { "reason": "binding-revoked" }
            }))
        }),
    );
    let err = ctrl
        .invoke(&host, &gen, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(err.code, "CALLER_NOT_AUTHORIZED");
    assert!(err.revoked);
    assert_eq!(vault.load_bearer(&host).unwrap(), None);
    assert!(matches!(ctrl.shell_state(), ShellState::Unpaired { .. }));

    let retired = ctrl
        .invoke(&host, &gen, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(retired.code, "BACKEND_CONNECTION_RETIRED");
}

#[test]
fn version_mismatch_skew_notice_and_history_cursor_sync() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();

    let (host, sp, intro) = intro_json("u:owner-v", 5, "tcVERHOSTADDR");
    ctrl.import_intro(&intro, Some("Skew PC")).unwrap();
    vault.store_bearer(&host, &"E".repeat(43)).unwrap();

    transport.push_host(
        &sp,
        Box::new(|req| {
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": false,
                "dispatch": "not-dispatched",
                "code": "VERSION_MISMATCH",
                "message": "major version mismatch",
                "data": { "reason": "protocol-version", "client": 1, "daemon": 2 }
            }))
        }),
    );
    let mismatch_err = ctrl.connect_host(&host).unwrap_err();
    assert_eq!(mismatch_err.code, "VERSION_MISMATCH");
    let vm = mismatch_err
        .version_mismatch
        .expect("version mismatch info");
    assert_eq!(vm.client_version, 1);
    assert_eq!(vm.daemon_version, 2);
    assert_eq!(vm.upgrade_side, UpgradeSide::Mobile);
    assert!(matches!(
        ctrl.shell_state(),
        ShellState::Disconnected {
            version_mismatch: Some(_),
            ..
        }
    ));

    push_hello(&transport, &sp, "u:owner-v", 3, true);
    let connected = ctrl.connect_host(&host).unwrap();
    let gen = match connected {
        ShellState::Connected {
            descriptor,
            skew_notice,
            ..
        } => {
            let notice = skew_notice.expect("skew notice for mismatched message.send");
            assert!(notice
                .disabled_methods
                .contains(&"message.send".to_string()));
            assert!(!descriptor
                .verified_writes
                .contains(&"message.send".to_string()));
            descriptor.generation
        }
        other => panic!("expected connected with skew notice, got {other:?}"),
    };

    transport.push_host(
        &sp,
        Box::new(|req| {
            assert_eq!(req["method"], "conversations.history");
            assert_eq!(req["params"]["mode"], "tail");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "conversations.history",
                "dispatch": "dispatched",
                "result": { "entries": [], "headCursor": "cur-1", "nextCursor": null }
            }))
        }),
    );
    let first_page = ctrl
        .invoke(
            &host,
            &gen,
            "conversations.history",
            json!({ "conversationId": "c.1", "mode": "tail" }),
        )
        .unwrap();
    assert_eq!(first_page["headCursor"], "cur-1");

    transport.push_host(
        &sp,
        Box::new(|req| {
            assert_eq!(req["params"]["mode"], "after");
            assert_eq!(req["params"]["cursor"], "cur-1");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": false,
                "method": "conversations.history",
                "dispatch": "not-dispatched",
                "code": "INVALID_ARGUMENT",
                "message": "expired cursor",
                "data": null
            }))
        }),
    );
    transport.push_host(
        &sp,
        Box::new(|req| {
            assert_eq!(req["params"]["mode"], "tail");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "conversations.history",
                "dispatch": "dispatched",
                "result": { "entries": [], "headCursor": "cur-2", "nextCursor": null }
            }))
        }),
    );
    let recovered = ctrl
        .invoke(
            &host,
            &gen,
            "conversations.history",
            json!({ "conversationId": "c.1", "mode": "after" }),
        )
        .unwrap();
    assert_eq!(recovered["headCursor"], "cur-2");
}

#[test]
fn tailcat_adapter_and_vault_helpers_preserve_invariants() {
    assert_eq!(IOS_KEYCHAIN_SERVICE, "app.mobe.mobile.vault");
    assert_eq!(ANDROID_KEYSTORE_ALIAS, "app.mobe.mobile.vault.master");

    let master = [0x11u8; 32];
    let formatted = format_master_private_key(&master);
    assert_eq!(formatted, format!("privkey:{}", "11".repeat(32)));

    assert_eq!(
        map_tailcat_error(TailcatError::Timeout, None),
        TransportError::Timeout
    );
    assert_eq!(
        map_tailcat_error(TailcatError::Closed, None),
        TransportError::Closed
    );
    assert_eq!(
        map_tailcat_error(TailcatError::KeyMismatch, Some("nodekey:abc")),
        TransportError::KeyMismatch {
            expected: "nodekey:abc".into(),
            actual: None,
        }
    );

    let vault = InMemoryVault::new();
    let k1 = vault.get_or_create_master_key().unwrap();
    let k2 = vault.clone().get_or_create_master_key().unwrap();
    assert_eq!(k1, k2);

    let encoded = encode_hex(b"\x00\xab\xff");
    assert_eq!(encoded, "00abff");
    assert_eq!(decode_hex(&encoded).unwrap(), b"\x00\xab\xff");
    assert!(decode_hex("abc").is_err());
}

#[test]
fn in_session_write_drop_transitions_to_disconnected_and_reconciles_on_connect() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();

    let (host_a, sp_a, intro_a) = intro_json("u:owner-rec", 6, "tcDROPADDR");
    ctrl.import_intro(&intro_a, Some("Desk PC")).unwrap();
    vault.store_bearer(&host_a, &"F".repeat(43)).unwrap();
    push_hello(&transport, &sp_a, "u:owner-rec", 1, false);

    let gen_1 = match ctrl.connect_host(&host_a).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    transport.push_host(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["method"], "message.send");
            StreamReply::DropStream
        }),
    );
    let op_key = "M".repeat(43);
    let err = ctrl
        .invoke(
            &host_a,
            &gen_1,
            "message.send",
            json!({
                "to": ["agent://a1"],
                "conversationId": "c.drop",
                "message": "ping",
                "summary": "ping",
                "idempotencyKey": op_key
            }),
        )
        .unwrap_err();
    assert_eq!(err.dispatch, "unknown");
    assert_eq!(err.code, "IPC_TIMEOUT");

    match ctrl.shell_state() {
        ShellState::Disconnected {
            target_host, error, ..
        } => {
            assert_eq!(target_host.as_deref(), Some(host_a.as_str()));
            assert_eq!(error.dispatch, "unknown");
            assert_eq!(error.code, "IPC_TIMEOUT");
        }
        other => panic!("expected disconnected after write drop, got {other:?}"),
    }

    let stale = ctrl
        .invoke(&host_a, &gen_1, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");

    let ledger_raw = std::fs::read_to_string(dir.path().join("write-ledger.json")).unwrap();
    assert!(ledger_raw.contains(&op_key));
    assert!(ledger_raw.contains("unknown"));
    assert_eq!(
        transport
            .seen_methods()
            .iter()
            .filter(|m| m.as_str() == "message.send")
            .count(),
        1
    );

    push_hello(&transport, &sp_a, "u:owner-rec", 2, false);
    let op_key_expected = op_key.clone();
    transport.push_host(
        &sp_a,
        Box::new(move |req| {
            assert_eq!(req["method"], "message.send.key_lookup");
            assert_eq!(req["params"]["operationKey"], op_key_expected);
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "message.send.key_lookup",
                "dispatch": "dispatched",
                "result": {
                    "status": "accepted",
                    "commandId": "cmd-2",
                    "conversationId": "c.drop",
                    "messageId": "m-2"
                }
            }))
        }),
    );

    let reconnected = ctrl.connect_host(&host_a).unwrap();
    let gen_2 = match reconnected {
        ShellState::Connected {
            descriptor,
            last_reconcile,
            ..
        } => {
            let summary = last_reconcile.expect("reconcile summary present");
            assert_eq!(summary.settled_count, 1);
            assert_eq!(summary.still_unknown_count, 0);
            descriptor.generation
        }
        other => panic!("expected connected after reconnect, got {other:?}"),
    };
    assert_ne!(gen_1, gen_2);

    transport.push_host(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["method"], "daemon.status");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "daemon.status",
                "dispatch": "dispatched",
                "result": { "running": true, "phase": "ready", "version": "0.5.5.4" }
            }))
        }),
    );
    let status = ctrl
        .invoke(&host_a, &gen_2, "daemon.status", json!({}))
        .unwrap();
    assert_eq!(status["running"], json!(true));
    assert_eq!(
        transport
            .seen_methods()
            .iter()
            .filter(|m| m.as_str() == "message.send")
            .count(),
        1
    );
}

#[test]
fn switch_host_failure_exits_connected_and_advances_generation() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();

    let (host_a, sp_a, intro_a) = intro_json("u:owner-sw", 7, "tcSWITCHADDR");
    ctrl.import_intro(&intro_a, Some("Studio PC")).unwrap();
    vault.store_bearer(&host_a, &"G".repeat(43)).unwrap();
    push_hello(&transport, &sp_a, "u:owner-sw", 1, false);

    let gen_a = match ctrl.connect_host(&host_a).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    let err = ctrl.switch_host("h:missing-intro").unwrap_err();
    assert_eq!(err.code, "INTRO_REQUIRED");

    match ctrl.shell_state() {
        ShellState::Disconnected { error, .. } => {
            assert_eq!(error.code, "INTRO_REQUIRED");
        }
        other => panic!("expected disconnected after failed switch_host, got {other:?}"),
    }

    let stale = ctrl
        .invoke(&host_a, &gen_a, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");

    push_hello(&transport, &sp_a, "u:owner-sw", 1, false);
    let gen_reconnected = match ctrl.connect_host(&host_a).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected after recovery, got {other:?}"),
    };
    assert_ne!(gen_a, gen_reconnected);
}

#[test]
fn idle_reconnect_advances_generation_and_retires_stale_caller() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let mut cfg = MobileControllerConfig::default();
    cfg.session_timeouts.idle_reconnect_ms = 0;
    let ctrl =
        MobileController::open_in_dir(transport.clone(), vault.clone(), dir.path(), cfg).unwrap();
    let (host, sp, intro) = intro_json("u:owner-idle", 8, "tcIDLEADDR");
    ctrl.import_intro(&intro, Some("Idle PC")).unwrap();
    vault.store_bearer(&host, &"H".repeat(43)).unwrap();
    push_hello(&transport, &sp, "u:owner-idle", 1, false);
    push_hello(&transport, &sp, "u:owner-idle", 1, false);
    let ShellState::Connected { descriptor: d1, .. } = ctrl.connect_host(&host).unwrap() else {
        panic!()
    };
    push_hello(&transport, &sp, "u:owner-idle", 2, false);
    transport.push_host(&sp, Box::new(|req| {
        let res = json!({"running": true, "phase": "ready", "version": "0.5.5.4"});
        StreamReply::Json(json!({"wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"], "ok": true, "method": "daemon.status", "dispatch": "dispatched", "result": res}))
    }));
    push_hello(&transport, &sp, "u:owner-idle", 2, false);
    let out = ctrl
        .invoke(&host, &d1.generation, "daemon.status", json!({}))
        .unwrap();
    assert_eq!(out["running"], true);
    let ShellState::Connected { descriptor: d2, .. } = ctrl.shell_state() else {
        panic!()
    };
    assert!(d2.generation != d1.generation && d2.generation.ends_with(":2"));
    let err = ctrl
        .invoke(&host, &d1.generation, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(err.code, "BACKEND_CONNECTION_RETIRED");
}
