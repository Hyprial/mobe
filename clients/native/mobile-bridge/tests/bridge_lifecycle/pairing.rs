use super::{intro_json, push_hello, ScriptedTransport, StreamReply};
use mobe_client_core::{secret_hash_hex, AtomicJsonStore, TransportError, WIRE_VERSION};
use mobe_mobile_bridge::{InMemoryVault, MobileController, MobileControllerConfig, SecretVault};
use serde_json::{json, Value};
use tempfile::TempDir;

type Controller = MobileController<ScriptedTransport, InMemoryVault, AtomicJsonStore>;
const OWNER: &str = "u:paired-phone";

fn open(dir: &TempDir, transport: &ScriptedTransport, vault: &InMemoryVault) -> Controller {
    MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        dir.path(),
        MobileControllerConfig::default(),
    )
    .unwrap()
}

fn pending(transport: &ScriptedTransport, server: &str) {
    transport.push_host(
        server,
        Box::new(|req| {
            assert_eq!(req["type"], "pair");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION, "type": "pair-response", "requestId": req["requestId"],
                "ok": true, "status": "pending", "generation": 1,
                "expiresAtMs": 2_000_000_000_000i64, "daemonVersion": "0.5.7"
            }))
        }),
    );
}

fn scope(state: &Value) -> &str {
    assert_eq!(state["status"], "connected");
    state["bindingScope"]
        .as_str()
        .filter(|value| !value.is_empty())
        .expect("connected snapshot needs a nonempty pairing scope")
}

#[test]
fn default_phone_switches_owners_on_one_server_without_mixing_scopes() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = open(&dir, &transport, &vault);
    let other_owner = "u:second-owner";
    let (first, server, intro) = intro_json(OWNER, 2, "tcShared");
    let (second, _, other_intro) = intro_json(other_owner, 2, "tcShared");
    for (host, data) in [(&first, &intro), (&second, &other_intro)] {
        controller.import_intro(data, None).unwrap();
        vault.store_bearer(host, &"A".repeat(43)).unwrap();
    }

    let switch = |host: &str, owner: &'static str| {
        push_hello(&transport, &server, owner, 1, false);
        let connected = json!(controller.switch_host(host).unwrap());
        assert_eq!(connected["targetHost"], host);
        assert_eq!(connected["descriptor"]["ownerScope"], owner);
        scope(&connected).to_owned()
    };
    let first_scope = switch(&first, OWNER);
    let second_scope = switch(&second, other_owner);
    assert_ne!(first_scope, second_scope);
    assert_eq!(switch(&first, OWNER), first_scope);
    assert_eq!(switch(&second, other_owner), second_scope);
}

#[test]
fn reconnect_keeps_only_the_same_pairing_scope_in_memory() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = open(&dir, &transport, &vault);
    let (host, server, intro) = intro_json(OWNER, 2, "tcPairScope");
    controller.import_intro(&intro, None).unwrap();
    let bearer = "A".repeat(43);
    vault.store_bearer(&host, &bearer).unwrap();
    push_hello(&transport, &server, OWNER, 3, false);
    let first = serde_json::to_value(controller.connect_host(&host).unwrap()).unwrap();
    let first_scope = scope(&first);
    assert!(!first.to_string().contains(&bearer));
    assert!(!first.to_string().contains(&secret_hash_hex(&bearer)));
    assert_ne!(first_scope, first["descriptor"]["generation"]);
    assert_eq!(scope(&json!(controller.shell_state())), first_scope);

    transport.push_host(
        &server,
        Box::new(|_| StreamReply::ReadError(TransportError::Timeout)),
    );
    let generation = first["descriptor"]["generation"].as_str().unwrap();
    assert!(controller
        .invoke(&host, generation, "daemon.status", json!({}))
        .is_err());
    let lost = json!(controller.shell_state());
    assert_eq!(lost["status"], "disconnected");
    assert!(lost.get("bindingScope").is_none());
    push_hello(&transport, &server, OWNER, 11, false);
    let again = json!(controller.connect_host(&host).unwrap());
    assert_ne!(generation, again["descriptor"]["generation"]);
    assert_eq!(scope(&again), first_scope);

    let (other, other_server, other_intro) = intro_json(OWNER, 3, "tcOther");
    controller.import_intro(&other_intro, None).unwrap();
    vault.store_bearer(&other, &bearer).unwrap();
    push_hello(&transport, &other_server, OWNER, 11, false);
    assert_ne!(
        scope(&json!(controller.switch_host(&other).unwrap())),
        first_scope
    );
    push_hello(&transport, &server, OWNER, 11, false);
    assert_eq!(
        scope(&json!(controller.switch_host(&host).unwrap())),
        first_scope
    );

    let disk = std::fs::read_to_string(dir.path().join("known-hosts.json")).unwrap();
    assert!(!disk.contains(first_scope));
    assert!(!disk.contains(&secret_hash_hex(&bearer)));
    drop(controller);
    let reopened = open(&dir, &transport, &vault);
    push_hello(&transport, &server, OWNER, 11, false);
    let fresh = json!(reopened.connect_host(&host).unwrap());
    assert_ne!(scope(&fresh), first_scope);
    vault.store_bearer(&host, &"B".repeat(43)).unwrap();
    push_hello(&transport, &server, OWNER, 11, false);
    assert_ne!(
        scope(&json!(reopened.connect_host(&host).unwrap())),
        scope(&fresh)
    );
}

#[test]
fn revoked_scope_disappears_even_if_host_metadata_cannot_be_saved() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = open(&dir, &transport, &vault);
    let (host, server, intro) = intro_json(OWNER, 2, "tcPairScope");
    controller.import_intro(&intro, None).unwrap();
    vault.store_bearer(&host, &"A".repeat(43)).unwrap();
    push_hello(&transport, &server, OWNER, 1, false);
    let first = json!(controller.connect_host(&host).unwrap());
    let generation = first["descriptor"]["generation"].as_str().unwrap();
    let path = dir.path().join("known-hosts.json");
    std::fs::rename(&path, dir.path().join("original.json")).unwrap();
    std::fs::create_dir(path).unwrap();
    transport.push_host(
        &server,
        Box::new(|req| {
            StreamReply::Json(json!({
                "wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"],
                "method": "daemon.status", "ok": false, "dispatch": "not-dispatched",
                "code": "CALLER_NOT_AUTHORIZED", "message": "revoked",
                "data": {"reason": "binding-revoked"}
            }))
        }),
    );
    assert!(controller
        .invoke(&host, generation, "daemon.status", json!({}))
        .is_err());
    let state = json!(controller.shell_state());
    assert_eq!(state["status"], "unpaired");
    assert_eq!(state["lastError"]["data"]["reason"], "binding-revoked");
    assert!(state.get("bindingScope").is_none());
}

#[test]
fn revocation_and_confirmed_repair_retire_the_previous_scope() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = open(&dir, &transport, &vault);
    let (host, server, intro) = intro_json(OWNER, 2, "tcPairScope");
    controller.import_intro(&intro, None).unwrap();
    let bearer = "A".repeat(43);
    vault.store_bearer(&host, &bearer).unwrap();
    push_hello(&transport, &server, OWNER, 1, false);
    let first = json!(controller.connect_host(&host).unwrap());
    transport.push_host(
        &server,
        Box::new(|req| {
            StreamReply::Json(json!({
                "wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"],
                "ok": false, "dispatch": "not-dispatched", "code": "CALLER_NOT_AUTHORIZED",
                "message": "revoked", "data": {"reason": "binding-revoked"}
            }))
        }),
    );
    assert!(controller.connect_host(&host).unwrap_err().revoked);
    let revoked = json!(controller.shell_state());
    assert_eq!(revoked["status"], "unpaired");
    assert!(revoked.get("bindingScope").is_none());
    assert!(vault.load_bearer(&host).unwrap().is_none());
    vault.store_bearer(&host, &bearer).unwrap();
    push_hello(&transport, &server, OWNER, 1, false);
    let restored = json!(controller.connect_host(&host).unwrap());
    assert_ne!(scope(&first), scope(&restored));

    pending(&transport, &server);
    controller
        .start_pairing(Some(&host), "48213057", "Phone")
        .unwrap();
    transport.push_host(
        &server,
        Box::new(move |req| {
            assert_eq!(req["type"], "pair-status");
            StreamReply::Json(json!({
                "wire": WIRE_VERSION, "type": "pair-status-response", "requestId": req["requestId"],
                "ok": true, "status": "confirmed", "generation": 2, "bearer": bearer,
                "expiresAtMs": 2_000_000_000_000i64, "daemonVersion": "0.5.7"
            }))
        }),
    );
    push_hello(&transport, &server, OWNER, 2, false);
    assert_ne!(
        scope(&json!(controller.poll_pairing().unwrap())),
        scope(&restored)
    );
}

#[test]
fn explicit_rejection_survives_the_wire_and_leaves_waiting_without_granting_access() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let controller = open(&dir, &transport, &vault);
    let (host, server, intro) = intro_json(OWNER, 2, "tcPairScope");
    controller.import_intro(&intro, None).unwrap();
    for reason in ["pairing-rejected", "pairing-expired"] {
        pending(&transport, &server);
        controller
            .start_pairing(Some(&host), "48213057", "Phone")
            .unwrap();
        transport.push_host(
            &server,
            Box::new(move |req| {
                assert_eq!(req["type"], "pair-status");
                StreamReply::Json(json!({
                    "wire": WIRE_VERSION, "type": "pair-status-response", "requestId": req["requestId"],
                    "ok": false, "dispatch": "not-dispatched", "code": "PREVIEW_EXPIRED",
                    "message": "inactive", "data": {"reason": reason}
                }))
            }),
        );
        let err = controller.poll_pairing().unwrap_err();
        assert_eq!(err.code, "PREVIEW_EXPIRED");
        let state = json!(controller.shell_state());
        assert_eq!(state["status"], "unpaired");
        assert_eq!(state["lastError"], json!(err));
        assert_eq!(state["lastError"]["data"]["reason"], reason);
        assert!(!state.to_string().contains("48213057"));
        assert!(vault.load_bearer(&host).unwrap().is_none());
    }
    pending(&transport, &server);
    controller
        .start_pairing(Some(&host), "12345678", "Phone")
        .unwrap();
    transport.push_host(
        &server,
        Box::new(|_| StreamReply::ReadError(TransportError::Timeout)),
    );
    assert_eq!(
        controller.poll_pairing().unwrap_err().code,
        "HOST_BRIDGE_TRANSPORT_ERROR"
    );
    let waiting = json!(controller.shell_state());
    assert_eq!(waiting["status"], "pairing_pending");
    assert!(waiting.get("bindingScope").is_none());
    let stopped = json!(controller.disconnect_host().unwrap());
    assert_eq!(stopped["status"], "disconnected");
    assert_eq!(
        controller.poll_pairing().unwrap_err().code,
        "INVALID_ARGUMENT"
    );
    assert!(vault.load_bearer(&host).unwrap().is_none());
}
