use super::{
    MobileController, MobileControllerConfig, MobileSession, PublicDescriptor, RuntimePhase,
    ShellState,
};
use crate::InMemoryVault;
use mobe_client_core::{
    IntroCarrier, OpenParams, SharedTunnelTransport, TransportError, TunnelClient, TunnelStream,
    TunnelTransport,
};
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
