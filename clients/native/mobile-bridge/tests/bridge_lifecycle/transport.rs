use super::{intro_json, push_hello, ScriptedTransport, StreamReply};
use mobe_client_core::{ClientError, DispatchState, TransportError, WireError};
use mobe_mobile_bridge::types::map_client_error;
use mobe_mobile_bridge::{
    InMemoryVault, MobileController, MobileControllerConfig, SecretVault, ShellState,
};
use serde_json::json;
use tempfile::TempDir;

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
