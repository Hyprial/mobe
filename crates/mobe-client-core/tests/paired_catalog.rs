//! The catalog a daemon publishes to a paired phone, checked with this crate's own rules.
//! The sample is read when the test runs, not compiled in: the native build digest covers `crates/` only.

use mobe_client_core::{
    HelloOk, ValidatedDescriptor, CAPABILITY_METHOD_METADATA, CAPABILITY_SERVER_STREAM,
    WIRE_VERSION,
};
use serde_json::{json, Value};

const SAMPLE: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../contract/fixtures/mobile-catalog/paired"
);

/// The digest and the methods, put together from the files of the sample.
fn sample() -> (Value, Vec<Value>) {
    let mut digest = Value::Null;
    let mut methods = Vec::new();
    for file in std::fs::read_dir(SAMPLE).unwrap() {
        let raw = std::fs::read_to_string(file.unwrap().path()).unwrap();
        let mut part: Value = serde_json::from_str(&raw).unwrap();
        if let Some(rows) = part["methods"].as_array_mut() {
            methods.append(rows);
        } else {
            digest = part["catalogDigest"].take();
        }
    }
    methods.sort_by_key(|method| method["name"].as_str().unwrap().to_owned());
    (digest, methods)
}

#[test]
fn every_published_method_is_usable_on_the_phone() {
    let (digest, methods) = sample();
    let writes: Vec<&Value> = methods
        .iter()
        .filter(|method| method["mutates"] == json!(true))
        .map(|method| &method["name"])
        .collect();
    let id = "h_1234567890123456789012";
    let hello: HelloOk = serde_json::from_value(json!({
        "wire": WIRE_VERSION, "type": "hello-ok", "requestId": id, "ok": true,
        "interfaceVersion": 1, "generation": 1, "ownerScope": "u:owner",
        "daemonVersion": "0.5.8", "catalogDigest": digest,
        "methods": methods, "verifiedWrites": writes,
        "capabilities": [CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA]
    }))
    .unwrap();
    let descriptor = ValidatedDescriptor::validate(hello, id).unwrap();
    assert!(
        descriptor.diagnostics().is_empty(),
        "{:?}",
        descriptor.diagnostics()
    );
    assert!(descriptor.incompatible_methods().is_empty());
    for method in &methods {
        let name = method["name"].as_str().unwrap();
        if method["mutates"] == json!(true) {
            assert!(descriptor.is_writable(name), "{name}");
        } else if method.get("mode").is_none() {
            assert!(descriptor.is_readable(name), "{name}");
        }
    }
}
