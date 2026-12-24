use super::{
    MobileController, MobileControllerConfig, MobileSession, PublicDescriptor, RuntimePhase,
    ShellState,
};
use crate::types::build_public_descriptor;
use crate::InMemoryVault;
use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, HelloOk, IntroCarrier, MethodDescriptor,
    OpenParams, SharedTunnelTransport, TransportError, TunnelClient, TunnelStream, TunnelTransport,
    ValidatedDescriptor, WIRE_VERSION,
};
use serde_json::json;
use tempfile::TempDir;

#[derive(Clone)]
struct NoTunnel;

impl TunnelTransport for NoTunnel {
    type Client = NoTunnel;

    fn open(&self, _: &OpenParams) -> Result<Self::Client, TransportError> {
        unreachable!("a closed session must not open a tunnel")
    }
}

impl TunnelClient for NoTunnel {
    type Stream = NoTunnel;

    fn dial(&self, _: u16, _: u64) -> Result<Self::Stream, TransportError> {
        unreachable!()
    }

    fn close(&mut self) -> Result<(), TransportError> {
        unreachable!()
    }
}

impl TunnelStream for NoTunnel {
    fn read(&mut self, _: &mut [u8], _: u64) -> Result<usize, TransportError> {
        unreachable!()
    }

    fn write(&mut self, _: &[u8], _: u64) -> Result<usize, TransportError> {
        unreachable!()
    }

    fn close_write(&mut self) -> Result<(), TransportError> {
        unreachable!()
    }

    fn close(&mut self) -> Result<(), TransportError> {
        unreachable!()
    }
}

#[test]
fn successful_call_with_closed_session_publishes_bridge_transport_error() {
    let dir = TempDir::new().unwrap();
    let config = MobileControllerConfig::default();
    let controller =
        MobileController::open_in_dir(NoTunnel, InMemoryVault::new(), dir.path(), config).unwrap();
    let target_host = "h.aaaaaaaaaaaaaaaaaaaaaaaaaa";
    let session = MobileSession::new(
        SharedTunnelTransport::new(NoTunnel),
        IntroCarrier {
            target_host: target_host.into(),
            address: "test-address".into(),
            server_public: "test-key".into(),
            port: 7448,
        },
        [0; 32],
        String::new(),
        config.session_timeouts,
    );
    let mut guard = controller.lock_state();
    guard.bridge_generation = 1;
    guard.phase = RuntimePhase::Connected {
        session: Box::new(session),
        generation: "1:1".into(),
        descriptor: PublicDescriptor {
            interface_version: 1,
            driver: "daemon".into(),
            phase: "ready".into(),
            generation: "1:1".into(),
            catalog_digest: String::new(),
            owner_scope: "u:test-owner".into(),
            owner_name: None,
            daemon_version: "0.5.6".into(),
            methods: vec![],
            verified_writes: vec![],
            capabilities: vec![],
        },
        skew_notice: None,
        last_reconcile: None,
    };

    controller
        .sync_after_success_locked(&mut guard, target_host, 1, 0)
        .unwrap();
    assert_eq!(guard.bridge_generation, 2);
    drop(guard);

    let state = controller.shell_state();
    assert!(matches!(state, ShellState::Disconnected { .. }));
    let payload = serde_json::to_value(state).unwrap();
    assert_eq!(payload["targetHost"], target_host);
    assert_eq!(payload["error"]["dispatch"], "not-dispatched");
    assert_eq!(payload["error"]["code"], "HOST_BRIDGE_TRANSPORT_ERROR");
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

fn validated(methods: Vec<MethodDescriptor>) -> ValidatedDescriptor {
    let id = "h_1234567890123456789012".to_string();
    let verified_writes = methods
        .iter()
        .filter(|method| method.mutates)
        .map(|method| method.name.clone())
        .collect();
    let catalog_digest = compute_catalog_digest(&methods).unwrap();
    let hello = HelloOk {
        wire: WIRE_VERSION.into(),
        kind: "hello-ok".into(),
        request_id: id.clone(),
        ok: true,
        interface_version: 1,
        generation: 7,
        owner_scope: "u:test-owner".into(),
        daemon_version: "0.5.6".into(),
        catalog_digest,
        methods,
        verified_writes,
        capabilities: vec![],
    };
    ValidatedDescriptor::validate(hello, &id).unwrap()
}

#[test]
fn not_ready_and_unpaired_read_skew_do_not_create_a_version_notice() {
    let mut methods = vec![
        method("daemon.status", false),
        method("message.send", true),
        method("conversations.post", true),
    ];
    methods[0].revision = format!("sha256:{}", "f".repeat(64));
    methods[1].callable = false;
    methods[1].state = "not-ready".into();
    let (descriptor, notice) = build_public_descriptor(&validated(methods.clone()), "1:7");
    assert!(notice.is_none());
    let read = descriptor
        .methods
        .iter()
        .find(|method| method.name == "daemon.status")
        .unwrap();
    let not_ready = descriptor
        .methods
        .iter()
        .find(|method| method.name == "message.send")
        .unwrap();
    assert!(read.callable);
    assert_eq!(not_ready.state, "not-ready");

    methods[2].revision = format!("sha256:{}", "e".repeat(64));
    let (descriptor, notice) = build_public_descriptor(&validated(methods), "1:7");
    let notice = notice.expect("the bad write is incompatible");
    assert_eq!(notice.disabled_methods, vec!["conversations.post"]);
    assert!(!notice.message.contains("只读"));
    let incompatible = descriptor
        .methods
        .iter()
        .find(|method| method.name == "conversations.post")
        .unwrap();
    assert_eq!(incompatible.state, "incompatible");
}

#[test]
fn operation_key_is_inserted_only_when_the_business_schema_declares_it() {
    let mut declared = method("message.send", true);
    declared.params_schema = json!({
        "type": "object",
        "properties": {"idempotencyKey": {"type": "string"}}
    });
    declared.revision = compute_method_revision(&declared).unwrap().0;
    let mut params = json!({});
    let key = super::writes::prepare_operation_key(&declared, &mut params).unwrap();
    assert_eq!(params["idempotencyKey"].as_str(), Some(key.as_str()));

    let undeclared = method("agent.update", true);
    let mut params = json!({"name": "new-name"});
    super::writes::prepare_operation_key(&undeclared, &mut params).unwrap();
    assert_eq!(params, json!({"name": "new-name"}));
}
