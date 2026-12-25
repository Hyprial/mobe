//! TDD tests for mobile server-stream capability negotiation, legacy fallback, and SSE streams.

mod support;

use mobe_client_core::{
    build_stream_request, compute_catalog_digest, compute_method_revision, open_event_stream,
    ClientError, HelloOk, MethodDescriptor, MobileSession, SessionTimeouts, ValidatedDescriptor,
    CAPABILITY_METHOD_METADATA, CAPABILITY_OWNER_NAME, CAPABILITY_SERVER_STREAM, WIRE_VERSION,
};
use serde_json::{json, Value};
use support::{
    decode_frames, encode_frame, hello_ok_json, intro_a, json_frame, on_err, whitelist_methods,
    FakeStream, FakeTransport, ReadAction,
};

fn bearer() -> String {
    "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB".into()
}

fn subscribe_method(callable: bool) -> MethodDescriptor {
    let mut m = MethodDescriptor {
        name: "daemon.subscribe".into(),
        callable,
        state: if callable { "available" } else { "not-ready" }.into(),
        mutates: false,
        mode: Some("server-stream".into()),
        revision: String::new(),
        params_schema: json!({
            "additionalProperties": false,
            "properties": {
                "conversationId": {"pattern": "^[cg]\\.[a-z2-7]{26}$", "type": "string"}
            },
            "type": "object"
        }),
        result_schema: json!({"type": "object"}),
        confirmation: None,
        preview: None,
        preview_of: None,
        timeout_ms: None,
    };
    m.revision = compute_method_revision(&m).unwrap().0;
    m
}

fn stream_hello_ok_json(
    req_id: &str,
    owner: &str,
    generation: u64,
    callable: bool,
) -> Value {
    let mut methods = whitelist_methods();
    methods.push(subscribe_method(callable));
    methods.sort_by(|a, b| a.name.cmp(&b.name));
    let mut obj = hello_ok_json(req_id, owner, generation, methods);
    obj["capabilities"] = json!([CAPABILITY_SERVER_STREAM]);
    obj
}

#[test]
fn stream_descriptor_binds_mode_in_revision_and_rejects_unnegotiated_stream_methods() {
    let id = "h_1234567890123456789012";
    let sub = subscribe_method(true);
    let mut unary_copy = sub.clone();
    unary_copy.mode = None;
    assert_ne!(
        compute_method_revision(&sub).unwrap().0,
        compute_method_revision(&unary_copy).unwrap().0
    );

    let legacy_methods = whitelist_methods();
    let legacy_digest = compute_catalog_digest(&legacy_methods).unwrap();

    let hello_val = stream_hello_ok_json(id, "u:owner-1", 3, true);
    let hello: HelloOk = serde_json::from_value(hello_val).unwrap();
    let desc = ValidatedDescriptor::validate(hello.clone(), id).unwrap();
    assert!(desc.supports_server_stream());
    assert!(desc.is_streamable("daemon.subscribe"));
    assert!(!desc.is_readable("daemon.subscribe"));
    assert!(!desc.is_writable("daemon.subscribe"));
    assert_ne!(desc.catalog_digest(), legacy_digest);

    let mut unnegotiated = hello.clone();
    unnegotiated.capabilities.clear();
    assert!(matches!(
        ValidatedDescriptor::validate(unnegotiated, id),
        Err(ClientError::InvalidResponse(_))
    ));

    let mut mutating_stream = hello.clone();
    let sub_mut = mutating_stream
        .methods
        .iter_mut()
        .find(|m| m.name == "daemon.subscribe")
        .unwrap();
    sub_mut.mutates = true;
    sub_mut.revision = compute_method_revision(sub_mut).unwrap().0;
    mutating_stream.catalog_digest = compute_catalog_digest(&mutating_stream.methods).unwrap();
    assert!(matches!(
        ValidatedDescriptor::validate(mutating_stream, id),
        Err(ClientError::InvalidResponse(_))
    ));

    let mut bad_mode = hello;
    let sub_bad = bad_mode
        .methods
        .iter_mut()
        .find(|m| m.name == "daemon.subscribe")
        .unwrap();
    sub_bad.mode = Some("bidi".into());
    sub_bad.revision = compute_method_revision(sub_bad).unwrap().0;
    bad_mode.catalog_digest = compute_catalog_digest(&bad_mode.methods).unwrap();
    assert!(matches!(
        ValidatedDescriptor::validate(bad_mode, id),
        Err(ClientError::InvalidResponse(_))
    ));
}

#[test]
fn connect_falls_back_to_legacy_hello_and_forbids_unary_stream_calls() {
    let t = FakeTransport::new();
    let (s_reject_caps, tx_reject) = FakeStream::from_responders(vec![Box::new(|req| {
        assert_eq!(req["type"], "hello");
        assert_eq!(
            req["capabilities"],
            json!([
                CAPABILITY_SERVER_STREAM,
                CAPABILITY_METHOD_METADATA,
                CAPABILITY_OWNER_NAME
            ])
        );
        json_frame(json!({
            "wire": WIRE_VERSION,
            "type": "response",
            "requestId": req["requestId"],
            "ok": false,
            "dispatch": "not-dispatched",
            "code": "INVALID_ARGUMENT",
            "message": "invalid hello schema",
            "data": null
        }))
    })]);
    let (s_legacy, tx_legacy) = FakeStream::from_responders(vec![Box::new(|req| {
        assert_eq!(req["type"], "hello");
        assert!(req.get("capabilities").is_none());
        json_frame(hello_ok_json(
            req["requestId"].as_str().unwrap(),
            "u:owner-legacy",
            2,
            whitelist_methods(),
        ))
    })]);
    t.push(s_reject_caps);
    t.push(s_legacy);

    let mut session = MobileSession::new(
        t.clone(),
        intro_a(),
        [0x11; 32],
        bearer(),
        SessionTimeouts::default(),
    );
    let desc = session.connect().unwrap();
    assert!(!desc.supports_server_stream());
    assert!(!desc.is_streamable("daemon.subscribe"));
    assert_eq!(decode_frames(&tx_reject.lock().unwrap().written).len(), 1);
    assert_eq!(decode_frames(&tx_legacy.lock().unwrap().written).len(), 1);

    let (s_stream, tx_stream) = FakeStream::from_responders(vec![Box::new(|req| {
        assert_eq!(
            req["capabilities"],
            json!([
                CAPABILITY_SERVER_STREAM,
                CAPABILITY_METHOD_METADATA,
                CAPABILITY_OWNER_NAME
            ])
        );
        json_frame(stream_hello_ok_json(
            req["requestId"].as_str().unwrap(),
            "u:owner-new",
            4,
            true,
        ))
    })]);
    t.push(s_stream);
    let desc_new = session.connect().unwrap();
    assert!(desc_new.supports_server_stream());
    assert!(desc_new.is_streamable("daemon.subscribe"));
    assert!(matches!(
        session.call_read("daemon.subscribe", json!({})),
        Err(ClientError::MethodNotFound(_))
    ));
    assert_eq!(decode_frames(&tx_stream.lock().unwrap().written).len(), 1);

    let (s_auth_fail, tx_auth_fail) = FakeStream::from_responders(vec![on_err(
        None,
        "not-dispatched",
        "CALLER_NOT_AUTHORIZED",
        json!({"reason": "binding-revoked"}),
    )]);
    let (s_unused, tx_unused) = FakeStream::from_responders(vec![Box::new(|req| {
        json_frame(hello_ok_json(
            req["requestId"].as_str().unwrap(),
            "u:should-never-connect",
            9,
            whitelist_methods(),
        ))
    })]);
    t.push(s_auth_fail);
    t.push(s_unused);
    let auth_err = session.connect().unwrap_err();
    assert!(matches!(auth_err, ClientError::Wire(ref w) if w.code == "CALLER_NOT_AUTHORIZED"));
    assert_eq!(decode_frames(&tx_auth_fail.lock().unwrap().written).len(), 1);
    assert!(tx_unused.lock().unwrap().written.is_empty());
}

#[test]
fn connect_reads_the_owner_name_and_accepts_a_daemon_that_does_not_send_it() {
    for (sent, read) in [
        (Some("alice"), Some("alice")),
        (Some("  "), None),
        (None, None),
    ] {
        let t = FakeTransport::new();
        let (stream, _tx) = FakeStream::from_responders(vec![Box::new(move |req| {
            let mut reply =
                stream_hello_ok_json(req["requestId"].as_str().unwrap(), "u:owner", 3, true);
            if let Some(name) = sent {
                reply["ownerName"] = json!(name);
            }
            json_frame(reply)
        })]);
        t.push(stream);
        let mut session = MobileSession::new(
            t.clone(),
            intro_a(),
            [0x11; 32],
            bearer(),
            SessionTimeouts::default(),
        );
        let descriptor = session.connect().unwrap();
        assert_eq!(descriptor.owner_name(), read);
        assert_eq!(descriptor.owner_scope(), "u:owner");
    }
}

#[test]
fn open_event_stream_handles_sticky_sse_bytes_errors_and_binding_checks() {
    let sub = subscribe_method(true);
    assert!(matches!(
        build_stream_request("r_1234567890123456789012".into(), &sub, json!({"from": "user:spoof"})),
        Err(ClientError::ForbiddenIdentityField(_))
    ));
    assert!(matches!(
        build_stream_request("r_1234567890123456789012".into(), &sub, json!({"sessionRef": "s1"})),
        Err(ClientError::ForbiddenIdentityField(_))
    ));

    let t = FakeTransport::new();
    let expected_digest = {
        let mut methods = whitelist_methods();
        methods.push(subscribe_method(true));
        compute_catalog_digest(&methods).unwrap()
    };

    let first_sse = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";
    let second_sse = b": ping\n\nevent: history\ndata: {\"type\":\"history\",\"seq\":2,\"epoch\":\"e1\",\"phase\":\"serving\",\"conversationId\":\"c.aaaaaaaaaaaaaaaaaaaaaaaaaa\",\"version\":\"v2\"}\n\n";

    let (stream_ok, tx_ok) = FakeStream::from_responders(vec![
        Box::new(|req| {
            assert_eq!(req["type"], "hello");
            assert_eq!(
                req["capabilities"],
                json!([CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA])
            );
            json_frame(stream_hello_ok_json(
                req["requestId"].as_str().unwrap(),
                "u:owner-1",
                7,
                true,
            ))
        }),
        Box::new(move |req| {
            assert_eq!(req["type"], "stream-request");
            assert_eq!(req["method"], "daemon.subscribe");
            assert_eq!(req["params"], json!({"conversationId": "c.aaaaaaaaaaaaaaaaaaaaaaaaaa"}));
            let open_json = json!({
                "wire": WIRE_VERSION,
                "type": "stream-open",
                "requestId": req["requestId"],
                "ok": true,
                "method": "daemon.subscribe",
                "dispatch": "dispatched",
                "mediaType": "text/event-stream"
            });
            let mut combined = encode_frame(open_json.to_string().as_bytes());
            combined.extend_from_slice(first_sse);
            ReadAction::Bytes(combined)
        }),
    ]);
    let stream_feeder = stream_ok.clone();
    t.push(stream_ok);

    let mut event_stream = open_event_stream(
        &t,
        &intro_a(),
        &[0x22; 32],
        &bearer(),
        SessionTimeouts::default(),
        "daemon.subscribe",
        json!({"conversationId": "c.aaaaaaaaaaaaaaaaaaaaaaaaaa"}),
        Some("u:owner-1"),
        Some(&expected_digest),
        Some(7),
    )
    .unwrap();
    stream_feeder.push_read_action(ReadAction::Bytes(second_sse.to_vec()));
    stream_feeder.push_read_action(ReadAction::Bytes(Vec::new()));

    let mut received = Vec::new();
    let mut buf = [0u8; 512];
    loop {
        let n = event_stream.read_chunk(&mut buf, 5_000).unwrap();
        if n == 0 {
            break;
        }
        received.extend_from_slice(&buf[..n]);
    }
    let mut expected_bytes = first_sse.to_vec();
    expected_bytes.extend_from_slice(second_sse);
    assert_eq!(received, expected_bytes);
    event_stream.close();
    assert!(tx_ok.lock().unwrap().closed);

    let (stream_err, tx_err) = FakeStream::from_responders(vec![
        Box::new(|req| {
            json_frame(stream_hello_ok_json(
                req["requestId"].as_str().unwrap(),
                "u:owner-1",
                7,
                true,
            ))
        }),
        on_err(Some("daemon.subscribe"), "dispatched", "CONVERSATION_NOT_FOUND", Value::Null),
    ]);
    t.push(stream_err);
    let err = open_event_stream(
        &t,
        &intro_a(),
        &[0x22; 32],
        &bearer(),
        SessionTimeouts::default(),
        "daemon.subscribe",
        json!({"conversationId": "c.aaaaaaaaaaaaaaaaaaaaaaaaaa"}),
        Some("u:owner-1"),
        Some(&expected_digest),
        Some(7),
    )
    .unwrap_err();
    assert!(matches!(err, ClientError::Wire(ref w) if w.code == "CONVERSATION_NOT_FOUND"));
    assert!(tx_err.lock().unwrap().closed);

    let (stream_gen_mismatch, tx_gen) = FakeStream::from_responders(vec![Box::new(|req| {
        json_frame(stream_hello_ok_json(
            req["requestId"].as_str().unwrap(),
            "u:owner-1",
            8,
            true,
        ))
    })]);
    t.push(stream_gen_mismatch);
    let gen_err = open_event_stream(
        &t,
        &intro_a(),
        &[0x22; 32],
        &bearer(),
        SessionTimeouts::default(),
        "daemon.subscribe",
        json!({}),
        Some("u:owner-1"),
        Some(&expected_digest),
        Some(7),
    )
    .unwrap_err();
    assert!(matches!(gen_err, ClientError::InvalidResponse(_)));
    assert!(tx_gen.lock().unwrap().closed);
}

/// Answers a hello the way a daemon does: the catalog follows the requested capabilities.
fn hello_by_capabilities(knows_metadata: bool) -> support::Responder {
    Box::new(move |req| {
        let requested = req["capabilities"].as_array().unwrap();
        let metadata = knows_metadata && requested.contains(&json!(CAPABILITY_METHOD_METADATA));
        let mut methods = whitelist_methods();
        methods.push(subscribe_method(true));
        if metadata {
            let mut extra = methods[1].clone();
            extra.name = "agents.list".into();
            extra.revision = compute_method_revision(&extra).unwrap().0;
            methods.push(extra);
        }
        methods.sort_by(|a, b| a.name.cmp(&b.name));
        let id = req["requestId"].as_str().unwrap();
        let mut reply = hello_ok_json(id, "u:owner-1", 7, methods);
        reply["capabilities"] = if metadata {
            json!([CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA])
        } else {
            json!([CAPABILITY_SERVER_STREAM])
        };
        json_frame(reply)
    })
}

#[test]
fn a_subscription_sees_the_same_catalog_as_the_session_on_new_and_old_daemons() {
    for knows_metadata in [true, false] {
        let t = FakeTransport::new();
        let (unary, _) = FakeStream::from_responders(vec![hello_by_capabilities(knows_metadata)]);
        let (events, _) = FakeStream::from_responders(vec![
            hello_by_capabilities(knows_metadata),
            Box::new(|req| {
                json_frame(json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }))
            }),
        ]);
        t.push(unary);
        t.push(events);
        let mut session = MobileSession::new(
            t.clone(),
            intro_a(),
            [0x11; 32],
            bearer(),
            SessionTimeouts::default(),
        );
        let descriptor = session.connect().unwrap();
        assert_eq!(descriptor.method("agents.list").is_some(), knows_metadata);
        let digest = descriptor.catalog_digest().to_string();
        let opened = open_event_stream(
            &t,
            &intro_a(),
            &[0x11; 32],
            &bearer(),
            SessionTimeouts::default(),
            "daemon.subscribe",
            json!({}),
            Some("u:owner-1"),
            Some(&digest),
            Some(7),
        );
        assert!(opened.is_ok(), "knows_metadata={knows_metadata}: {:?}", opened.err());
    }
}
