use super::{intro_json, push_hello, ScriptedTransport, StreamReply};
use mobe_client_core::{ClientError, DispatchState, TransportError, WireError};
use mobe_mobile_bridge::types::map_client_error;
use mobe_mobile_bridge::{
    InMemoryVault, MobileController, MobileControllerConfig, SecretVault, ShellState,
};
use serde_json::json;
use tempfile::TempDir;

fn assert_no_scope(state: ShellState, status: &str) {
    let dto = serde_json::to_value(state).unwrap();
    assert_eq!(dto["status"], status);
    assert!(dto.get("bindingScope").is_none());
    assert!(dto.get("binding_scope").is_none());
}

fn connected_scope(state: ShellState) -> String {
    let dto = serde_json::to_value(state).unwrap();
    assert_eq!(dto["status"], "connected");
    assert!(dto.get("binding_scope").is_none());
    assert!(dto["descriptor"].get("bindingScope").is_none());
    let scope = dto["bindingScope"].as_str().expect("missing bindingScope");
    assert!(!scope.trim().is_empty());
    assert_ne!(dto["descriptor"]["generation"], scope);
    scope.to_owned()
}

#[test]
fn public_snapshot_distinguishes_write_skew_verification_and_readiness() {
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
    let owner = "u:owner-projection";
    let (host, sp, intro) = intro_json(owner, 7, "tcProjection");
    ctrl.import_intro(&intro, None).unwrap();
    vault.store_bearer(&host, &"A".repeat(43)).unwrap();
    for (generation, skew, ready, verified, state, callable) in [
        (1, true, true, true, "incompatible", false),
        (2, false, true, false, "available", false),
        (3, false, false, false, "not-ready", false),
        (4, false, true, true, "available", true),
    ] {
        transport.push_host(
            &sp,
            Box::new(move |req| {
                assert_eq!(req["type"], "hello");
                let mut hello = super::hello_ok_reply(req, owner, generation, skew);
                if !verified {
                    hello["verifiedWrites"] = json!(["conversations.post"]);
                }
                if !ready {
                    let send = hello["methods"]
                        .as_array_mut()
                        .unwrap()
                        .iter_mut()
                        .find(|m| m["name"] == "message.send")
                        .unwrap();
                    send["callable"] = json!(false);
                    send["state"] = json!("not-ready");
                }
                StreamReply::Json(hello)
            }),
        );
        let snapshot = serde_json::to_value(ctrl.connect_host(&host).unwrap()).unwrap();
        assert_eq!(snapshot["status"], "connected");
        let descriptor = &snapshot["descriptor"];
        let methods = descriptor["methods"].as_array().unwrap();
        let send = methods
            .iter()
            .find(|m| m["name"] == "message.send")
            .unwrap();
        assert_eq!(send["state"], state);
        assert_eq!(send["mutates"], true);
        assert_eq!(send["callable"], callable);
        let writes = descriptor["verifiedWrites"].as_array().unwrap();
        assert_eq!(writes.contains(&json!("message.send")), callable);
        assert!(writes.contains(&json!("conversations.post")));
        if skew {
            assert_eq!(
                snapshot["skewNotice"]["disabledMethods"],
                json!(["message.send"])
            );
        } else {
            assert!(snapshot.get("skewNotice").is_none());
        }
    }
}

#[test]
fn single_host_scope_survives_transport_loss_but_not_replacement_or_reopen() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let vault = InMemoryVault::new();
    let open = || {
        MobileController::open_in_dir(
            transport.clone(),
            vault.clone(),
            dir.path(),
            MobileControllerConfig {
                single_host: true,
                ..Default::default()
            },
        )
        .unwrap()
    };
    let ctrl = open();
    let owner = "u:owner-scope";
    let (host, sp, intro) = intro_json(owner, 7, "tcScope");
    ctrl.import_intro(&intro, None).unwrap();
    let original = "A".repeat(43);
    vault.store_bearer(&host, &original).unwrap();
    push_hello(&transport, &sp, owner, 1, false);
    let initial = ctrl.connect_host(&host).unwrap();
    let ShellState::Connected { ref descriptor, .. } = initial else {
        panic!("expected a connected session");
    };
    let generation = descriptor.generation.clone();
    let scope = connected_scope(initial);
    let dto = serde_json::to_string(&ctrl.shell_state()).unwrap();
    assert!(!dto.contains(&original));
    assert!(!dto.contains(&mobe_client_core::secret_hash_hex(&original)));
    assert_eq!(connected_scope(ctrl.shell_state()), scope);
    transport.push_host(
        &sp,
        Box::new(|_| StreamReply::ReadError(TransportError::Timeout)),
    );
    let err = ctrl
        .invoke(&host, &generation, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(err.code, "HOST_BRIDGE_TRANSPORT_ERROR");
    assert_no_scope(ctrl.shell_state(), "disconnected");
    push_hello(&transport, &sp, owner, 2, false);
    let next = ctrl.connect_host(&host).unwrap();
    assert_ne!(
        serde_json::to_value(&next).unwrap()["descriptor"]["generation"],
        generation
    );
    assert_eq!(connected_scope(next), scope);
    vault.store_bearer(&host, &"B".repeat(43)).unwrap();
    push_hello(&transport, &sp, owner, 2, false);
    let changed = connected_scope(ctrl.connect_host(&host).unwrap());
    assert_ne!(changed, scope);
    drop(ctrl);
    let disk = std::fs::read_to_string(dir.path().join("known-hosts.json")).unwrap();
    assert!(!disk.contains(&scope) && !disk.contains(&changed));
    let reopened = open();
    push_hello(&transport, &sp, owner, 2, false);
    assert_ne!(
        connected_scope(reopened.connect_host(&host).unwrap()),
        changed
    );
}

#[test]
fn single_host_confirmation_rotates_scope_even_for_same_host_and_owner() {
    let dir = TempDir::new().unwrap();
    let transport = ScriptedTransport::default();
    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        InMemoryVault::new(),
        dir.path(),
        MobileControllerConfig {
            single_host: true,
            ..Default::default()
        },
    )
    .unwrap();
    let owner = "u:owner-repair";
    assert_no_scope(ctrl.shell_state(), "unpaired");
    let (host, sp, intro) = intro_json(owner, 6, "tcRepair");
    ctrl.import_intro(&intro, None).unwrap();
    let pair = || {
        transport.push_host(&sp, Box::new(|req| {
            assert_eq!(req["type"], "pair");
            StreamReply::Json(json!({
                "wire": super::WIRE_VERSION, "type": "pair-response", "requestId": req["requestId"],
                "ok": true, "status": "pending", "generation": 1,
                "expiresAtMs": 2_000_000_000_000i64, "daemonVersion": "0.5.5.4"
            }))
        }));
        let pending = ctrl
            .start_pairing(Some(&host), "4821 3057", "Test Mac")
            .unwrap();
        assert_no_scope(pending, "pairing_pending");
        transport.push_host(&sp, Box::new(|req| {
            assert_eq!(req["type"], "pair-status");
            StreamReply::Json(json!({
                "wire": super::WIRE_VERSION, "type": "pair-status-response", "requestId": req["requestId"],
                "ok": true, "status": "confirmed", "generation": 2, "bearer": "C".repeat(43),
                "expiresAtMs": 2_000_000_000_000i64, "daemonVersion": "0.5.5.4"
            }))
        }));
        push_hello(&transport, &sp, owner, 2, false);
        ctrl.poll_pairing().unwrap()
    };
    let first = pair();
    ctrl.disconnect_host().unwrap();
    let second = pair();
    assert_ne!(connected_scope(first), connected_scope(second));
}

#[test]
fn default_phone_exposes_binding_scope_only_after_handshake() {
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
    assert_no_scope(ctrl.shell_state(), "unpaired");
    let (host, sp, intro) = intro_json("u:owner-phone", 5, "tcPhone");
    ctrl.import_intro(&intro, None).unwrap();
    vault.store_bearer(&host, &"P".repeat(43)).unwrap();
    push_hello(&transport, &sp, "u:owner-phone", 1, false);
    let scope = connected_scope(ctrl.connect_host(&host).unwrap());
    assert_eq!(connected_scope(ctrl.shell_state()), scope);
    assert_no_scope(ctrl.disconnect_host().unwrap(), "disconnected");
    vault.delete_bearer(&host).unwrap();
    let err = ctrl.connect_host(&host).unwrap_err();
    assert_eq!(err.code, "PAIRING_REQUIRED");
    assert_no_scope(ctrl.shell_state(), "unpaired");
    vault.store_bearer(&host, &"P".repeat(43)).unwrap();
    push_hello(&transport, &sp, "u:owner-phone", 1, false);
    assert_ne!(connected_scope(ctrl.connect_host(&host).unwrap()), scope);
}

#[test]
fn daemon_wire_refusal_keeps_its_code_and_dispatch() {
    let data = json!({"reason": "invalid-parameter"});
    let error = map_client_error(ClientError::Wire(WireError {
        code: "INVALID_ARGUMENT".into(),
        dispatch: DispatchState::NotDispatched,
        message: "invalid request".into(),
        data: Some(data.clone()),
    }));
    let payload = serde_json::to_value(error).unwrap();
    assert_eq!(payload["code"], "INVALID_ARGUMENT");
    assert_eq!(payload["dispatch"], "not-dispatched");
    assert_eq!(payload["data"], data);
}

#[test]
fn in_session_read_timeout_reports_bridge_transport_error_and_retires_connection() {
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
    let owner = "u:owner-read-drop";
    let (host, server_public, intro) = intro_json(owner, 7, "tcREADDROP");
    controller.import_intro(&intro, None).unwrap();
    vault.store_bearer(&host, &"F".repeat(43)).unwrap();
    push_hello(&transport, &server_public, owner, 1, false);
    let ShellState::Connected { descriptor, .. } = controller.connect_host(&host).unwrap() else {
        panic!("expected a connected session");
    };
    transport.push_host(
        &server_public,
        Box::new(|req| {
            assert_eq!(req["method"], "daemon.status");
            StreamReply::ReadError(TransportError::Timeout)
        }),
    );

    let error = controller
        .invoke(&host, &descriptor.generation, "daemon.status", json!({}))
        .unwrap_err();
    let payload = serde_json::to_value(&error).unwrap();
    assert_eq!(payload["dispatch"], "not-dispatched");
    assert_eq!(payload["code"], "HOST_BRIDGE_TRANSPORT_ERROR");
    let ShellState::Disconnected {
        target_host,
        error: state_error,
        ..
    } = controller.shell_state()
    else {
        panic!("expected a disconnected session");
    };
    assert_eq!(target_host.as_deref(), Some(host.as_str()));
    assert_eq!(state_error, error);
    let stale = controller
        .invoke(&host, &descriptor.generation, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");
    assert_eq!(stale.dispatch, "not-dispatched");
    assert_eq!(
        transport
            .seen_methods()
            .iter()
            .filter(|method| *method == "daemon.status")
            .count(),
        1
    );
}
