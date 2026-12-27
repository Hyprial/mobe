use super::{MAX_BYTES, parse, read};
use crate::Error;
use serde_json::Value;
use std::io::ErrorKind;

#[test]
fn every_shared_endpoint_sample_matches() {
    let samples: Value = serde_json::from_str(include_str!(
        "../../../../../../../../contract/wire/local-ipc-endpoint-samples.json"
    ))
    .unwrap();
    assert_eq!(samples["endpointMaxBytes"].as_u64(), Some(MAX_BYTES as u64));
    let cases = samples["cases"].as_array().unwrap();
    assert!(!cases.is_empty());
    for sample in cases {
        let id = sample["id"].as_str().unwrap();
        let contents = sample["file"].as_str().unwrap();
        match sample["expect"].as_str().unwrap() {
            "resolve" => assert_eq!(
                parse(contents.as_bytes()).unwrap(),
                sample["endpoint"].as_str().unwrap(),
                "{id}"
            ),
            "reject" => assert!(
                matches!(parse(contents.as_bytes()), Err(Error::InvalidEndpoint)),
                "{id}"
            ),
            other => panic!("{id}: unexpected verdict {other}"),
        }
    }
}

#[test]
fn limit_counts_utf8_bytes_and_is_inclusive() {
    let mut data = serde_json::json!({
        "transport": "windows-pipe-v1",
        "pipe": r"\\.\pipe\mobe-0123456789abcdef0123456789abcdef",
        "unknown": "é"
    })
    .to_string()
    .into_bytes();
    data.resize(MAX_BYTES, b' ');
    assert!(parse(&data).is_ok());
    data.push(b' ');
    assert!(matches!(parse(&data), Err(Error::InvalidEndpoint)));
    assert!(matches!(parse(b"\xff"), Err(Error::InvalidEndpoint)));
}

#[test]
fn missing_file_is_an_io_error() {
    let directory = crate::connection_tests::TestDir::new();
    let missing = directory.path().join("daemon.sock");
    assert!(matches!(read(&missing), Err(Error::Io(error)) if error.kind() == ErrorKind::NotFound));
}
