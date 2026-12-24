//! Per-method compatibility, negotiated metadata, deadlines, and retry safety tests.

mod support;

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, ClientError, HelloOk, InMemoryStore,
    LedgerKey, LedgerState, MethodDescriptor, MobileSession, SessionTimeouts, StoreBackend,
    TransportError, ValidatedDescriptor, WriteLedger, WriteOutcome, CAPABILITY_METHOD_METADATA,
    CAPABILITY_SERVER_STREAM,
};
use serde_json::{json, Value};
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

fn preview_method(name: &str) -> MethodDescriptor {
    let mut preview = method(name, false);
    preview.confirmation = Some("preview".into());
    preview.preview = Some(json!({
        "operationField": "operationId",
        "expiresField": "expiresAt",
        "summaryField": "summary",
        "ttlSeconds": 300,
        "binds": ["caller", "method", "paramsDigest", "expiry"]
    }));
    preview.result_schema = json!({
        "type": "object",
        "properties": {
            "operationId": {"type": "string"},
            "expiresAt": {"type": "string"},
            "summary": {"type": "string"}
        },
        "required": ["operationId", "expiresAt"]
    });
    preview.revision = compute_method_revision(&preview).unwrap().0;
    preview
}

fn execute_method(name: &str, preview: &str) -> MethodDescriptor {
    let mut execute = method(name, true);
    execute.confirmation = Some("execute".into());
    execute.preview_of = Some(preview.into());
    execute.params_schema = json!({
        "type": "object",
        "additionalProperties": false,
        "properties": {"operationId": {"type": "string"}},
        "required": ["operationId"]
    });
    execute.revision = compute_method_revision(&execute).unwrap().0;
    execute
}

fn confirmation_group() -> Vec<MethodDescriptor> {
    vec![
        preview_method("agent.destroy.preview"),
        execute_method("agent.destroy", "agent.destroy.preview"),
        execute_method("agent.cleanup", "agent.destroy.preview"),
        method("daemon.status", false),
    ]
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
    let standalone = validated(vec![preview_method("agent.inspect.preview")]);
    assert!(standalone.is_readable("agent.inspect.preview"));

    let pair = vec![
        preview_method("agent.destroy.preview"),
        execute_method("agent.destroy", "agent.destroy.preview"),
        method("daemon.status", false),
    ];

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

fn assert_group_disabled(descriptor: &ValidatedDescriptor) {
    assert!(!descriptor.is_readable("agent.destroy.preview"));
    assert!(!descriptor.is_writable("agent.destroy"));
    assert!(!descriptor.is_writable("agent.cleanup"));
    assert!(descriptor.is_readable("daemon.status"));
}

fn assert_execute_never_dispatched(methods: Vec<MethodDescriptor>) {
    let transport = FakeTransport::new();
    let hello_methods = methods.clone();
    let (stream, transcript) = FakeStream::from_responders(vec![Box::new(move |request| {
        let mut raw = hello_ok_json(
            request["requestId"].as_str().unwrap(),
            "u:owner-a",
            1,
            hello_methods.clone(),
        );
        raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
        json_frame(raw)
    })]);
    transport.push(stream);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    session.connect().unwrap();
    assert_group_disabled(session.descriptor().unwrap());
    let operation_key = "opkey_invalid_preview_123456";
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    assert!(matches!(
        session.call_write(
            &mut ledger,
            "agent.destroy",
            "agent-1",
            json!({"operationId": "operation-1"}),
            operation_key,
            100,
        ),
        Err(ClientError::MethodDisabled(_))
    ));
    assert_eq!(decode_frames(&transcript.lock().unwrap().written).len(), 1);
    let key = LedgerKey {
        owner_scope: "u:owner-a".into(),
        target_host: intro_a().target_host,
        method: "agent.destroy".into(),
        resource: "agent-1".into(),
        operation_key: operation_key.into(),
    };
    assert!(ledger.get(&key).is_none());
}

#[test]
fn malformed_preview_metadata_disables_the_group_before_dispatch() {
    for malformed in [
        json!(true),
        json!(7),
        json!("preview"),
        json!({"operationField": "operationId"}),
        json!({
            "operationField": "operationId",
            "expiresField": "expiresAt",
            "summaryField": "summary",
            "ttlSeconds": 300,
            "binds": ["caller", "method", "paramsDigest", "expiry"],
            "futureConfirmation": true
        }),
    ] {
        let mut methods = confirmation_group();
        let preview = methods
            .iter_mut()
            .find(|method| method.name == "agent.destroy.preview")
            .unwrap();
        preview.preview = Some(malformed);
        preview.revision = compute_method_revision(preview).unwrap().0;
        assert_execute_never_dispatched(methods);
    }
}

#[test]
fn unknown_confirmation_disables_writes_but_preserves_an_unpaired_read() {
    let mut methods = confirmation_group();
    let execute = methods
        .iter_mut()
        .find(|method| method.name == "agent.destroy")
        .unwrap();
    execute.confirmation = Some("future-confirmation".into());
    execute.revision = compute_method_revision(execute).unwrap().0;
    assert_execute_never_dispatched(methods);

    let mut read = method("daemon.status", false);
    read.confirmation = Some("future-confirmation".into());
    read.revision = compute_method_revision(&read).unwrap().0;
    assert!(validated(vec![read]).is_readable("daemon.status"));
}

#[test]
fn a_streaming_preview_disables_its_executes() {
    let mut methods = confirmation_group();
    methods[0].mode = Some("server-stream".into());
    methods[0].revision = compute_method_revision(&methods[0]).unwrap().0;
    let (id, mut hello) = metadata_hello(methods);
    hello.capabilities = vec![
        CAPABILITY_SERVER_STREAM.into(),
        CAPABILITY_METHOD_METADATA.into(),
    ];
    let descriptor = ValidatedDescriptor::validate(hello, &id).unwrap();
    assert!(!descriptor.is_writable("agent.destroy"));
    assert!(!descriptor.is_writable("agent.cleanup"));
    assert!(descriptor.is_readable("daemon.status"));
}

#[test]
fn a_preview_that_names_a_read_does_not_disable_that_read() {
    let mut methods = confirmation_group();
    methods[0].preview_of = Some("daemon.status".into());
    methods[0].revision = compute_method_revision(&methods[0]).unwrap().0;
    assert_group_disabled(&validated(methods));
}

#[test]
fn a_bad_preview_does_not_disable_the_group_it_wrongly_names() {
    let mut methods = confirmation_group();
    let mut bad = preview_method("bad.preview");
    bad.mutates = true;
    bad.preview_of = Some("agent.destroy.preview".into());
    bad.revision = compute_method_revision(&bad).unwrap().0;
    methods.push(bad);
    methods.push(execute_method("bad.execute", "bad.preview"));
    let descriptor = validated(methods);
    assert_eq!(
        descriptor.incompatible_methods(),
        vec!["bad.execute", "bad.preview"]
    );
    assert!(descriptor.is_readable("agent.destroy.preview"));
    assert!(descriptor.is_writable("agent.destroy"));
    assert!(descriptor.is_writable("agent.cleanup"));
}

#[test]
fn one_preview_disables_all_execute_methods_for_initial_revision_skew() {
    let valid = validated(confirmation_group());
    assert!(valid.is_readable("agent.destroy.preview"));
    assert!(valid.is_writable("agent.destroy"));
    assert!(valid.is_writable("agent.cleanup"));

    for broken in ["agent.destroy.preview", "agent.destroy"] {
        let mut methods = confirmation_group();
        methods
            .iter_mut()
            .find(|method| method.name == broken)
            .unwrap()
            .revision = format!("sha256:{}", "e".repeat(64));
        assert_group_disabled(&validated(methods));
    }
}

#[test]
fn runtime_preview_mismatch_disables_all_executes_and_survives_reconnect() {
    let transport = FakeTransport::new();
    let first_methods = confirmation_group();
    let (first, _) = FakeStream::from_responders(vec![
        Box::new(move |request| {
            let mut raw = hello_ok_json(
                request["requestId"].as_str().unwrap(),
                "u:owner-a",
                1,
                first_methods.clone(),
            );
            raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
            json_frame(raw)
        }),
        on_err(
            Some("agent.destroy.preview"),
            "not-dispatched",
            "VERSION_MISMATCH",
            json!({"method": "agent.destroy.preview"}),
        ),
    ]);
    transport.push(first);
    let second_methods = confirmation_group();
    let (second, second_transcript) = FakeStream::from_responders(vec![Box::new(move |request| {
        let mut raw = hello_ok_json(
            request["requestId"].as_str().unwrap(),
            "u:owner-a",
            2,
            second_methods.clone(),
        );
        raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
        json_frame(raw)
    })]);
    transport.push(second);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    assert!(matches!(
        session.call_read("agent.destroy.preview", json!({})),
        Err(ClientError::Wire(_))
    ));
    assert_group_disabled(session.descriptor().unwrap());
    session.connect().unwrap();
    assert_group_disabled(session.descriptor().unwrap());
    assert_eq!(
        decode_frames(&second_transcript.lock().unwrap().written).len(),
        1
    );
}

fn write_with_business_declaration(declared: bool) -> MethodDescriptor {
    let mut method = method("agent.update", true);
    if declared {
        method.params_schema["properties"] = json!({"idempotencyKey": {"type": "string"}});
        method.revision = compute_method_revision(&method).unwrap().0;
    }
    method
}

#[test]
fn idle_reconnect_prepares_business_params_from_the_new_catalog() {
    for old_declared in [true, false] {
        let transport = FakeTransport::new();
        let old_methods = vec![write_with_business_declaration(old_declared)];
        let (first, first_transcript) =
            FakeStream::from_responders(vec![Box::new(move |request| {
                json_frame(hello_ok_json(
                    request["requestId"].as_str().unwrap(),
                    "u:owner-a",
                    1,
                    old_methods.clone(),
                ))
            })]);
        transport.push(first);
        let new_methods = vec![write_with_business_declaration(!old_declared)];
        let (second, second_transcript) = FakeStream::from_responders(vec![
            Box::new(move |request| {
                json_frame(hello_ok_json(
                    request["requestId"].as_str().unwrap(),
                    "u:owner-a",
                    2,
                    new_methods.clone(),
                ))
            }),
            on_ok("agent.update", json!({"ok": true})),
        ]);
        transport.push(second);
        let base = Instant::now();
        let elapsed = Arc::new(AtomicU64::new(0));
        let clock = Arc::clone(&elapsed);
        let mut session = MobileSession::new(
            transport,
            intro_a(),
            [0x11; 32],
            bearer(),
            SessionTimeouts::default(),
        )
        .with_clock(move || base + Duration::from_secs(clock.load(Ordering::SeqCst)));
        session.connect().unwrap();
        elapsed.store(46, Ordering::SeqCst);
        let params = json!({"name": "new-name"});
        let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
        let outcome = session
            .call_write_with_catalog_key(
                &mut ledger,
                "agent.update",
                "agent-1",
                params.clone(),
                100,
            )
            .unwrap();
        assert!(matches!(outcome, WriteOutcome::Settled { .. }));
        assert_eq!(
            decode_frames(&first_transcript.lock().unwrap().written).len(),
            1
        );
        let frames = decode_frames(&second_transcript.lock().unwrap().written);
        assert_eq!(frames.len(), 2);
        let operation_key = frames[1]["operationKey"].as_str().unwrap();
        if old_declared {
            assert_eq!(frames[1]["params"], params);
        } else {
            assert_eq!(
                frames[1]["params"]["idempotencyKey"].as_str(),
                Some(operation_key)
            );
        }
    }
}

#[test]
fn negotiated_metadata_allows_business_identity_field_names() {
    let methods = vec![
        method("message.query", false),
        method("agent.secret.grant", true),
    ];
    let hello_methods = methods.clone();
    let transport = FakeTransport::new();
    let (stream, transcript) = FakeStream::from_responders(vec![
        Box::new(move |request| {
            let mut raw = hello_ok_json(
                request["requestId"].as_str().unwrap(),
                "u:owner-a",
                1,
                hello_methods.clone(),
            );
            raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
            json_frame(raw)
        }),
        on_ok("message.query", json!({"messages": []})),
        on_ok("agent.secret.grant", json!({"granted": true})),
    ]);
    transport.push(stream);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    let read_params = json!({"actor": "u:business", "sessionRef": "session-1"});
    assert_eq!(
        session
            .call_read("message.query", read_params.clone())
            .unwrap(),
        json!({"messages": []})
    );
    let write_params = json!({"from": "u:business", "owner": "u:owner-a"});
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    assert!(matches!(
        session.call_write_with_catalog_key(
            &mut ledger,
            "agent.secret.grant",
            "agent-1",
            write_params.clone(),
            100,
        ),
        Ok(WriteOutcome::Settled { .. })
    ));
    let frames = decode_frames(&transcript.lock().unwrap().written);
    assert_eq!(frames.len(), 3);
    assert_eq!(frames[1]["params"], read_params);
    assert_eq!(frames[2]["params"], write_params);
}

#[test]
fn legacy_session_keeps_rejecting_identity_field_names() {
    let methods = vec![
        method("message.query", false),
        method("agent.secret.grant", true),
    ];
    let hello_methods = methods.clone();
    let transport = FakeTransport::new();
    let (stream, transcript) = FakeStream::from_responders(vec![Box::new(move |request| {
        json_frame(hello_ok_json(
            request["requestId"].as_str().unwrap(),
            "u:owner-a",
            1,
            hello_methods.clone(),
        ))
    })]);
    transport.push(stream);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    assert!(matches!(
        session.call_read("message.query", json!({"actor": "u:business"})),
        Err(ClientError::ForbiddenIdentityField(_))
    ));
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    assert!(matches!(
        session.call_write_with_catalog_key(
            &mut ledger,
            "agent.secret.grant",
            "agent-1",
            json!({"from": "u:business"}),
            100,
        ),
        Err(ClientError::ForbiddenIdentityField(_))
    ));
    assert_eq!(decode_frames(&transcript.lock().unwrap().written).len(), 1);
}

#[test]
fn metadata_sent_without_negotiation_disables_that_method_only() {
    let mut timed = method("agent.rename", true);
    timed.timeout_ms = Some(20_000);
    let mut catalog = confirmation_group();
    catalog.push(timed);
    catalog.push(method("message.send", true));
    let (id, mut hello) = metadata_hello(catalog);
    hello.capabilities.clear();
    for declared in &mut hello.methods {
        let mut stripped = declared.clone();
        stripped.confirmation = None;
        stripped.preview = None;
        stripped.preview_of = None;
        declared.revision = compute_method_revision(&stripped).unwrap().0;
    }
    hello.catalog_digest = compute_catalog_digest(&hello.methods).unwrap();
    let descriptor = ValidatedDescriptor::validate(hello, &id).unwrap();
    assert!(descriptor.diagnostics().is_empty());
    assert_eq!(
        descriptor.incompatible_methods(),
        vec![
            "agent.cleanup",
            "agent.destroy",
            "agent.destroy.preview",
            "agent.rename"
        ]
    );
    assert!(!descriptor.is_writable("agent.destroy"));
    assert!(!descriptor.is_writable("agent.rename"));
    assert!(descriptor.is_writable("message.send"));
    assert!(descriptor.is_readable("daemon.status"));
}

/// Fails exactly one save, counted from the ledger's opening.
struct FailingSave {
    inner: InMemoryStore,
    saves: AtomicU64,
    failing: u64,
}

impl StoreBackend for FailingSave {
    fn load(&self) -> Result<Option<Value>, ClientError> {
        self.inner.load()
    }

    fn save(&self, value: &Value) -> Result<(), ClientError> {
        if self.saves.fetch_add(1, Ordering::SeqCst) + 1 == self.failing {
            return Err(ClientError::StoreIo("disk full".into()));
        }
        self.inner.save(value)
    }
}

#[test]
fn a_sent_write_is_unknown_when_its_outcome_cannot_be_saved() {
    let answers: [fn() -> support::Responder; 5] = [
        || on_ok("message.send", json!({"messageId": "m1"})),
        || {
            on_err(
                Some("message.send"),
                "dispatched",
                "CONVERSATION_NOT_FOUND",
                Value::Null,
            )
        },
        || on_err(Some("message.send"), "unknown", "IPC_TIMEOUT", Value::Null),
        || Box::new(|_| ReadAction::Error(TransportError::Timeout)),
        || Box::new(|_| json_frame(json!({"wire": "other"}))),
    ];
    for (case, answer) in answers.into_iter().enumerate() {
        let transport = FakeTransport::new();
        let (first, sent) = FakeStream::from_responders(vec![on_hello("u:owner-a", 1), answer()]);
        let (second, resent) = FakeStream::from_responders(vec![on_hello("u:owner-a", 1)]);
        transport.push(first);
        transport.push(second);
        let mut session = MobileSession::new(
            transport,
            intro_a(),
            [0x11; 32],
            bearer(),
            SessionTimeouts::default(),
        );
        let mut ledger = WriteLedger::open(FailingSave {
            inner: InMemoryStore::new(),
            saves: AtomicU64::new(0),
            failing: 2,
        })
        .unwrap();
        let operation = "opkey_unsaved_outcome_1234567890";
        let params = json!({"idempotencyKey": operation});
        let mut send = |now| {
            session.call_write(
                &mut ledger,
                "message.send",
                "c1",
                params.clone(),
                operation,
                now,
            )
        };
        let key = match send(100) {
            Ok(WriteOutcome::Unknown { key, .. }) => key,
            other => panic!("case {case}: a sent write was reported as {other:?}"),
        };
        assert!(
            matches!(send(200), Err(ClientError::CannotResendUnknown(_))),
            "case {case}: the same operation could be sent again"
        );
        assert_eq!(ledger.get(&key).unwrap().state, LedgerState::Unknown);
        let writes = [&sent, &resent]
            .into_iter()
            .flat_map(|transcript| decode_frames(&transcript.lock().unwrap().written))
            .filter(|frame| frame["type"] != "hello")
            .count();
        assert_eq!(writes, 1, "case {case}");
    }
}

#[test]
fn a_write_uses_its_negotiated_deadline() {
    let transport = FakeTransport::new();
    let mut methods = whitelist_methods();
    methods
        .iter_mut()
        .find(|method| method.name == "message.send")
        .unwrap()
        .timeout_ms = Some(60_000);
    let (stream, transcript) = FakeStream::from_responders(vec![
        Box::new(move |request| {
            let id = request["requestId"].as_str().unwrap();
            let mut raw = hello_ok_json(id, "u:owner-a", 1, methods.clone());
            raw["capabilities"] = json!([CAPABILITY_METHOD_METADATA]);
            json_frame(raw)
        }),
        on_ok("message.send", json!({"messageId": "m1"})),
    ]);
    transport.push(stream);
    let mut session = MobileSession::new(
        transport,
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    let mut ledger = WriteLedger::open(InMemoryStore::new()).unwrap();
    let operation = "opkey_write_deadline_1234567890";
    let params = json!({"idempotencyKey": operation});
    session
        .call_write(&mut ledger, "message.send", "c1", params, operation, 100)
        .unwrap();
    let transcript = transcript.lock().unwrap();
    for timeouts in [&transcript.write_timeouts, &transcript.read_timeouts] {
        let last = *timeouts.last().unwrap();
        assert!((69_000..=70_000).contains(&last), "{timeouts:?}");
    }
}
