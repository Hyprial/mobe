//! Per-method compatibility, negotiated metadata, deadlines, and retry safety tests.

mod support;

use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, ClientError, HelloOk, InMemoryStore,
    LedgerState, MethodDescriptor, MobileSession, SessionTimeouts, TransportError,
    ValidatedDescriptor, WriteLedger, WriteOutcome, CAPABILITY_METHOD_METADATA,
};
use serde_json::json;
use support::{
    decode_frames, hello_ok_json, intro_a, json_frame, on_err, on_hello, on_ok, whitelist_methods,
    FakeStream, FakeTransport, ReadAction,
};

fn bearer() -> String {
    "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB".into()
}

fn method(name: &str, mutates: bool) -> MethodDescriptor {
    let mut method = MethodDescriptor {
        name: name.into(),
        callable: true,
        state: "available".into(),
        mutates,
        mode: None,
        revision: String::new(),
        params_schema: json!({"type": "object", "properties": {}}),
        result_schema: json!({"type": "object"}),
        confirmation: None,
        preview: None,
        preview_of: None,
        timeout_ms: None,
    };
    method.revision = compute_method_revision(&method).unwrap().0;
    method
}

fn metadata_hello(methods: Vec<MethodDescriptor>) -> (String, HelloOk) {
    let id = "h_1234567890123456789012".to_string();
    let mut raw = hello_ok_json(&id, "u:owner-a", 7, methods);
    raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
    (id.clone(), serde_json::from_value(raw).unwrap())
}

fn validated(methods: Vec<MethodDescriptor>) -> ValidatedDescriptor {
    let (id, hello) = metadata_hello(methods);
    ValidatedDescriptor::validate(hello, &id).unwrap()
}

#[test]
fn digest_skew_keeps_unpaired_reads_and_disables_only_the_bad_write() {
    let mut methods = whitelist_methods();
    for name in ["daemon.status", "message.send"] {
        methods
            .iter_mut()
            .find(|method| method.name == name)
            .unwrap()
            .revision = format!("sha256:{}", "f".repeat(64));
    }
    let descriptor = validated(methods);
    assert!(descriptor.is_readable("daemon.status"));
    assert!(descriptor.is_readable("conversations.list"));
    assert!(!descriptor.is_writable("message.send"));
    assert!(descriptor.is_writable("conversations.post"));
    assert_eq!(descriptor.diagnostics().len(), 2);
    assert_eq!(descriptor.incompatible_methods(), vec!["message.send"]);
    let projection = descriptor.backend_projection();
    let read = projection
        .methods
        .iter()
        .find(|method| method.name == "daemon.status")
        .unwrap();
    assert!(read.callable && read.state == "available");
}

#[test]
fn preview_and_execute_are_disabled_together_for_either_digest_skew() {
    let mut preview = method("agent.destroy.preview", false);
    preview.confirmation = Some("preview".into());
    preview.preview = Some(json!({"operationField": "operationId"}));
    preview.revision = compute_method_revision(&preview).unwrap().0;
    let mut execute = method("agent.destroy", true);
    execute.confirmation = Some("execute".into());
    execute.preview_of = Some(preview.name.clone());
    execute.revision = compute_method_revision(&execute).unwrap().0;
    let pair = vec![preview, execute, method("daemon.status", false)];

    for broken in ["agent.destroy.preview", "agent.destroy"] {
        let mut methods = pair.clone();
        methods
            .iter_mut()
            .find(|method| method.name == broken)
            .unwrap()
            .revision = format!("sha256:{}", "e".repeat(64));
        let descriptor = validated(methods);
        assert!(!descriptor.is_readable("agent.destroy.preview"));
        assert!(!descriptor.is_writable("agent.destroy"));
        assert!(descriptor.is_readable("daemon.status"));
        assert_eq!(
            descriptor.incompatible_methods(),
            vec!["agent.destroy", "agent.destroy.preview"]
        );
    }
}

#[test]
fn timeout_metadata_is_lenient_capped_and_excluded_from_revisions() {
    let original = method("daemon.status", false);
    let mut timed = original.clone();
    timed.timeout_ms = Some(45_000);
    assert_eq!(
        compute_method_revision(&original).unwrap(),
        compute_method_revision(&timed).unwrap()
    );
    assert_eq!(
        compute_catalog_digest(&[original.clone()]).unwrap(),
        compute_catalog_digest(std::slice::from_ref(&timed)).unwrap()
    );

    for value in [
        json!(0),
        json!(-1),
        json!("15"),
        json!(null),
        json!(true),
        json!([]),
        json!({}),
    ] {
        let (id, hello) = metadata_hello(vec![original.clone()]);
        let mut raw = serde_json::to_value(hello).unwrap();
        raw["methods"][0]["timeoutSeconds"] = value;
        let hello: HelloOk = serde_json::from_value(raw).unwrap();
        let descriptor = ValidatedDescriptor::validate(hello, &id).unwrap();
        assert_eq!(descriptor.method("daemon.status").unwrap().timeout_ms, None);
    }

    for (value, expected) in [
        (json!(0.125), 125),
        (json!(1.5), 1_500),
        (json!(1_000), 120_000),
    ] {
        let (id, hello) = metadata_hello(vec![original.clone()]);
        let mut raw = serde_json::to_value(hello).unwrap();
        raw["methods"][0]["timeoutSeconds"] = value;
        let hello: HelloOk = serde_json::from_value(raw).unwrap();
        let descriptor = ValidatedDescriptor::validate(hello, &id).unwrap();
        assert_eq!(
            descriptor.method("daemon.status").unwrap().timeout_ms,
            Some(expected)
        );
    }

    let (id, hello) = metadata_hello(vec![timed]);
    let mut raw = serde_json::to_value(hello).unwrap();
    raw.as_object_mut().unwrap().remove("capabilities");
    let hello: HelloOk = serde_json::from_value(raw).unwrap();
    let descriptor = ValidatedDescriptor::validate(hello, &id).unwrap();
    assert_eq!(descriptor.method("daemon.status").unwrap().timeout_ms, None);
}

#[test]
fn each_rpc_uses_its_negotiated_deadline_or_the_existing_default() {
    let transport = FakeTransport::new();
    let mut methods = whitelist_methods();
    methods
        .iter_mut()
        .find(|method| method.name == "daemon.status")
        .unwrap()
        .timeout_ms = Some(2_000);
    let (stream, transcript) = FakeStream::from_responders(vec![
        Box::new(move |request| {
            let mut raw = hello_ok_json(
                request["requestId"].as_str().unwrap(),
                "u:owner-a",
                1,
                methods.clone(),
            );
            raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
            json_frame(raw)
        }),
        on_ok("daemon.status", json!({"running": true})),
        on_ok("conversations.list", json!({"conversations": []})),
    ]);
    transport.push(stream);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    session.call_read("daemon.status", json!({})).unwrap();
    session.call_read("conversations.list", json!({})).unwrap();
    let transcript = transcript.lock().unwrap();
    let expected = [30_000, 12_000, 15_000];
    for (actual, expected) in transcript.write_timeouts.iter().zip(expected) {
        assert!((expected - 1_000..=expected).contains(actual));
    }
    for (timeouts, expected) in transcript.read_timeouts.chunks(2).zip(expected) {
        assert_eq!(timeouts.len(), 2);
        for actual in timeouts {
            assert!((expected - 1_000..=expected).contains(actual));
        }
    }
}

#[test]
fn runtime_read_version_mismatch_disables_only_that_read() {
    let transport = FakeTransport::new();
    let (stream, transcript) = FakeStream::from_responders(vec![
        on_hello("u:owner-a", 1),
        on_err(
            Some("daemon.status"),
            "not-dispatched",
            "VERSION_MISMATCH",
            json!({"method": "daemon.status", "expected": "sha256:a", "received": "sha256:b"}),
        ),
        on_ok("conversations.list", json!({"conversations": []})),
    ]);
    transport.push(stream);
    let (reconnected, _) = FakeStream::from_responders(vec![on_hello("u:owner-a", 2)]);
    transport.push(reconnected);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    assert!(matches!(
        session.call_read("daemon.status", json!({})),
        Err(ClientError::Wire(_))
    ));
    assert!(!session.descriptor().unwrap().is_readable("daemon.status"));
    session.call_read("conversations.list", json!({})).unwrap();
    assert!(matches!(
        session.call_read("daemon.status", json!({})),
        Err(ClientError::MethodDisabled(_))
    ));
    assert_eq!(decode_frames(&transcript.lock().unwrap().written).len(), 3);
    session.connect().unwrap();
    assert!(!session.descriptor().unwrap().is_readable("daemon.status"));
    assert!(session
        .descriptor()
        .unwrap()
        .is_readable("conversations.list"));
}

#[test]
fn write_without_a_business_key_stays_unknown_and_is_never_resent() {
    let mut methods = whitelist_methods();
    methods.push(method("agent.update", true));
    let hello_methods = methods.clone();
    let transport = FakeTransport::new();
    let (first, first_transcript) = FakeStream::from_responders(vec![
        Box::new(move |request| {
            json_frame(hello_ok_json(
                request["requestId"].as_str().unwrap(),
                "u:owner-a",
                1,
                hello_methods.clone(),
            ))
        }),
        Box::new(|_| ReadAction::Error(TransportError::Timeout)),
    ]);
    transport.push(first);
    let second_methods = methods.clone();
    let (second, second_transcript) = FakeStream::from_responders(vec![Box::new(move |request| {
        json_frame(hello_ok_json(
            request["requestId"].as_str().unwrap(),
            "u:owner-a",
            2,
            second_methods.clone(),
        ))
    })]);
    transport.push(second);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    let operation_key = "opkey_without_business_key_1234";
    let outcome = session
        .call_write(
            &mut ledger,
            "agent.update",
            "agent-1",
            json!({"name": "new-name"}),
            operation_key,
            100,
        )
        .unwrap();
    let WriteOutcome::Unknown { key, .. } = outcome else {
        panic!("expected an unknown write outcome")
    };
    let first_frames = decode_frames(&first_transcript.lock().unwrap().written);
    assert_eq!(first_frames.len(), 2);
    assert_eq!(first_frames[1]["operationKey"], operation_key);
    assert!(first_frames[1]["params"].get("idempotencyKey").is_none());

    let report = session.reconcile_unknown_writes(&mut ledger, 200).unwrap();
    assert_eq!(report.skipped_unsupported, vec![key.clone()]);
    assert_eq!(ledger.get(&key).unwrap().state, LedgerState::Unknown);
    assert!(report.settled.is_empty());
    let second_frames = decode_frames(&second_transcript.lock().unwrap().written);
    assert_eq!(second_frames.len(), 1);
    assert_eq!(
        first_frames
            .iter()
            .chain(second_frames.iter())
            .filter(|frame| frame["method"] == "agent.update")
            .count(),
        1
    );
}
