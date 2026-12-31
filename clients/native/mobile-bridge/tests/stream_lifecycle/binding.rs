use super::{
    intro_json, push_hello_reply, push_stream_open_reply, server_pub, ScriptedStreamTransport,
    StreamScript, OPEN_SSE, WIRE_VERSION,
};
use mobe_mobile_bridge::{
    AtomicJsonStore, BridgeError, InMemoryVault, MobileController, MobileControllerConfig,
    SecretVault, ShellState, VaultError,
};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::Duration;
use tempfile::TempDir;

const OWNER: &str = "u:owner-binding";
const WAIT: Duration = Duration::from_secs(10);
type Controller = MobileController<ScriptedStreamTransport, ScriptedVault, AtomicJsonStore>;

#[derive(Clone, Default)]
struct ScriptedVault {
    inner: InMemoryVault,
    fail_next_read: Arc<AtomicBool>,
}

impl SecretVault for ScriptedVault {
    fn get_or_create_master_key(&self) -> Result<[u8; 32], VaultError> {
        self.inner.get_or_create_master_key()
    }

    fn load_bearer(&self, host: &str) -> Result<Option<String>, VaultError> {
        if self.fail_next_read.swap(false, Ordering::SeqCst) {
            return Err(VaultError::Platform("temporary".into()));
        }
        self.inner.load_bearer(host)
    }

    fn store_bearer(&self, host: &str, bearer: &str) -> Result<(), VaultError> {
        self.inner.store_bearer(host, bearer)
    }

    fn delete_bearer(&self, host: &str) -> Result<(), VaultError> {
        self.inner.delete_bearer(host)
    }

    fn load_intro_address(&self, host: &str) -> Result<Option<String>, VaultError> {
        self.inner.load_intro_address(host)
    }

    fn store_intro_address(&self, host: &str, address: &str) -> Result<(), VaultError> {
        self.inner.store_intro_address(host, address)
    }

    fn delete_intro_address(&self, host: &str) -> Result<(), VaultError> {
        self.inner.delete_intro_address(host)
    }
}

struct Fixture {
    ctrl: Arc<Controller>,
    transport: ScriptedStreamTransport,
    vault: ScriptedVault,
    host: String,
    sp: String,
    _dir: TempDir,
}

impl Fixture {
    fn phone() -> Self {
        Self::with_config(MobileControllerConfig::default())
    }

    fn new() -> Self {
        Self::with_config(MobileControllerConfig {
            single_host: true,
            ..Default::default()
        })
    }

    fn with_config(config: MobileControllerConfig) -> Self {
        let dir = TempDir::new().unwrap();
        let transport = ScriptedStreamTransport::default();
        let vault = ScriptedVault::default();
        let sp = server_pub(11);
        let (host, intro) = intro_json(OWNER, &sp, 7462);
        let ctrl =
            MobileController::open_in_dir(transport.clone(), vault.clone(), dir.path(), config)
                .unwrap();
        ctrl.import_intro(&intro, None).unwrap();
        vault.store_bearer(&host, &"A".repeat(43)).unwrap();
        Self {
            ctrl: Arc::new(ctrl),
            transport,
            vault,
            host,
            sp,
            _dir: dir,
        }
    }

    fn connect(&self) -> (String, Value) {
        push_hello_reply(&self.transport, &self.sp, OWNER, 1, true);
        let dto = serde_json::to_value(self.ctrl.connect_host(&self.host).unwrap()).unwrap();
        assert_eq!(dto["status"], "connected");
        (
            dto["descriptor"]["generation"].as_str().unwrap().to_owned(),
            dto["bindingScope"].clone(),
        )
    }

    fn subscribe(&self, generation: &str) -> Result<String, BridgeError> {
        push_hello_reply(&self.transport, &self.sp, OWNER, 1, true);
        push_stream_open_reply(&self.transport, &self.sp, OPEN_SSE);
        self.ctrl
            .stream_open(&self.host, generation, "daemon.subscribe", json!({}))
    }

    fn replace(&self, remove: bool) {
        if remove {
            self.vault.delete_bearer(&self.host).unwrap();
        } else {
            self.vault
                .store_bearer(&self.host, &"B".repeat(43))
                .unwrap();
        }
    }

    fn transport_counts(&self) -> (u64, usize) {
        let bus = self.transport.bus.lock().unwrap();
        (bus.next_client, bus.dial_count)
    }

    fn check_retired(&self, generation: &str, remove: bool) {
        assert!(
            matches!(self.ctrl.shell_state(), ShellState::Disconnected { ref error, .. } if error.code == "PAIRING_REQUIRED")
        );
        assert_eq!(self.ctrl.active_stream_count(), 0);
        let stale = self
            .ctrl
            .invoke(&self.host, generation, "daemon.status", json!({}))
            .unwrap_err();
        assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");
        assert_eq!(stale.dispatch, "not-dispatched");
        assert!(self.vault.load_bearer(&self.host).unwrap() == (!remove).then(|| "B".repeat(43)));
    }

    fn reconnect_stream(&self, old: &str, scope: &Value) -> String {
        let (generation, next) = self.connect();
        assert_ne!(generation, old);
        assert!(scope.as_str().is_some_and(|s| !s.is_empty()));
        assert!(next.as_str().is_some_and(|s| !s.is_empty()));
        assert_ne!(scope, &next);
        let stream = self.subscribe(&generation).unwrap();
        assert_eq!(self.ctrl.active_stream_count(), 1);
        stream
    }

    fn read_and_close(&self, stream: &str) {
        assert_eq!(self.ctrl.active_stream_count(), 1);
        assert_eq!(self.ctrl.stream_read(stream).unwrap().unwrap(), OPEN_SSE);
        self.ctrl.stream_close(stream);
        assert_eq!(self.ctrl.active_stream_count(), 0);
    }

    fn recover(&self, old: &str, scope: Value) {
        self.read_and_close(&self.reconnect_stream(old, &scope));
    }
}

fn assert_retired_before_dial(f: &Fixture, generation: &str, old: &str, remove: bool) {
    let before = f.transport_counts();
    let closed = f.transport.closed_event_streams();
    let err = f.subscribe(generation).unwrap_err();
    assert_eq!(err.code, "PAIRING_REQUIRED");
    assert_eq!(err.dispatch, "not-dispatched");
    assert_eq!(f.transport_counts(), before);
    assert_eq!(f.transport.closed_event_streams(), closed + 1);
    f.check_retired(generation, remove);
    assert!(f.ctrl.stream_read(old).unwrap().is_none());
    assert_eq!(f.transport_counts(), before);
    f.transport.bus.lock().unwrap().responders.clear();
}

fn before_open(remove: bool) {
    let f = Fixture::new();
    let (generation, scope) = f.connect();
    let old = f.subscribe(&generation).unwrap();
    assert_eq!(f.ctrl.active_stream_count(), 1);
    f.replace(remove);
    assert_retired_before_dial(&f, &generation, &old, remove);
    if remove {
        f.replace(false);
    }
    f.recover(&generation, scope);
}

#[test]
fn replaced_binding_retires_existing_stream_before_dial() {
    before_open(false);
}

#[test]
fn missing_binding_retires_existing_stream_before_dial() {
    before_open(true);
}

fn restore_phone_binding_after_open_failure(remove: bool) {
    let f = Fixture::phone();
    let (generation, scope) = f.connect();
    let old = f.subscribe(&generation).unwrap();
    let bearer = f.vault.load_bearer(&f.host).unwrap().unwrap();
    f.replace(remove);
    assert_retired_before_dial(&f, &generation, &old, remove);
    f.vault.store_bearer(&f.host, &bearer).unwrap();
    f.recover(&generation, scope);
}

#[test]
fn default_phone_rotates_scope_after_missing_binding_is_restored() {
    restore_phone_binding_after_open_failure(true);
}

#[test]
fn default_phone_rotates_scope_after_replaced_binding_is_restored() {
    restore_phone_binding_after_open_failure(false);
}

#[test]
fn missing_intro_and_binding_retire_stream_and_rotate_scope_on_same_binding_restore() {
    let f = Fixture::new();
    let (generation, scope) = f.connect();
    let old = f.subscribe(&generation).unwrap();
    assert_eq!(f.ctrl.active_stream_count(), 1);
    let address = f.vault.load_intro_address(&f.host).unwrap().unwrap();
    let bearer = f.vault.load_bearer(&f.host).unwrap().unwrap();
    f.vault.delete_intro_address(&f.host).unwrap();
    f.vault.delete_bearer(&f.host).unwrap();
    assert!(f.vault.load_intro_address(&f.host).unwrap().is_none());
    assert!(f.vault.load_bearer(&f.host).unwrap().is_none());
    assert_retired_before_dial(&f, &generation, &old, true);
    f.vault.store_intro_address(&f.host, &address).unwrap();
    f.vault.store_bearer(&f.host, &bearer).unwrap();
    f.recover(&generation, scope);
}

#[test]
fn default_phone_keeps_intro_error_first_when_both_entries_are_missing() {
    let f = Fixture::phone();
    let (generation, _) = f.connect();
    let old = f.subscribe(&generation).unwrap();
    f.vault.delete_intro_address(&f.host).unwrap();
    f.vault.delete_bearer(&f.host).unwrap();
    let before = f.transport_counts();
    let closed = f.transport.closed_event_streams();
    let err = f.subscribe(&generation).unwrap_err();
    assert_eq!(err.code, "INTRO_REQUIRED");
    assert_eq!(err.dispatch, "not-dispatched");
    assert!(matches!(f.ctrl.shell_state(), ShellState::Connected { .. }));
    assert_eq!(f.ctrl.active_stream_count(), 1);
    assert_eq!(f.transport.closed_event_streams(), closed);
    assert_eq!(f.ctrl.stream_read(&old).unwrap().unwrap(), OPEN_SSE);
    assert_eq!(f.transport_counts(), before);
    f.ctrl.stream_close(&old);
    assert_eq!(f.transport.closed_event_streams(), closed + 1);
}

#[test]
fn default_phone_keeps_scope_after_vault_read_error() {
    let f = Fixture::phone();
    let (generation, scope) = f.connect();
    f.vault.fail_next_read.store(true, Ordering::SeqCst);
    let before = f.transport_counts();
    let err = f
        .ctrl
        .stream_open(&f.host, &generation, "daemon.subscribe", json!({}))
        .unwrap_err();
    assert_eq!(err.code, "VAULT_ERROR");
    assert_eq!(err.dispatch, "not-dispatched");
    assert_eq!(f.transport_counts(), before);
    assert_eq!(json!(f.ctrl.shell_state())["bindingScope"], scope);
    f.read_and_close(&f.subscribe(&generation).unwrap());
    assert_eq!(f.connect().1, scope);
}

fn revoked_response(req: &Value) -> StreamScript {
    StreamScript::Json(json!({
        "wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"],
        "ok": false, "dispatch": "not-dispatched", "code": "CALLER_NOT_AUTHORIZED",
        "message": "binding revoked", "data": {"reason": "binding-revoked"}
    }))
}

fn revocation_with_vault_read_error(stream: bool) {
    let f = Fixture::phone();
    let (generation, scope) = f.connect();
    let old = f.subscribe(&generation).unwrap();
    let bearer = f.vault.load_bearer(&f.host).unwrap().unwrap();
    if stream {
        push_hello_reply(&f.transport, &f.sp, OWNER, 1, true);
    }
    let vault = f.vault.clone();
    f.transport.push(
        &f.sp,
        Box::new(move |req| {
            vault.fail_next_read.store(true, Ordering::SeqCst);
            revoked_response(req)
        }),
    );
    let err = if stream {
        f.ctrl
            .stream_open(&f.host, &generation, "daemon.subscribe", json!({}))
            .unwrap_err()
    } else {
        f.ctrl
            .invoke(&f.host, &generation, "daemon.status", json!({}))
            .unwrap_err()
    };
    assert_eq!(err.code, "CALLER_NOT_AUTHORIZED");
    assert!(err.revoked);
    let state = json!(f.ctrl.shell_state());
    assert_eq!(state["status"], "unpaired");
    assert_eq!(state["lastError"]["data"]["reason"], "binding-revoked");
    assert!(state.get("bindingScope").is_none());
    assert_eq!(f.ctrl.active_stream_count(), 0);
    assert!(f.ctrl.stream_read(&old).unwrap().is_none());
    let stale = f
        .ctrl
        .invoke(&f.host, &generation, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(stale.code, "BACKEND_CONNECTION_RETIRED");
    assert!(f.vault.load_bearer(&f.host).unwrap() == Some(bearer));
    f.recover(&generation, scope);
}

#[test]
fn default_phone_honors_stream_revocation_on_vault_read_error() {
    revocation_with_vault_read_error(true);
}

#[test]
fn default_phone_honors_invoke_revocation_on_vault_read_error() {
    revocation_with_vault_read_error(false);
}

fn during_open(f: Fixture, revoked: bool, trigger_retirement: bool) {
    let (generation, scope) = f.connect();
    let (entered, waiting) = mpsc::channel();
    let (release, blocked) = mpsc::channel();
    push_hello_reply(&f.transport, &f.sp, OWNER, 1, true);
    f.transport.push(
        &f.sp,
        Box::new(move |req| {
            assert_eq!(req["type"], "stream-request");
            entered.send(()).unwrap();
            blocked.recv_timeout(WAIT).unwrap();
            if revoked {
                return revoked_response(req);
            }
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION, "type": "stream-open", "requestId": req["requestId"],
                    "ok": true, "method": "daemon.subscribe", "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                OPEN_SSE.to_vec(),
            )
        }),
    );
    let ctrl = f.ctrl.clone();
    let host = f.host.clone();
    let old = generation.clone();
    let opener =
        std::thread::spawn(move || ctrl.stream_open(&host, &old, "daemon.subscribe", json!({})));
    waiting.recv_timeout(WAIT).unwrap();
    f.replace(false);
    let before = f.transport_counts();
    let second = trigger_retirement.then(|| f.subscribe(&generation));
    let after_second = f.transport_counts();
    let replacement =
        if trigger_retirement && matches!(f.ctrl.shell_state(), ShellState::Disconnected { .. }) {
            f.check_retired(&generation, false);
            f.transport.bus.lock().unwrap().responders.clear();
            Some(f.reconnect_stream(&generation, &scope))
        } else {
            None
        };
    let before_release = f.transport_counts();
    let closed = f.transport.closed_event_streams();
    release.send(()).unwrap();
    let late = opener.join().unwrap();
    if let Some(second) = second {
        let error = second.unwrap_err();
        assert_eq!(error.code, "PAIRING_REQUIRED");
        assert_eq!(error.dispatch, "not-dispatched");
        assert!(replacement.is_some());
    }
    assert_eq!(after_second, before);
    let error = late.unwrap_err();
    assert!(f.vault.load_bearer(&f.host).unwrap() == Some("B".repeat(43)));
    assert_eq!(error.dispatch, "not-dispatched");
    assert_eq!(
        error.code,
        if trigger_retirement {
            "BACKEND_CONNECTION_RETIRED"
        } else {
            "PAIRING_REQUIRED"
        }
    );
    assert_eq!(f.transport.closed_event_streams(), closed + 1);
    assert_eq!(f.transport_counts(), before_release);
    if let Some(stream) = replacement {
        assert!(matches!(f.ctrl.shell_state(), ShellState::Connected { .. }));
        f.read_and_close(&stream);
    } else {
        f.check_retired(&generation, false);
        f.recover(&generation, scope);
    }
}

#[test]
fn retired_open_cannot_register_a_late_success() {
    during_open(Fixture::new(), false, true);
    during_open(Fixture::phone(), false, true);
}

#[test]
fn retired_open_cannot_purge_the_replacement_on_late_revocation() {
    during_open(Fixture::new(), true, true);
    during_open(Fixture::phone(), true, true);
}

#[test]
fn changed_binding_during_open_is_rechecked_before_registration() {
    during_open(Fixture::new(), false, false);
    during_open(Fixture::phone(), false, false);
}

#[test]
fn changed_binding_during_open_is_rechecked_before_purge() {
    during_open(Fixture::new(), true, false);
    during_open(Fixture::phone(), true, false);
}
