//! Carrier strictness, pairing exchange, and descriptor validation tests.

mod support;

use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

use mobe_client_core::{
    derive_client_keypair, parse_intro_carrier, parse_pairing_carrier, poll_pair_status,
    submit_pair_request, ClientError, DispatchState, HelloOk, OpenParams, PairStatusOutcome,
    PairingCarrier, PairingTimeouts, TransportError, TunnelClient, TunnelStream, TunnelTransport,
    ValidatedDescriptor, WIRE_VERSION,
};
use serde_json::json;
use support::{
    decode_frames, hello_ok_json, intro_a, json_frame, on_err, whitelist_methods, FakeStream,
    FakeTransport,
};

#[test]
fn carrier_strict_key_sets_and_intro_required_without_network() {
    let intro = intro_a();
    assert!(!format!("{intro:?}").contains("tcINTROPLACEHOLDER"));
    let sp = "nodekey:0000000000000000000000000000000000000000000000000000000000000001";
    let th = "h.g6emb5da7ocvmy7ms74nhhexwz";
    let ok_intro = |patch: serde_json::Value| -> String {
        let mut obj = json!({"address": "tcA", "kind": "mobe-mobile-intro", "port": 7448, "serverPublic": sp, "targetHost": th, "v": 1});
        for (k, v) in patch.as_object().unwrap() {
            if v.is_null() {
                obj.as_object_mut().unwrap().remove(k);
            } else {
                obj[k] = v.clone();
            }
        }
        obj.to_string()
    };
    for bad in [
        ok_intro(json!({"extra": 1})),
        ok_intro(json!({"port": null})),
        ok_intro(json!({"v": 2})),
        ok_intro(json!({"v": 1.0})),
        ok_intro(json!({"port": "7448"})),
        ok_intro(json!({"port": 7448.0})),
        ok_intro(json!({"port": 1023})),
        ok_intro(json!({"port": 65536})),
        ok_intro(json!({"address": "tc"})),
        ok_intro(json!({"address": "tcA="})),
        ok_intro(json!({"serverPublic": sp.to_uppercase()})),
        ok_intro(json!({"targetHost": th.to_uppercase()})),
        ok_intro(json!({"kind": "mobe-mobile-pairing"})),
    ] {
        assert!(matches!(
            parse_intro_carrier(&bad),
            Err(ClientError::InvalidCarrier(_))
        ));
    }
    let ok_pair = |patch: serde_json::Value| -> String {
        let mut obj = json!({"expiresAtMs": 1794412800000i64, "kind": "mobe-mobile-pairing", "secret": "code:48213057", "targetHost": th, "v": 1});
        for (k, v) in patch.as_object().unwrap() {
            if v.is_null() {
                obj.as_object_mut().unwrap().remove(k);
            } else {
                obj[k] = v.clone();
            }
        }
        obj.to_string()
    };
    assert_eq!(
        parse_pairing_carrier(&ok_pair(json!({"expiresAtMs": (1i64 << 53) - 1})))
            .unwrap()
            .expires_at_ms,
        (1i64 << 53) - 1
    );
    for bad in [
        ok_pair(json!({"address": "tcA"})),
        ok_pair(json!({"bearer": "x"})),
        ok_pair(json!({"secret": null})),
        ok_pair(json!({"expiresAtMs": 1i64 << 53})),
        ok_pair(json!({"expiresAtMs": 1794412800000.0})),
        ok_pair(json!({"secret": "code:01234567"})),
        ok_pair(json!({"secret": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="})),
        ok_pair(json!({"kind": "mobe-mobile-intro"})),
    ] {
        assert!(matches!(
            parse_pairing_carrier(&bad),
            Err(ClientError::InvalidCarrier(_))
        ));
    }

    let t = FakeTransport::new();
    let p = PairingCarrier {
        target_host: intro.target_host,
        secret: "code:48213057".into(),
        expires_at_ms: 1794412800000,
    };
    assert_eq!(
        submit_pair_request(
            &t,
            &[],
            &[0x11; 32],
            &p,
            "Pixel 9",
            PairingTimeouts::default()
        ),
        Err(ClientError::IntroRequired {
            target_host: p.target_host
        })
    );
    assert!(t.open_calls().is_empty());
}

#[test]
fn pairing_exchange_positive_and_negative_wire_outcomes() {
    let intro = intro_a();
    let intros = std::slice::from_ref(&intro);
    let master = [0x11; 32];
    let cpub = derive_client_keypair(&master, &intro.server_public)
        .unwrap()
        .public_nodekey();
    let p = PairingCarrier {
        target_host: intro.target_host.clone(),
        secret: "code:48213057".into(),
        expires_at_ms: 1794412800000,
    };
    let bearer = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB";
    let to = PairingTimeouts::default();

    let t = FakeTransport::new();
    let (s1, tx1) = FakeStream::from_responders(vec![Box::new(|r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-response", "requestId": r["requestId"], "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    let (s2, _) = FakeStream::from_responders(vec![Box::new(|r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-status-response", "requestId": r["requestId"], "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    let (s3, _) = FakeStream::from_responders(vec![Box::new(move |r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-status-response", "requestId": r["requestId"], "ok": true, "status": "confirmed", "generation": 2, "expiresAtMs": 1794412800000i64, "bearer": bearer, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    t.push(s1);
    t.push(s2);
    t.push(s3);

    let pending = submit_pair_request(&t, intros, &master, &p, "Pixel 9", to).unwrap();
    assert_eq!(
        (
            pending.status.as_str(),
            pending.generation,
            pending.expires_at_ms,
            pending.daemon_version.as_str(),
        ),
        ("pending", 1, 1794412800000, "0.5.5.4")
    );
    assert_eq!(
        decode_frames(&tx1.lock().unwrap().written)[0]["clientPublic"],
        cpub
    );
    assert!(matches!(
        poll_pair_status(&t, intros, &master, &p, to).unwrap(),
        PairStatusOutcome::Pending { .. }
    ));
    assert_eq!(
        poll_pair_status(&t, intros, &master, &p, to).unwrap(),
        PairStatusOutcome::Confirmed {
            bearer: bearer.into(),
            generation: 2,
            expires_at_ms: 1794412800000,
            daemon_version: "0.5.5.4".into()
        }
    );

    for (code, reason) in [
        ("PREVIEW_EXPIRED", "pairing-expired"),
        ("TARGET_NOT_FOUND", "target-mismatch"),
        ("CALLER_NOT_AUTHORIZED", "tunnel-mismatch"),
    ] {
        let te = FakeTransport::new();
        let (se, _) = FakeStream::from_responders(vec![on_err(
            None,
            "not-dispatched",
            code,
            json!({"reason": reason}),
        )]);
        te.push(se);
        match submit_pair_request(&te, intros, &master, &p, "Pixel 9", to).unwrap_err() {
            ClientError::Wire(w) => assert_eq!(
                (w.code.as_str(), w.dispatch, w.reason()),
                (code, DispatchState::NotDispatched, Some(reason))
            ),
            other => panic!("unexpected {other:?}"),
        }
    }

    for bad_pair in [
        json!({"type": "pair-response", "ok": true, "status": "pending", "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4"}),
        json!({"type": "pair-response", "ok": true, "status": "pending", "generation": 1, "daemonVersion": "0.5.5.4"}),
        json!({"type": "pair-response", "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64}),
        json!({"type": "pair-response", "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4", "bearer": bearer}),
        json!({"type": "wrong-type", "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4"}),
    ] {
        let tp = FakeTransport::new();
        let (sp, _) = FakeStream::from_responders(vec![Box::new(move |r| {
            let mut body = bad_pair.clone();
            body["wire"] = json!(WIRE_VERSION);
            body["requestId"] = r["requestId"].clone();
            json_frame(body)
        })]);
        tp.push(sp);
        assert!(matches!(
            submit_pair_request(&tp, intros, &master, &p, "Pixel 9", to),
            Err(ClientError::InvalidResponse(_))
        ));
    }

    let tb = FakeTransport::new();
    let (sb, _) = FakeStream::from_responders(vec![Box::new(move |r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-status-response", "requestId": r["requestId"], "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "bearer": bearer, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    tb.push(sb);
    assert!(matches!(
        poll_pair_status(&tb, intros, &master, &p, to),
        Err(ClientError::InvalidResponse(_))
    ));
}

#[test]
fn descriptor_strict_checks_positive_and_negative() {
    let id = "h_1234567890123456789012";
    let methods = whitelist_methods();
    let valid: HelloOk =
        serde_json::from_value(hello_ok_json(id, "u:owner-1", 7, methods.clone())).unwrap();
    let desc = ValidatedDescriptor::validate(valid.clone(), id).unwrap();
    assert!(desc.is_readable("daemon.status") && desc.is_writable("message.send"));
    let proj = desc.backend_projection();
    assert_eq!(
        (proj.driver, proj.phase, proj.generation.as_str()),
        ("daemon", "ready", "7")
    );

    let mut empty = valid.clone();
    empty.methods.clear();
    assert_eq!(
        ValidatedDescriptor::validate(empty, id),
        Err(ClientError::EmptyMethods)
    );

    let mut missing = hello_ok_json(id, "u:owner-1", 7, methods);
    missing.as_object_mut().unwrap().remove("methods");
    assert_eq!(
        ValidatedDescriptor::validate(serde_json::from_value(missing).unwrap(), id),
        Err(ClientError::EmptyMethods)
    );

    let mut bad_ver = valid.clone();
    bad_ver.interface_version = 2;
    assert_eq!(
        ValidatedDescriptor::validate(bad_ver, id),
        Err(ClientError::VersionMismatch {
            client: 1,
            daemon: 2
        })
    );

    let mut bad_dig = valid.clone();
    bad_dig.catalog_digest =
        "sha256:0000000000000000000000000000000000000000000000000000000000000000".into();
    assert!(matches!(
        ValidatedDescriptor::validate(bad_dig, id),
        Err(ClientError::CatalogDigestMismatch { .. })
    ));

    let mut no_verified = valid.clone();
    no_verified.verified_writes.clear();
    let nv = ValidatedDescriptor::validate(no_verified, id).unwrap();
    assert!(
        nv.is_readable("daemon.status")
            && !nv.is_writable("message.send")
            && !nv.is_writable("conversations.post")
            && nv.backend_projection().verified_writes.is_empty()
    );

    for bad_vw in [vec!["daemon.status".into()], vec!["unknown.write".into()]] {
        let mut invalid_vw = valid.clone();
        invalid_vw.verified_writes = bad_vw;
        assert!(matches!(
            ValidatedDescriptor::validate(invalid_vw, id),
            Err(ClientError::InvalidResponse(_))
        ));
    }

    let mut bad_rev = valid;
    bad_rev
        .methods
        .iter_mut()
        .find(|m| m.name == "message.send")
        .unwrap()
        .revision =
        "sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff".into();
    let partial = ValidatedDescriptor::validate(bad_rev, id).unwrap();
    assert!(
        partial.is_readable("daemon.status")
            && partial.is_writable("conversations.post")
            && !partial.is_writable("message.send")
    );
    assert_eq!(
        (
            partial.diagnostics().len(),
            partial.backend_projection().verified_writes
        ),
        (1, vec!["conversations.post".into()])
    );
}

struct CollectSpliceStream(FakeStream, Arc<AtomicBool>);
impl TunnelStream for CollectSpliceStream {
    fn read(&mut self, buf: &mut [u8], ms: u64) -> Result<usize, TransportError> {
        if self.1.load(Ordering::Acquire) {
            return Ok(0);
        }
        self.0.read(buf, ms)
    }
    fn write(&mut self, buf: &[u8], ms: u64) -> Result<usize, TransportError> {
        self.0.write(buf, ms)
    }
    fn close_write(&mut self) -> Result<(), TransportError> {
        self.1.store(true, Ordering::Release);
        self.0.close_write()
    }
    fn close(&mut self) -> Result<(), TransportError> {
        self.1.store(true, Ordering::Release);
        self.0.close()
    }
}

struct CollectSpliceClient(support::FakeClient, Arc<AtomicBool>);
impl TunnelClient for CollectSpliceClient {
    type Stream = CollectSpliceStream;
    fn dial(&self, port: u16, ms: u64) -> Result<Self::Stream, TransportError> {
        Ok(CollectSpliceStream(
            self.0.dial(port, ms)?,
            Arc::clone(&self.1),
        ))
    }
    fn close(&mut self) -> Result<(), TransportError> {
        self.0.close()
    }
}

struct CollectSpliceTransport(FakeTransport, Arc<AtomicBool>);
impl TunnelTransport for CollectSpliceTransport {
    type Client = CollectSpliceClient;
    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        self.1.store(false, Ordering::Release);
        Ok(CollectSpliceClient(
            self.0.open(params)?,
            Arc::clone(&self.1),
        ))
    }
}

#[test]
fn pairing_exchange_succeeds_under_sidecar_collect_splice_semantics() {
    let intro = intro_a();
    let pairing = PairingCarrier {
        target_host: intro.target_host.clone(),
        secret: "code:48213057".into(),
        expires_at_ms: 1794412800000,
    };
    let bearer = "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC";
    let fake = FakeTransport::new();
    let (s1, _) = FakeStream::from_responders(vec![Box::new(|r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-response", "requestId": r["requestId"], "ok": true, "status": "pending", "generation": 1, "expiresAtMs": 1794412800000i64, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    let (s2, _) = FakeStream::from_responders(vec![Box::new(move |r| {
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "pair-status-response", "requestId": r["requestId"], "ok": true, "status": "confirmed", "generation": 2, "expiresAtMs": 1794412800000i64, "bearer": bearer, "daemonVersion": "0.5.5.4"}),
        )
    })]);
    fake.push(s1);
    fake.push(s2);

    let tx = CollectSpliceTransport(fake, Arc::new(AtomicBool::new(false)));
    let pending = submit_pair_request(
        &tx,
        std::slice::from_ref(&intro),
        &[0x22; 32],
        &pairing,
        "Pixel 9",
        PairingTimeouts::default(),
    )
    .expect("pair request must not half-close before reading response");
    assert_eq!(
        (pending.status.as_str(), pending.generation),
        ("pending", 1)
    );
    assert_eq!(
        poll_pair_status(
            &tx,
            std::slice::from_ref(&intro),
            &[0x22; 32],
            &pairing,
            PairingTimeouts::default()
        )
        .expect("pair status poll must not half-close before reading response"),
        PairStatusOutcome::Confirmed {
            bearer: bearer.into(),
            generation: 2,
            expires_at_ms: 1794412800000,
            daemon_version: "0.5.5.4".into()
        }
    );
}
