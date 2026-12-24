//! Session handshake, RPC validation, write ledger recovery, cross-host
//! isolation, history cursor sync, and atomic JSON store corruption tests.

mod support;

use std::fs;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use mobe_client_core::{
    build_read_request, build_write_request, parse_rpc_response, AtomicJsonStore, ClientError,
    CursorKey, CursorStore, HistoryMessage, InMemoryStore, LedgerKey, LedgerState, MobileSession,
    SessionTimeouts, StoreBackend, TransportError, WriteLedger, WriteOutcome,
    MAX_REQUEST_PARAMS_BYTES, MAX_RESPONSE_RESULT_BYTES, WIRE_VERSION,
};
use serde_json::{json, Value};
use support::{
    decode_frames, intro_a, intro_b, on_err, on_hello, on_ok, whitelist_methods, FakeStream,
    FakeTransport, ReadAction,
};

fn bearer() -> String {
    "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB".into()
}

#[test]
fn handshake_version_mismatch_and_runtime_write_disable_preserve_reads() {
    let t = FakeTransport::new();
    let (s_ver, _) = FakeStream::from_responders(vec![on_err(
        None,
        "not-dispatched",
        "VERSION_MISMATCH",
        json!({"reason": "protocol-version", "client": 1, "daemon": 2}),
    )]);
    t.push(s_ver);
    let mut sess = MobileSession::new(
        t.clone(),
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    match sess.connect().unwrap_err() {
        ClientError::Wire(w) => assert_eq!(w.protocol_version_mismatch(), Some((Some(1), Some(2)))),
        other => panic!("unexpected {other:?}"),
    }

    let ok_status = json!({"phase": "ready", "running": true, "version": "0.5.5.4"});
    let (s, tx) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 3),
        on_ok("daemon.status", ok_status.clone()),
        on_err(
            Some("message.send"),
            "not-dispatched",
            "VERSION_MISMATCH",
            json!({"method": "message.send", "expected": "sha256:a", "received": "sha256:b"}),
        ),
        on_ok("daemon.status", ok_status),
    ]);
    t.push(s);
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    assert_eq!(
        sess.call_read("daemon.status", json!({})).unwrap()["running"],
        true
    );
    assert!(matches!(
        sess.call_read("daemon.status", json!({"owner": "x"})),
        Err(ClientError::ForbiddenIdentityField(_))
    ));

    let op = "opkey_1234567890123456789012";
    assert!(matches!(
        sess.call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": op}),
            op,
            100
        ),
        Err(ClientError::Wire(_))
    ));
    assert!(!sess.descriptor().unwrap().is_writable("message.send"));
    assert_eq!(
        sess.call_read("daemon.status", json!({})).unwrap()["phase"],
        "ready"
    );
    assert_eq!(
        sess.call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": "opkey_2234567890123456789012"}),
            "opkey_2234567890123456789012",
            200
        ),
        Err(ClientError::MethodDisabled("message.send".into()))
    );
    let frames = decode_frames(&tx.lock().unwrap().written);
    assert_eq!(frames.len(), 4);
    assert!(frames[1].get("operationKey").is_none() && frames[2].get("operationKey").is_some());

    let (s_same, tx_same) = FakeStream::from_responders(vec![on_hello("u:owner-a", 4)]);
    let (s_changed, _) = FakeStream::from_responders(vec![Box::new(|req| {
        let mut ms = whitelist_methods();
        let send = ms.iter_mut().find(|m| m.name == "message.send").unwrap();
        send.params_schema = json!({"type": "object", "properties": {"v2": {"type": "boolean"}, "idempotencyKey": {"type": "string"}}});
        send.revision = mobe_client_core::compute_method_revision(send).unwrap().0;
        support::json_frame(support::hello_ok_json(
            req["requestId"].as_str().unwrap(),
            "u:owner-a",
            5,
            ms,
        ))
    })]);
    t.push(s_same);
    t.push(s_changed);
    sess.connect().unwrap();
    assert!(!sess.descriptor().unwrap().is_writable("message.send"));
    assert_eq!(
        sess.call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": "opkey_3234567890123456789012"}),
            "opkey_3234567890123456789012",
            300
        ),
        Err(ClientError::MethodDisabled("message.send".into()))
    );
    assert_eq!(decode_frames(&tx_same.lock().unwrap().written).len(), 1);
    sess.connect().unwrap();
    assert!(sess.descriptor().unwrap().is_writable("message.send"));
}

#[test]
fn write_ledger_persist_guard_unknown_reconcile_and_conversations_post_skip() {
    let t = FakeTransport::new();
    let (s1, tx1) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 1),
        Box::new(|_| ReadAction::Error(TransportError::Timeout)),
    ]);
    let (s2, tx2) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 2),
        on_err(
            Some("conversations.post"),
            "unknown",
            "IPC_TIMEOUT",
            Value::Null,
        ),
    ]);
    let (s3, tx3) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 3),
        on_ok(
            "message.send.key_lookup",
            json!({"status": "accepted", "commandId": "cmd-9", "conversationId": "c1", "messageId": "msg-42"}),
        ),
    ]);
    t.push(s1);
    t.push(s2);
    t.push(s3);

    let mut sess = MobileSession::new(
        t,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    sess.connect().unwrap();
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();

    ledger.backend().fail_next_save(true);
    let op_fail = "opkey_fail_persist_1234567890";
    assert!(matches!(
        sess.call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": op_fail}),
            op_fail,
            100
        ),
        Err(ClientError::StoreIo(_))
    ));
    assert_eq!(decode_frames(&tx1.lock().unwrap().written).len(), 1);

    let op_send = "opkey_send_timeout_1234567890";
    let WriteOutcome::Unknown { key: sk, .. } = sess
        .call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": op_send}),
            op_send,
            200,
        )
        .unwrap()
    else {
        panic!("expected Unknown")
    };
    let op_post = "opkey_post_unknown_1234567890";
    let WriteOutcome::Unknown { key: pk, .. } = sess
        .call_write(
            &mut ledger,
            "conversations.post",
            "g7",
            json!({"idempotencyKey": op_post}),
            op_post,
            300,
        )
        .unwrap()
    else {
        panic!("expected Unknown")
    };
    assert!(matches!(
        sess.call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": op_send}),
            op_send,
            400
        ),
        Err(ClientError::CannotResendUnknown(_))
    ));

    let rep = sess.reconcile_unknown_writes(&mut ledger, 500).unwrap();
    assert_eq!(
        (rep.settled, rep.skipped_unsupported),
        (vec![sk.clone()], vec![pk.clone()])
    );
    assert_eq!(ledger.get(&sk).unwrap().state, LedgerState::Settled);
    assert_eq!(
        ledger
            .get(&sk)
            .unwrap()
            .receipt
            .as_ref()
            .unwrap()
            .message_id
            .as_deref(),
        Some("msg-42")
    );
    assert_eq!(ledger.get(&pk).unwrap().state, LedgerState::Unknown);
    assert!(tx2.lock().unwrap().closed);
    let f3 = decode_frames(&tx3.lock().unwrap().written);
    assert!(f3
        .iter()
        .all(|f| f.get("method").and_then(Value::as_str) != Some("message.send")));
    assert_eq!(
        f3.iter()
            .filter(|f| f.get("method").and_then(Value::as_str) == Some("message.send.key_lookup"))
            .count(),
        1
    );
}

#[test]
fn cross_host_isolation_and_rpc_limits_and_unknown_lookup() {
    let ms = whitelist_methods();
    let send_m = ms.iter().find(|m| m.name == "message.send").unwrap();
    let read_m = ms.iter().find(|m| m.name == "daemon.status").unwrap();
    assert!(matches!(
        build_read_request(
            "r_1234567890123456789012".into(),
            read_m,
            json!({"b": "x".repeat(MAX_REQUEST_PARAMS_BYTES + 8)})
        ),
        Err(ClientError::ParamsTooLarge { .. })
    ));
    assert!(matches!(
        build_write_request(
            "r_1234567890123456789012".into(),
            send_m,
            json!({"idempotencyKey": "different_123456789012345678"}),
            "opkey_mismatch_1234567890123".into()
        ),
        Err(ClientError::InvalidRequest(_))
    ));
    let mut undeclared = send_m.clone();
    undeclared.params_schema = json!({"type": "object", "properties": {}});
    let params = json!({"idempotencyKey": "different_123456789012345678"});
    let request = build_write_request(
        "r_1234567890123456789012".into(),
        &undeclared,
        params.clone(),
        "opkey_mismatch_1234567890123".into(),
    )
    .unwrap();
    assert_eq!(request.params, params);
    let huge = json!({"wire": WIRE_VERSION, "type": "response", "requestId": "r_1234567890123456789012", "ok": true, "method": "daemon.status", "dispatch": "dispatched", "result": {"b": "y".repeat(MAX_RESPONSE_RESULT_BYTES + 8)}}).to_string();
    assert!(matches!(
        parse_rpc_response(&huge, "r_1234567890123456789012", "daemon.status"),
        Err(ClientError::ResponseTooLarge { .. })
    ));

    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    let ka = LedgerKey {
        owner_scope: "u:owner-a".into(),
        target_host: intro_a().target_host,
        method: "message.send".into(),
        resource: "c-a".into(),
        operation_key: "opkey_host_a_1234567890123456".into(),
    };
    ledger
        .record_pending(ka.clone(), 1, "sha256:abc".into(), 100)
        .unwrap();
    ledger.mark_unknown(&ka, 200).unwrap();

    let t = FakeTransport::new();
    let (sa1, txa1) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 1),
        Box::new(|req| {
            let mut both = support::encode_frame(
                json!({"wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"], "ok": true, "method": "daemon.status", "dispatch": "dispatched", "result": {"phase": "ready", "running": true, "version": "0.5.5.4"}})
                    .to_string()
                    .as_bytes(),
            );
            both.extend_from_slice(&support::encode_frame(
                json!({"wire": WIRE_VERSION, "type": "response", "requestId": "r_late_reply_from_host_a1", "ok": true, "method": "daemon.status", "dispatch": "dispatched", "result": {"phase": "late"}})
                    .to_string()
                    .as_bytes(),
            ));
            ReadAction::Bytes(both)
        }),
    ]);
    let (sb, txb) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 1),
        on_ok(
            "daemon.status",
            json!({"phase": "host-b", "running": true, "version": "0.5.5.4"}),
        ),
    ]);
    let (sa2, _) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 2),
        on_ok(
            "message.send.key_lookup",
            json!({"status": "unknown", "reason": "not-found"}),
        ),
    ]);
    t.push(sa1);
    t.push(sb);
    t.push(sa2);

    let mut sess = MobileSession::new(
        t,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    assert_eq!(
        sess.call_read("daemon.status", json!({})).unwrap()["phase"],
        "ready"
    );
    assert!(!txa1.lock().unwrap().closed);

    sess.switch_host(intro_b(), bearer());
    assert!(txa1.lock().unwrap().closed && txa1.lock().unwrap().unread_bytes > 0);
    let rb = sess.reconcile_unknown_writes(&mut ledger, 300).unwrap();
    assert!(
        rb.settled.is_empty()
            && rb.still_unknown.is_empty()
            && decode_frames(&txb.lock().unwrap().written).len() == 1
    );
    assert_eq!(
        sess.call_read("daemon.status", json!({})).unwrap()["phase"],
        "host-b"
    );
    assert_eq!(ledger.get(&ka).unwrap().state, LedgerState::Unknown);

    sess.switch_host(intro_a(), bearer());
    assert_eq!(
        sess.reconcile_unknown_writes(&mut ledger, 400)
            .unwrap()
            .still_unknown,
        vec![ka.clone()]
    );
    assert_eq!(ledger.get(&ka).unwrap().state, LedgerState::Unknown);
}

fn history_entry(conversation_id: &str, message_id: &str, text: &str) -> Value {
    json!({
        "kind": "message",
        "messageId": message_id,
        "conversationId": conversation_id,
        "from": "user:alice",
        "to": "agent:alice:node:worker",
        "intent": "request",
        "createdAtMs": 1790000000000i64,
        "message": text,
        "messageClass": "interaction",
        "origin": {}
    })
}

fn history_page(
    conversation_id: &str,
    mode: &str,
    entries: Vec<Value>,
    next_cursor: Option<&str>,
    head_cursor: Option<&str>,
) -> Value {
    json!({
        "ok": true,
        "conversationId": conversation_id,
        "legacyConversationId": "conversation-1",
        "mode": mode,
        "entries": entries,
        "nextCursor": next_cursor,
        "headCursor": head_cursor,
        "pageCompleteness": "complete",
        "recordAvailable": true
    })
}

#[test]
fn cursor_sync_dedup_bad_cursor_reset_and_atomic_store_corruption_recovery() {
    let cid = "c.conversationoneaaaaaaaaaaa";
    let t = FakeTransport::new();
    let (s, tx) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 4),
        on_ok(
            "conversations.history",
            history_page(
                cid,
                "tail",
                vec![
                    history_entry("conversation-1", "m1", "first"),
                    history_entry("conversation-1", "m2", "second"),
                ],
                None,
                Some("cur-1"),
            ),
        ),
        on_ok(
            "conversations.history",
            history_page(
                cid,
                "after",
                vec![
                    history_entry("conversation-1", "m2", "second"),
                    history_entry("conversation-1", "m3", "third"),
                ],
                Some("cur-2"),
                Some("cur-head-skip"),
            ),
        ),
        on_ok(
            "conversations.history",
            history_page(
                cid,
                "after",
                vec![history_entry("conversation-1", "m4", "fourth")],
                None,
                Some("cur-3"),
            ),
        ),
        on_ok(
            "conversations.history",
            history_page(cid, "after", vec![], None, None),
        ),
        on_err(
            Some("conversations.history"),
            "dispatched",
            "INVALID_ARGUMENT",
            Value::Null,
        ),
        on_ok(
            "conversations.history",
            history_page(
                cid,
                "tail",
                vec![
                    history_entry("conversation-1", "m4", "fourth"),
                    history_entry("conversation-1", "m5", "fifth"),
                ],
                None,
                Some("cur-4"),
            ),
        ),
        on_ok(
            "conversations.history",
            json!({"messages": [{"messageId": "m-old"}], "nextCursor": "cur-bad"}),
        ),
        on_err(
            Some("conversations.history"),
            "unknown",
            "INVALID_ARGUMENT",
            Value::Null,
        ),
    ]);
    t.push(s);

    let mut sess = MobileSession::new(
        t,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    let mut cursors = CursorStore::open(InMemoryStore::new()).unwrap();
    let mut msgs: Vec<HistoryMessage> = Vec::new();
    let key = CursorKey::history("u:owner-a", intro_a().target_host, cid);

    let r1 = sess.sync_history(&mut cursors, cid, &mut msgs, 1).unwrap();
    assert_eq!(
        (
            r1.added_count,
            r1.reset_due_to_bad_cursor,
            r1.cursor.as_deref()
        ),
        (2, false, Some("cur-1"))
    );
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-1");

    let r2 = sess.sync_history(&mut cursors, cid, &mut msgs, 2).unwrap();
    assert_eq!((r2.added_count, r2.cursor.as_deref()), (1, Some("cur-2")));
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-2");

    let r3 = sess.sync_history(&mut cursors, cid, &mut msgs, 3).unwrap();
    assert_eq!((r3.added_count, r3.cursor.as_deref()), (1, Some("cur-3")));
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-3");

    let r4 = sess.sync_history(&mut cursors, cid, &mut msgs, 4).unwrap();
    assert_eq!((r4.added_count, r4.cursor.as_deref()), (0, Some("cur-3")));
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-3");

    let r5 = sess.sync_history(&mut cursors, cid, &mut msgs, 5).unwrap();
    assert!(r5.reset_due_to_bad_cursor && r5.added_count == 1);
    assert_eq!(r5.cursor.as_deref(), Some("cur-4"));
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-4");
    assert_eq!(
        msgs.iter()
            .map(|m| m.message_id.as_str())
            .collect::<Vec<_>>(),
        vec!["m1", "m2", "m3", "m4", "m5"]
    );
    assert!(matches!(
        sess.sync_history(&mut cursors, cid, &mut msgs, 6),
        Err(ClientError::InvalidResponse(_))
    ));
    assert!(matches!(
        sess.sync_history(&mut cursors, cid, &mut msgs, 7),
        Err(ClientError::Wire(_))
    ));
    assert_eq!(cursors.get(&key).unwrap().cursor, "cur-4");
    let reqs = decode_frames(&tx.lock().unwrap().written);
    assert_eq!(
        (
            reqs[1]["params"]["mode"].as_str(),
            reqs[2]["params"]["mode"].as_str(),
            reqs[2]["params"]["cursor"].as_str(),
            reqs[3]["params"]["cursor"].as_str(),
            reqs[5]["params"]["mode"].as_str(),
            reqs[6]["params"]["mode"].as_str(),
        ),
        (
            Some("tail"),
            Some("after"),
            Some("cur-1"),
            Some("cur-2"),
            Some("after"),
            Some("tail"),
        )
    );

    let dir = std::env::temp_dir().join(format!(
        "mobe-cc-{}",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let sub = dir.join("private");
    let store = AtomicJsonStore::new(sub.join("ledger.json"));
    store.save(&json!({"entries": [{"id": "first"}]})).unwrap();
    store.save(&json!({"entries": [{"id": "second"}]})).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let dir_mode = fs::metadata(&sub).unwrap().permissions().mode();
        let file_mode = fs::metadata(sub.join("ledger.json"))
            .unwrap()
            .permissions()
            .mode();
        let bak_mode = fs::metadata(store.backup_path())
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(dir_mode & 0o077, 0);
        assert_eq!(file_mode & 0o077, 0);
        assert_eq!(bak_mode & 0o077, 0);
    }
    fs::write(sub.join("ledger.json"), b"{corrupted").unwrap();
    assert_eq!(
        store.load().unwrap(),
        Some(json!({"entries": [{"id": "second"}]}))
    );
    assert!(store.last_recovered_from_backup());
    fs::write(store.backup_path(), b"{also-corrupted").unwrap();
    assert!(matches!(store.load(), Err(ClientError::StoreCorrupted(_))));
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn idle_stream_reconnects_before_write_and_server_close_errors_disconnect() {
    let base = Instant::now();
    let elapsed_secs = Arc::new(AtomicU64::new(0));
    let clock_secs = Arc::clone(&elapsed_secs);
    let t = FakeTransport::new();
    let (s1, tx1) = FakeStream::from_responders(vec![on_hello("u:owner-a", 1)]);
    let (s2, tx2) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 2),
        on_ok(
            "message.send",
            json!({"commandId": "cmd-1", "conversationId": "c1", "messageId": "m-1"}),
        ),
    ]);
    t.push(s1);
    t.push(s2);

    let mut sess = MobileSession::new(
        t.clone(),
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    )
    .with_clock(move || base + Duration::from_secs(clock_secs.load(Ordering::SeqCst)));
    sess.connect().unwrap();
    elapsed_secs.store(46, Ordering::SeqCst);

    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    let op = "opkey_idle_write_123456789012";
    let outcome = sess
        .call_write(
            &mut ledger,
            "message.send",
            "c1",
            json!({"idempotencyKey": op}),
            op,
            100,
        )
        .unwrap();
    let WriteOutcome::Settled { key, .. } = outcome else {
        panic!("expected Settled after idle reconnect, got {outcome:?}");
    };
    assert_eq!(ledger.get(&key).unwrap().state, LedgerState::Settled);
    assert!(tx1.lock().unwrap().closed);
    assert_eq!(decode_frames(&tx1.lock().unwrap().written).len(), 1);
    assert_eq!(decode_frames(&tx2.lock().unwrap().written).len(), 2);

    for code in [
        "IPC_TIMEOUT",
        "INVALID_RESPONSE",
        "DAEMON_ERROR",
        "RATE_LIMITED",
    ] {
        let te = FakeTransport::new();
        let (se1, txe1) = FakeStream::from_responders(vec![
            on_hello("u:owner-a", 3),
            on_err(Some("daemon.status"), "not-dispatched", code, Value::Null),
        ]);
        let (se2, txe2) = FakeStream::from_responders(vec![
            on_hello("u:owner-a", 4),
            on_ok(
                "daemon.status",
                json!({"phase": "ready", "running": true, "version": "0.5.5.4"}),
            ),
        ]);
        te.push(se1);
        te.push(se2);
        let mut se = MobileSession::new(
            te,
            intro_a(),
            [0x11; 32],
            bearer(),
            SessionTimeouts::default(),
        );
        assert!(matches!(
            se.call_read("daemon.status", json!({})),
            Err(ClientError::Wire(_))
        ));
        assert!(se.descriptor().is_none() && txe1.lock().unwrap().closed);
        assert_eq!(
            se.call_read("daemon.status", json!({})).unwrap()["running"],
            true
        );
        assert_eq!(decode_frames(&txe2.lock().unwrap().written).len(), 2);
    }

    let tm = FakeTransport::new();
    let (sm1, txm1) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 5),
        Box::new(|_| {
            support::json_frame(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": "r_wrong_request_id_0000",
                "ok": true,
                "method": "daemon.status",
                "dispatch": "dispatched",
                "result": {}
            }))
        }),
    ]);
    let (sm2, txm2) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 6),
        on_ok(
            "daemon.status",
            json!({"phase": "ready", "running": true, "version": "0.5.5.4"}),
        ),
    ]);
    tm.push(sm1);
    tm.push(sm2);
    let mut sm = MobileSession::new(
        tm,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    assert!(matches!(
        sm.call_read("daemon.status", json!({})),
        Err(ClientError::InvalidResponse(_))
    ));
    assert!(sm.descriptor().is_none() && txm1.lock().unwrap().closed);
    assert_eq!(
        sm.call_read("daemon.status", json!({})).unwrap()["running"],
        true
    );
    assert_eq!(decode_frames(&txm2.lock().unwrap().written).len(), 2);
}

#[test]
fn pending_write_upgrades_to_unknown_on_reopen_after_crash() {
    let dir = std::env::temp_dir().join(format!(
        "mobe-cc-crash-{}",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let path = dir.join("ledger.json");
    let key = LedgerKey {
        owner_scope: "u:owner-a".into(),
        target_host: intro_a().target_host,
        method: "message.send".into(),
        resource: "c1".into(),
        operation_key: "opkey_crash_pending_1234567890".into(),
    };
    {
        let mut ledger = WriteLedger::open(AtomicJsonStore::new(&path)).unwrap();
        ledger
            .record_pending(key.clone(), 1, "sha256:abc".into(), 100)
            .unwrap();
    }
    let mut reopened = WriteLedger::open(AtomicJsonStore::new(&path)).unwrap();
    assert_eq!(reopened.get(&key).unwrap().state, LedgerState::Unknown);
    assert_eq!(
        reopened
            .unknown_for_host("u:owner-a", &key.target_host)
            .len(),
        1
    );
    assert!(matches!(
        reopened.record_pending(key.clone(), 2, "sha256:abc".into(), 200),
        Err(ClientError::CannotResendUnknown(_))
    ));
    let reopened_again = WriteLedger::open(AtomicJsonStore::new(&path)).unwrap();
    assert_eq!(
        reopened_again.get(&key).unwrap().state,
        LedgerState::Unknown
    );
    let _ = fs::remove_dir_all(&dir);
}
