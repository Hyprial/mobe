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

fn introduction(host: &str, key: u8, address: &str) -> String {
    json!({
        "v": 1, "kind": "mobe-mobile-intro", "targetHost": host,
        "serverPublic": format!("nodekey:{key:064x}"), "address": address, "port": 7448
    })
    .to_string()
}

fn single_host() -> MobileControllerConfig {
    MobileControllerConfig {
        single_host: true,
        ..Default::default()
    }
}

#[test]
fn single_host_checks_identity_before_writing_secrets_even_after_restart() {
    use crate::SecretVault;
    let dir = TempDir::new().unwrap();
    let vault = InMemoryVault::new();
    let open = || MobileController::open_in_dir(NoTunnel, vault.clone(), dir.path(), single_host());
    let a = "h.aaaaaaaaaaaaaaaaaaaaaaaaaa";
    let b = "h.bbbbbbbbbbbbbbbbbbbbbbbbbb";
    open()
        .unwrap()
        .import_intro(&introduction(a, 1, "tcFirst"), None)
        .unwrap();
    let controller = open().unwrap();
    let file = dir.path().join(super::KNOWN_HOSTS_FILE);
    let original = std::fs::read(&file).unwrap();
    for rejected in [
        introduction(b, 2, "tcOther"),
        introduction(a, 2, "tcChanged"),
    ] {
        let err = controller
            .import_intro(&rejected, Some("different"))
            .unwrap_err();
        assert_eq!(err.code, "REMOTE_HOST_CONFLICT");
        assert_eq!(err.dispatch, "not-dispatched");
    }
    assert_eq!(
        controller.switch_host(b).unwrap_err().code,
        "INTRO_REQUIRED"
    );
    assert!(matches!(
        controller.shell_state(),
        ShellState::Unpaired { .. }
    ));
    assert_eq!(std::fs::read(file).unwrap(), original);
    assert!(vault.load_intro_address(b).unwrap().is_none());
    assert_eq!(
        vault.load_intro_address(a).unwrap().as_deref(),
        Some("tcFirst")
    );
    controller
        .import_intro(&introduction(a, 1, "tcRenewed"), None)
        .unwrap();
    assert_eq!(
        vault.load_intro_address(a).unwrap().as_deref(),
        Some("tcRenewed")
    );
}

#[test]
fn single_host_rejects_ambiguous_disk_state_without_pruning_mobile_hosts() {
    let dir = TempDir::new().unwrap();
    let vault = InMemoryVault::new();
    let open = |config| MobileController::open_in_dir(NoTunnel, vault.clone(), dir.path(), config);
    let phone = open(MobileControllerConfig::default()).unwrap();
    let a = "h.aaaaaaaaaaaaaaaaaaaaaaaaaa";
    let b = "h.bbbbbbbbbbbbbbbbbbbbbbbbbb";
    phone
        .import_intro(&introduction(a, 1, "tcFirst"), None)
        .unwrap();
    let file = dir.path().join(super::KNOWN_HOSTS_FILE);
    use mobe_client_core::{AtomicJsonStore, StoreBackend};
    let store = AtomicJsonStore::new(file.clone());
    let original = store.load().unwrap().unwrap();
    assert!(!store.last_recovered_from_backup());
    let mut mismatched = original.clone();
    let hosts = mismatched["hosts"].as_object_mut().unwrap();
    let record = hosts.remove(a).unwrap();
    hosts.insert(b.to_owned(), record);
    store.save(&mismatched).unwrap();

    let loaded = super::load_known_hosts(&store).unwrap();
    assert!(!store.last_recovered_from_backup());
    assert_eq!(loaded.len(), 1);
    assert_eq!(loaded[b].target_host, a);
    let error = open(single_host())
        .err()
        .expect("single-host controller accepted a mismatched host index");
    assert_eq!(error.code, "STORE_CORRUPTED");
    store.save(&original).unwrap();
    phone
        .import_intro(&introduction(b, 2, "tcOther"), None)
        .unwrap();
    let before = std::fs::read(&file).unwrap();
    assert_eq!(open(single_host()).err().unwrap().code, "STORE_CORRUPTED");
    assert_eq!(std::fs::read(file).unwrap(), before);
    assert_eq!(
        open(Default::default()).unwrap().lock_state().hosts.len(),
        2
    );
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
        binding_scope: None,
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
    let snapshot = json!(super::snapshot_state(&guard));
    assert_eq!(snapshot["status"], "connected");
    assert!(snapshot.get("bindingScope").is_none());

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
        owner_name: None,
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
