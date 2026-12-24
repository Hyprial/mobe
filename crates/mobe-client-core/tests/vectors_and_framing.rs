//! Frozen WP3 <-> WP4 spec section 7 test vectors and section 2 framing tests.

mod support;

use mobe_client_core::keys::{decode_hex_lower, encode_hex_lower, sha256_hex};
use mobe_client_core::{
    canonical_json, compute_method_revision, derive_client_keypair, derive_target_host,
    generate_master_private, normalize_short_code, parse_intro_carrier, parse_pairing_carrier,
    secret_hash_hex, ClientError, FramedStream, MethodDescriptor, TransportError, MAX_FRAME_BYTES,
};
use serde_json::json;
use support::{encode_frame, FakeStream, ReadAction};

#[test]
fn section_7_1_canonical_json_vectors_and_utf8_sorting() {
    let intro = parse_intro_carrier(
        r#"{"v":1,"targetHost":"h.g6emb5da7ocvmy7ms74nhhexwz","port":7448,"serverPublic":"nodekey:0000000000000000000000000000000000000000000000000000000000000001","kind":"mobe-mobile-intro","address":"tcINTROPLACEHOLDER"}"#,
    )
    .unwrap()
    .to_canonical_json()
    .unwrap();
    assert_eq!(intro.len(), 211);
    assert_eq!(
        sha256_hex(intro.as_bytes()),
        "a34f56daf35b18b5fe99d0599f08b7242bd6587e3f8fb2a96bb0665c8385f149"
    );

    let qr = parse_pairing_carrier(
        r#"{"v":1,"secret":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA","targetHost":"h.g6emb5da7ocvmy7ms74nhhexwz","expiresAtMs":1794412800000,"kind":"mobe-mobile-pairing"}"#,
    )
    .unwrap();
    let qr_c = qr.to_canonical_json().unwrap();
    assert_eq!(qr_c.len(), 163);
    assert_eq!(
        sha256_hex(qr_c.as_bytes()),
        "6e622b471b6042743b395d1c156935828a7e8acdb7149147faca39a977ae7a25"
    );
    assert_eq!(
        secret_hash_hex(&qr.secret),
        "0f007385b6f9d4b7eeb2748605afe1a984a0a3bfa3f014d09e2a784ce9e5cd1a"
    );

    let short = parse_pairing_carrier(
        r#"{"expiresAtMs":1794412800000,"kind":"mobe-mobile-pairing","secret":"code:48213057","targetHost":"h.g6emb5da7ocvmy7ms74nhhexwz","v":1}"#,
    )
    .unwrap();
    let short_c = short.to_canonical_json().unwrap();
    assert_eq!(short_c.len(), 133);
    assert_eq!(
        sha256_hex(short_c.as_bytes()),
        "3b6cc5203a05018e6accce3c6ee9f53c573c2ce0723775f8e04e61b9fdaaddee"
    );
    assert_eq!(
        secret_hash_hex(&short.secret),
        "0575d902b26b88a6074b0575666ef222e36245ebc20072b98de3f80ea01217cd"
    );

    let nested =
        canonical_json(&json!({"中文": 1, "b": {"z": true, "a": [1, 2]}, "a": "café"})).unwrap();
    assert_eq!(nested, r#"{"a":"café","b":{"a":[1,2],"z":true},"中文":1}"#);
    let safe_max = (1i64 << 53) - 1;
    assert_eq!(
        canonical_json(&json!({"max": safe_max, "min": -safe_max})).unwrap(),
        r#"{"max":9007199254740991,"min":-9007199254740991}"#
    );
    for bad in [
        json!({"x": 1e-7}),
        json!({"x": 2.5e-5}),
        json!({"x": 1.0}),
        json!({"x": 1i64 << 53}),
        json!({"x": -(1i64 << 53)}),
        json!({"x": u64::MAX}),
    ] {
        assert!(matches!(
            canonical_json(&bad),
            Err(ClientError::InvalidRequest(_))
        ));
    }
}

#[test]
fn section_7_2_target_host_and_7_3_short_code_positive_and_negative() {
    let sp = "nodekey:0000000000000000000000000000000000000000000000000000000000000001";
    let th = derive_target_host("u:test", sp).unwrap();
    assert_eq!(th, "h.g6emb5da7ocvmy7ms74nhhexwz");
    assert_ne!(derive_target_host("u:other", sp).unwrap(), th);
    assert!(matches!(
        derive_target_host("", sp),
        Err(ClientError::InvalidKey(_))
    ));
    assert!(matches!(
        derive_target_host("u:test", "nodekey:bad"),
        Err(ClientError::InvalidKey(_))
    ));

    let code = normalize_short_code(" 4821-3057 ").unwrap();
    assert_eq!(code, "code:48213057");
    assert_eq!(
        secret_hash_hex(&code),
        "0575d902b26b88a6074b0575666ef222e36245ebc20072b98de3f80ea01217cd"
    );
    for bad in ["08213057", "4821305", "4821305a"] {
        assert_eq!(
            normalize_short_code(bad),
            Err(ClientError::InvalidShortCode)
        );
    }
}

#[test]
fn section_7_4_method_revision_and_7_5_key_derivation_vectors() {
    let mut m = MethodDescriptor {
        name: "daemon.status".into(),
        callable: true,
        state: "available".into(),
        mutates: false,
        mode: None,
        revision: String::new(),
        params_schema: json!({"additionalProperties": false, "properties": {}, "type": "object"}),
        result_schema: json!({"additionalProperties": false, "properties": {"phase": {"type": "string"}, "running": {"const": true}, "version": {"minLength": 1, "type": "string"}}, "required": ["running", "version", "phase"], "type": "object"}),
        confirmation: None,
        preview: None,
        preview_of: None,
        timeout_ms: None,
    };
    let (rev, len) = compute_method_revision(&m).unwrap();
    assert_eq!(len, 329);
    assert_eq!(
        rev,
        "sha256:0999d0a0c15673eafd360ffb0ce9395d1a34b019ba6acbe7766a9c309e8a0f6f"
    );
    m.mutates = true;
    assert_ne!(compute_method_revision(&m).unwrap().0, rev);

    let master: [u8; 32] =
        decode_hex_lower("1111111111111111111111111111111111111111111111111111111111111111")
            .unwrap()
            .try_into()
            .unwrap();
    let derived = derive_client_keypair(
        &master,
        "nodekey:9f72ea0cf49536e3c66c787f705186df9a4378083753ae9536d65b3ad7fcddc4",
    )
    .unwrap();
    assert_eq!(
        encode_hex_lower(derived.private_raw()),
        "c8d28306d017992178f077f2de02d88658164f18c94174eb7ef09a232e275c4b"
    );
    assert_eq!(
        encode_hex_lower(derived.public_raw()),
        "859deeb7c6fc6f89f5500544bdc3c9a99a2bc9a7ef650f4ade1d5abe66cae479"
    );
    assert!(matches!(
        derive_client_keypair(&master, "nodekey:UPPER"),
        Err(ClientError::InvalidKey(_))
    ));
    let fresh = generate_master_private().unwrap();
    assert_eq!((fresh[0] & 7, fresh[31] & 192), (0, 64));
}

#[test]
fn framing_partial_sticky_zero_over_limit_truncated_and_timeout() {
    let mut glued = encode_frame(br#"{"seq":1}"#);
    glued.extend_from_slice(&encode_frame(br#"{"seq":2}"#));
    let (stream, tx) = FakeStream::from_actions(vec![
        ReadAction::Bytes(glued[..2].to_vec()),
        ReadAction::Bytes(glued[2..7].to_vec()),
        ReadAction::Bytes(glued[7..].to_vec()),
    ]);
    let mut framed = FramedStream::new(stream);
    assert_eq!(framed.read_frame(5_000).unwrap(), r#"{"seq":1}"#);
    assert_eq!(framed.read_frame(5_000).unwrap(), r#"{"seq":2}"#);
    framed.write_frame(br#"{"ok":true}"#, 5_000).unwrap();
    assert_eq!(tx.lock().unwrap().written, encode_frame(br#"{"ok":true}"#));

    for bad_len in [0usize, MAX_FRAME_BYTES + 1] {
        let mut combined = (bad_len as u32).to_be_bytes().to_vec();
        combined.extend_from_slice(b"unconsumed-body");
        let (s, s_tx) = FakeStream::from_actions(vec![ReadAction::Bytes(combined)]);
        assert_eq!(
            FramedStream::new(s).read_frame(5_000),
            Err(ClientError::FrameInvalidLength(bad_len))
        );
        let guard = s_tx.lock().unwrap();
        assert!(guard.closed && guard.unread_actions == 1 && guard.unread_bytes == 15);
    }

    let mut partial = encode_frame(br#"{"truncated":true}"#);
    partial.truncate(partial.len() - 3);
    let (ts, t_tx) = FakeStream::from_actions(vec![ReadAction::Bytes(partial)]);
    assert_eq!(
        FramedStream::new(ts).read_frame(5_000),
        Err(ClientError::FrameTruncated)
    );
    assert!(t_tx.lock().unwrap().closed);

    let (to_s, _) = FakeStream::from_actions(vec![ReadAction::Error(TransportError::Timeout)]);
    assert_eq!(
        FramedStream::new(to_s).read_frame(5_000),
        Err(ClientError::Transport(TransportError::Timeout))
    );
    let (ws, _) = FakeStream::from_actions(vec![]);
    assert_eq!(
        FramedStream::new(ws).write_frame(&[], 5_000),
        Err(ClientError::FrameInvalidLength(0))
    );
}
