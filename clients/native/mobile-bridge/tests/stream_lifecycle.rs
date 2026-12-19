//! Host-side integration tests for isolated mobile SSE streams in `mobe-mobile-bridge`.
//!
//! Verifies negotiated `daemon.subscribe` streaming alongside concurrent unary
//! writes, immediate cancellation on host switch/disconnect/suspend, revocation
//! purge on stream open, and legacy daemon fail-closed behavior.
//!
//! The scripted transport models the Tailcat peer slot measured in #1373: the
//! newest live client opened for a server owns the slot, and streams dialed on an
//! older live client of the same server fail. SSE bytes queued with `push_sse`
//! are delivered only to event-stream connections that still own the slot.

use std::collections::{BTreeMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::thread;

use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, derive_target_host, MethodDescriptor,
    OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport,
    CAPABILITY_SERVER_STREAM, INTERFACE_VERSION, WIRE_VERSION,
};
use mobe_mobile_bridge::{
    InMemoryVault, MobileController, MobileControllerConfig, SecretVault, ShellState,
};
use serde_json::{json, Value};
use tempfile::TempDir;

type StreamResponder = Box<dyn FnMut(&Value) -> StreamScript + Send>;

enum StreamScript {
    Json(Value),
    JsonAndRaw(Value, Vec<u8>),
}

#[derive(Default)]
struct StreamBus {
    responders: BTreeMap<String, VecDeque<StreamResponder>>,
    closed_streams: usize,
    dial_count: usize,
    next_client: u64,
    live_clients: BTreeMap<String, Vec<u64>>,
    max_live_clients: usize,
    sse_tail: BTreeMap<String, VecDeque<Vec<u8>>>,
    failing_dials: usize,
}

impl StreamBus {
    fn owns_slot(&self, server_public: &str, client_id: u64) -> bool {
        self.live_clients
            .get(server_public)
            .and_then(|ids| ids.last())
            == Some(&client_id)
    }
}

#[derive(Clone, Default)]
struct ScriptedStreamTransport {
    bus: Arc<Mutex<StreamBus>>,
}

impl ScriptedStreamTransport {
    fn push(&self, server_public: &str, responder: StreamResponder) {
        self.bus
            .lock()
            .unwrap()
            .responders
            .entry(server_public.to_string())
            .or_default()
            .push_back(responder);
    }

    fn dial_count(&self) -> usize {
        self.bus.lock().unwrap().dial_count
    }

    fn closed_streams(&self) -> usize {
        self.bus.lock().unwrap().closed_streams
    }

    fn max_live_clients(&self) -> usize {
        self.bus.lock().unwrap().max_live_clients
    }

    fn live_clients(&self, server_public: &str) -> usize {
        self.bus
            .lock()
            .unwrap()
            .live_clients
            .get(server_public)
            .map_or(0, Vec::len)
    }

    fn fail_next_dials(&self, count: usize) {
        self.bus.lock().unwrap().failing_dials = count;
    }

    fn push_sse(&self, server_public: &str, bytes: &[u8]) {
        self.bus
            .lock()
            .unwrap()
            .sse_tail
            .entry(server_public.to_string())
            .or_default()
            .push_back(bytes.to_vec());
    }
}

struct ScriptedStreamClient {
    server_public: String,
    client_id: u64,
    closed: bool,
    bus: Arc<Mutex<StreamBus>>,
}

impl ScriptedStreamClient {
    fn release(&mut self) {
        if self.closed {
            return;
        }
        self.closed = true;
        let mut bus = self.bus.lock().unwrap();
        if let Some(ids) = bus.live_clients.get_mut(&self.server_public) {
            ids.retain(|id| *id != self.client_id);
        }
    }
}

impl Drop for ScriptedStreamClient {
    fn drop(&mut self) {
        self.release();
    }
}

struct ScriptedStreamConn {
    server_public: String,
    client_id: u64,
    event_stream: bool,
    bus: Arc<Mutex<StreamBus>>,
    write_buf: Vec<u8>,
    read_chunks: VecDeque<Result<Vec<u8>, TransportError>>,
    closed: bool,
}

impl TunnelTransport for ScriptedStreamTransport {
    type Client = ScriptedStreamClient;

    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        let mut bus = self.bus.lock().unwrap();
        bus.next_client += 1;
        let client_id = bus.next_client;
        let live = bus
            .live_clients
            .entry(params.expected_server_public.clone())
            .or_default();
        live.push(client_id);
        let count = live.len();
        bus.max_live_clients = bus.max_live_clients.max(count);
        Ok(ScriptedStreamClient {
            server_public: params.expected_server_public.clone(),
            client_id,
            closed: false,
            bus: Arc::clone(&self.bus),
        })
    }
}

impl TunnelClient for ScriptedStreamClient {
    type Stream = ScriptedStreamConn;

    fn dial(&self, _port: u16, _timeout_ms: u64) -> Result<Self::Stream, TransportError> {
        if self.closed {
            return Err(TransportError::Closed);
        }
        {
            let mut bus = self.bus.lock().unwrap();
            if bus.failing_dials > 0 {
                bus.failing_dials -= 1;
                return Err(TransportError::Transport("dial failed".into()));
            }
            bus.dial_count += 1;
        }
        Ok(ScriptedStreamConn {
            server_public: self.server_public.clone(),
            client_id: self.client_id,
            event_stream: false,
            bus: Arc::clone(&self.bus),
            write_buf: Vec::new(),
            read_chunks: VecDeque::new(),
            closed: false,
        })
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.release();
        Ok(())
    }
}

impl TunnelStream for ScriptedStreamConn {
    fn read(&mut self, buf: &mut [u8], _timeout_ms: u64) -> Result<usize, TransportError> {
        if self.closed {
            return Err(TransportError::Closed);
        }
        {
            let mut bus = self.bus.lock().unwrap();
            if !bus.owns_slot(&self.server_public, self.client_id) {
                return Err(TransportError::Transport(
                    "peer slot taken by a newer client".into(),
                ));
            }
            if self.event_stream && self.read_chunks.is_empty() {
                if let Some(tail) = bus
                    .sse_tail
                    .get_mut(&self.server_public)
                    .and_then(VecDeque::pop_front)
                {
                    self.read_chunks.push_back(Ok(tail));
                }
            }
        }
        let Some(front) = self.read_chunks.front_mut() else {
            return Err(TransportError::Timeout);
        };
        match front {
            Ok(bytes) if bytes.is_empty() => {
                self.read_chunks.pop_front();
                Ok(0)
            }
            Ok(bytes) => {
                let n = buf.len().min(bytes.len());
                buf[..n].copy_from_slice(&bytes[..n]);
                bytes.drain(..n);
                if bytes.is_empty() {
                    self.read_chunks.pop_front();
                }
                Ok(n)
            }
            Err(_) => {
                let err = self.read_chunks.pop_front().unwrap().unwrap_err();
                Err(err)
            }
        }
    }

    fn write(&mut self, buf: &[u8], _timeout_ms: u64) -> Result<usize, TransportError> {
        if self.closed {
            return Err(TransportError::Closed);
        }
        self.write_buf.extend_from_slice(buf);
        while self.write_buf.len() >= 4 {
            let len = u32::from_be_bytes([
                self.write_buf[0],
                self.write_buf[1],
                self.write_buf[2],
                self.write_buf[3],
            ]) as usize;
            if self.write_buf.len() < 4 + len {
                break;
            }
            let payload: Vec<u8> = self.write_buf.drain(..4 + len).skip(4).collect();
            let req: Value = serde_json::from_slice(&payload).unwrap();
            if req["type"] == "stream-request" {
                self.event_stream = true;
            }
            let maybe = self
                .bus
                .lock()
                .unwrap()
                .responders
                .get_mut(&self.server_public)
                .and_then(VecDeque::pop_front);
            let mut responder = maybe
                .unwrap_or_else(|| panic!("unexpected frame without scripted responder: {req}"));
            match responder(&req) {
                StreamScript::Json(reply) => {
                    let raw = frame_json(&reply);
                    self.read_chunks.push_back(Ok(raw));
                }
                StreamScript::JsonAndRaw(reply, tail) => {
                    let mut raw = frame_json(&reply);
                    raw.extend_from_slice(&tail);
                    self.read_chunks.push_back(Ok(raw));
                }
            }
        }
        Ok(buf.len())
    }

    fn close_write(&mut self) -> Result<(), TransportError> {
        Ok(())
    }

    fn close(&mut self) -> Result<(), TransportError> {
        if !self.closed {
            self.closed = true;
            self.bus.lock().unwrap().closed_streams += 1;
        }
        Ok(())
    }
}

fn frame_json(value: &Value) -> Vec<u8> {
    let bytes = serde_json::to_vec(value).unwrap();
    let mut out = Vec::with_capacity(4 + bytes.len());
    out.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
    out.extend_from_slice(&bytes);
    out
}

fn server_pub(seed: u8) -> String {
    format!("nodekey:{:02x}", seed).to_string() + &"a".repeat(62)
}

fn intro_json(owner: &str, sp: &str, port: u16) -> (String, String) {
    let host = derive_target_host(owner, sp).unwrap();
    let raw = json!({
        "v": 1,
        "kind": "mobe-mobile-intro",
        "targetHost": host,
        "address": format!("tcADDR{port}"),
        "serverPublic": sp,
        "port": port,
    })
    .to_string();
    (host, raw)
}

fn methods_for(with_stream: bool) -> (Vec<MethodDescriptor>, String) {
    let mut defs: Vec<(&str, bool, Option<&str>)> = vec![
        ("conversations.get", false, None),
        ("conversations.history", false, None),
        ("conversations.list", false, None),
        ("conversations.post", true, None),
        ("daemon.status", false, None),
        ("message.send", true, None),
        ("message.send.key_lookup", false, None),
    ];
    if with_stream {
        defs.push(("daemon.subscribe", false, Some("server-stream")));
    }
    let mut methods: Vec<MethodDescriptor> = defs
        .into_iter()
        .map(|(name, mutates, mode)| {
            let mut desc = MethodDescriptor {
                name: name.into(),
                callable: true,
                state: "available".into(),
                mutates,
                mode: mode.map(str::to_string),
                revision: String::new(),
                params_schema: json!({"type": "object"}),
                result_schema: json!({"type": "object"}),
            };
            desc.revision = compute_method_revision(&desc).unwrap().0;
            desc
        })
        .collect();
    methods.sort_by(|a, b| a.name.cmp(&b.name));
    let digest = compute_catalog_digest(&methods).unwrap();
    (methods, digest)
}

fn push_hello_reply(
    transport: &ScriptedStreamTransport,
    sp: &str,
    owner: &str,
    generation: u64,
    with_stream: bool,
) {
    let owner = owner.to_string();
    transport.push(
        sp,
        Box::new(move |req| {
            assert_eq!(req["type"], "hello");
            let (methods, digest) = methods_for(with_stream);
            let mut obj = json!({
                "wire": WIRE_VERSION,
                "type": "hello-ok",
                "requestId": req["requestId"],
                "ok": true,
                "interfaceVersion": INTERFACE_VERSION,
                "generation": generation,
                "ownerScope": owner,
                "daemonVersion": "0.5.5.5",
                "catalogDigest": digest,
                "methods": methods,
                "verifiedWrites": ["conversations.post", "message.send"],
            });
            if with_stream {
                obj["capabilities"] = json!([CAPABILITY_SERVER_STREAM]);
            }
            StreamScript::Json(obj)
        }),
    );
}

#[test]
fn stream_runs_independently_of_serial_writes_and_cancels_on_suspend_or_switch() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp_a = server_pub(1);
    let sp_b = server_pub(2);
    let (host_a, intro_a) = intro_json("u:owner-a", &sp_a, 7449);
    let (host_b, intro_b) = intro_json("u:owner-b", &sp_b, 7450);
    vault
        .store_bearer(&host_a, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        .unwrap();
    vault
        .store_bearer(&host_b, "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB")
        .unwrap();

    let ctrl = Arc::new(
        MobileController::open_in_dir(
            transport.clone(),
            vault,
            tmp.path(),
            MobileControllerConfig::default(),
        )
        .unwrap(),
    );
    ctrl.import_intro(&intro_a, Some("PC A")).unwrap();
    ctrl.import_intro(&intro_b, Some("PC B")).unwrap();

    push_hello_reply(&transport, &sp_a, "u:owner-a", 1, true);
    let connected = ctrl.connect_host(&host_a).unwrap();
    let generation = match connected {
        ShellState::Connected { descriptor, .. } => {
            assert_eq!(descriptor.capabilities, vec![CAPABILITY_SERVER_STREAM]);
            descriptor.generation
        }
        other => panic!("expected connected, got {other:?}"),
    };

    let unary_err = ctrl
        .invoke(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap_err();
    assert_eq!(unary_err.code, "INVALID_ARGUMENT");

    push_hello_reply(&transport, &sp_a, "u:owner-a", 1, true);
    let open_sse = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";
    transport.push(
        &sp_a,
        Box::new(move |req| {
            assert_eq!(req["type"], "stream-request");
            assert_eq!(req["method"], "daemon.subscribe");
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                open_sse.to_vec(),
            )
        }),
    );

    let stream_id = ctrl
        .stream_open(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.active_stream_count(), 1);

    let first = ctrl.stream_read(&stream_id).unwrap().unwrap();
    assert_eq!(first, open_sse);

    transport.push(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["method"], "message.send");
            StreamScript::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "message.send",
                "dispatch": "dispatched",
                "result": {
                    "commandId": "cmd-1",
                    "conversationId": "c.aaaaaaaaaaaaaaaaaaaaaaaaaa",
                    "messageId": "m-1"
                }
            }))
        }),
    );

    let ctrl_reader = Arc::clone(&ctrl);
    let stream_id_reader = stream_id.clone();
    let reader_handle = thread::spawn(move || ctrl_reader.stream_read(&stream_id_reader));

    let write_res = ctrl
        .invoke(
            &host_a,
            &generation,
            "message.send",
            json!({
                "to": ["agent:alice:node:worker"],
                "message": "concurrent",
                "summary": "concurrent",
                "idempotencyKey": "opkey_concurrent_1234567890"
            }),
        )
        .unwrap();
    assert_eq!(write_res["messageId"], "m-1");

    ctrl.suspend();
    assert_eq!(reader_handle.join().unwrap().unwrap(), None);
    assert_eq!(ctrl.active_stream_count(), 0);

    push_hello_reply(&transport, &sp_a, "u:owner-a", 1, true);
    transport.push(
        &sp_a,
        Box::new(move |req| {
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                open_sse.to_vec(),
            )
        }),
    );
    let stream_id_2 = ctrl
        .stream_open(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.active_stream_count(), 1);

    push_hello_reply(&transport, &sp_b, "u:owner-b", 3, true);
    let switched = ctrl.switch_host(&host_b).unwrap();
    assert!(
        matches!(switched, ShellState::Connected { ref target_host, .. } if target_host == &host_b)
    );
    assert_eq!(ctrl.active_stream_count(), 0);
    assert_eq!(ctrl.stream_read(&stream_id_2).unwrap(), None);
    assert!(transport.closed_streams() >= 2);
}

#[test]
fn stream_open_rejects_legacy_daemon_and_purges_revoked_binding() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp_a = server_pub(3);
    let (host_a, intro_a) = intro_json("u:owner-a", &sp_a, 7449);
    vault
        .store_bearer(&host_a, "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC")
        .unwrap();

    let ctrl = MobileController::open_in_dir(
        transport.clone(),
        vault.clone(),
        tmp.path(),
        MobileControllerConfig::default(),
    )
    .unwrap();
    ctrl.import_intro(&intro_a, Some("Legacy PC")).unwrap();

    push_hello_reply(&transport, &sp_a, "u:owner-a", 1, false);
    let state = ctrl.connect_host(&host_a).unwrap();
    let legacy_gen = match state {
        ShellState::Connected { descriptor, .. } => {
            assert!(descriptor.capabilities.is_empty());
            descriptor.generation
        }
        other => panic!("expected connected, got {other:?}"),
    };
    let dials_before = transport.dial_count();
    let legacy_err = ctrl
        .stream_open(&host_a, &legacy_gen, "daemon.subscribe", json!({}))
        .unwrap_err();
    assert_eq!(legacy_err.code, "METHOD_NOT_FOUND");
    assert_eq!(transport.dial_count(), dials_before);

    push_hello_reply(&transport, &sp_a, "u:owner-a", 2, true);
    let state2 = ctrl.connect_host(&host_a).unwrap();
    let stream_gen = match state2 {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };
    transport.push(
        &sp_a,
        Box::new(|req| {
            StreamScript::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": false,
                "dispatch": "not-dispatched",
                "code": "CALLER_NOT_AUTHORIZED",
                "message": "binding revoked",
                "data": {"reason": "binding-revoked"}
            }))
        }),
    );
    let rev_err = ctrl
        .stream_open(&host_a, &stream_gen, "daemon.subscribe", json!({}))
        .unwrap_err();
    assert!(rev_err.revoked);
    assert!(matches!(ctrl.shell_state(), ShellState::Unpaired { .. }));
    assert_eq!(vault.load_bearer(&host_a).unwrap(), None);
}

#[test]
fn suspend_during_stream_open_rejects_stale_stream_and_single_stream_per_generation_enforced() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp_a = server_pub(4);
    let (host_a, intro_a) = intro_json("u:owner-race", &sp_a, 7449);
    vault
        .store_bearer(&host_a, "DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD")
        .unwrap();

    let ctrl = Arc::new(
        MobileController::open_in_dir(
            transport.clone(),
            vault,
            tmp.path(),
            MobileControllerConfig::default(),
        )
        .unwrap(),
    );
    ctrl.import_intro(&intro_a, Some("Race PC")).unwrap();

    push_hello_reply(&transport, &sp_a, "u:owner-race", 1, true);
    let connected = ctrl.connect_host(&host_a).unwrap();
    let generation = match connected {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    let (tx_entered, rx_entered) = std::sync::mpsc::channel::<()>();
    let (tx_release, rx_release) = std::sync::mpsc::channel::<()>();
    let rx_release = Arc::new(Mutex::new(rx_release));
    let open_sse = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";

    push_hello_reply(&transport, &sp_a, "u:owner-race", 1, true);
    let rx_release_clone = Arc::clone(&rx_release);
    transport.push(
        &sp_a,
        Box::new(move |req| {
            let _ = tx_entered.send(());
            let _ = rx_release_clone.lock().unwrap().recv();
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                open_sse.to_vec(),
            )
        }),
    );

    let ctrl_open = Arc::clone(&ctrl);
    let host_open = host_a.clone();
    let gen_open = generation.clone();
    let opener = thread::spawn(move || {
        ctrl_open.stream_open(&host_open, &gen_open, "daemon.subscribe", json!({}))
    });

    rx_entered.recv().unwrap();
    let closed_before = transport.closed_streams();
    ctrl.suspend();
    let _ = tx_release.send(());
    let race_err = opener.join().unwrap().unwrap_err();
    assert_eq!(race_err.code, "STREAM_CANCELLED");
    assert_eq!(ctrl.active_stream_count(), 0);
    assert!(transport.closed_streams() > closed_before);

    push_hello_reply(&transport, &sp_a, "u:owner-race", 1, true);
    transport.push(
        &sp_a,
        Box::new(move |req| {
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                open_sse.to_vec(),
            )
        }),
    );
    let id1 = ctrl
        .stream_open(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.active_stream_count(), 1);

    push_hello_reply(&transport, &sp_a, "u:owner-race", 1, true);
    transport.push(
        &sp_a,
        Box::new(move |req| {
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                open_sse.to_vec(),
            )
        }),
    );
    let id2 = ctrl
        .stream_open(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_ne!(id1, id2);
    assert_eq!(ctrl.active_stream_count(), 1);
    assert_eq!(ctrl.stream_read(&id1).unwrap(), None);
    assert_eq!(ctrl.stream_read(&id2).unwrap().unwrap(), open_sse);
    ctrl.stream_close(&id2);
    assert_eq!(ctrl.active_stream_count(), 0);
}

#[test]
fn concurrent_stream_open_quota_is_bounded_without_blocking_writes() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp_a = server_pub(5);
    let (host_a, intro_a) = intro_json("u:owner-quota", &sp_a, 7449);
    vault
        .store_bearer(&host_a, "EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE")
        .unwrap();

    let ctrl = Arc::new(
        MobileController::open_in_dir(
            transport.clone(),
            vault,
            tmp.path(),
            MobileControllerConfig::default(),
        )
        .unwrap(),
    );
    ctrl.import_intro(&intro_a, Some("Quota PC")).unwrap();

    push_hello_reply(&transport, &sp_a, "u:owner-quota", 1, true);
    let generation = match ctrl.connect_host(&host_a).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    let (tx_in1, rx_in1) = std::sync::mpsc::channel::<()>();
    let (tx_rel1, rx_rel1) = std::sync::mpsc::channel::<()>();
    let rx_rel1 = Arc::new(Mutex::new(rx_rel1));
    let (tx_in2, rx_in2) = std::sync::mpsc::channel::<()>();
    let (tx_rel2, rx_rel2) = std::sync::mpsc::channel::<()>();
    let rx_rel2 = Arc::new(Mutex::new(rx_rel2));
    let open_sse = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";

    for (tx_in, rx_rel) in [(tx_in1, rx_rel1), (tx_in2, rx_rel2)] {
        push_hello_reply(&transport, &sp_a, "u:owner-quota", 1, true);
        transport.push(
            &sp_a,
            Box::new(move |req| {
                let _ = tx_in.send(());
                let _ = rx_rel.lock().unwrap().recv();
                StreamScript::JsonAndRaw(
                    json!({
                        "wire": WIRE_VERSION,
                        "type": "stream-open",
                        "requestId": req["requestId"],
                        "ok": true,
                        "method": "daemon.subscribe",
                        "dispatch": "dispatched",
                        "mediaType": "text/event-stream"
                    }),
                    open_sse.to_vec(),
                )
            }),
        );
    }

    let c1 = Arc::clone(&ctrl);
    let h1 = host_a.clone();
    let g1 = generation.clone();
    let t1 = thread::spawn(move || c1.stream_open(&h1, &g1, "daemon.subscribe", json!({})));
    rx_in1.recv().unwrap();

    let c2 = Arc::clone(&ctrl);
    let h2 = host_a.clone();
    let g2 = generation.clone();
    let t2 = thread::spawn(move || c2.stream_open(&h2, &g2, "daemon.subscribe", json!({})));
    rx_in2.recv().unwrap();

    let dials_before_third = transport.dial_count();
    let quota_err = ctrl
        .stream_open(&host_a, &generation, "daemon.subscribe", json!({}))
        .unwrap_err();
    assert_eq!(quota_err.code, "DAEMON_UNAVAILABLE");
    assert_eq!(transport.dial_count(), dials_before_third);

    transport.push(
        &sp_a,
        Box::new(|req| {
            assert_eq!(req["method"], "message.send");
            StreamScript::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "message.send",
                "dispatch": "dispatched",
                "result": {
                    "commandId": "cmd-quota",
                    "conversationId": "c.aaaaaaaaaaaaaaaaaaaaaaaaaa",
                    "messageId": "m-quota"
                }
            }))
        }),
    );
    let write_res = ctrl
        .invoke(
            &host_a,
            &generation,
            "message.send",
            json!({
                "to": ["agent:alice:node:worker"],
                "message": "unblocked",
                "summary": "unblocked",
                "idempotencyKey": "opkey_quota_write_1234567890"
            }),
        )
        .unwrap();
    assert_eq!(write_res["messageId"], "m-quota");

    let _ = tx_rel1.send(());
    let _ = tx_rel2.send(());
    let _ = t1.join().unwrap();
    let _ = t2.join().unwrap();
    assert!(ctrl.active_stream_count() <= 1);
    ctrl.suspend();
    assert_eq!(ctrl.active_stream_count(), 0);
}

fn push_stream_open_reply(transport: &ScriptedStreamTransport, sp: &str, sse: &'static [u8]) {
    transport.push(
        sp,
        Box::new(move |req| {
            assert_eq!(req["type"], "stream-request");
            StreamScript::JsonAndRaw(
                json!({
                    "wire": WIRE_VERSION,
                    "type": "stream-open",
                    "requestId": req["requestId"],
                    "ok": true,
                    "method": "daemon.subscribe",
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream"
                }),
                sse.to_vec(),
            )
        }),
    );
}

fn push_status_reply(transport: &ScriptedStreamTransport, sp: &str) {
    transport.push(
        sp,
        Box::new(|req| {
            assert_eq!(req["method"], "daemon.status");
            StreamScript::Json(json!({
                "wire": WIRE_VERSION,
                "type": "response",
                "requestId": req["requestId"],
                "ok": true,
                "method": "daemon.status",
                "dispatch": "dispatched",
                "result": {}
            }))
        }),
    );
}

#[test]
fn event_stream_and_rpc_reconnects_share_one_tunnel_client() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp = server_pub(9);
    let (host, intro) = intro_json("u:owner-s", &sp, 7460);
    vault
        .store_bearer(&host, "SSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSS")
        .unwrap();
    let mut config = MobileControllerConfig::default();
    config.session_timeouts.idle_reconnect_ms = 0;
    let ctrl = MobileController::open_in_dir(transport.clone(), vault, tmp.path(), config).unwrap();
    ctrl.import_intro(&intro, Some("PC S")).unwrap();

    push_hello_reply(&transport, &sp, "u:owner-s", 1, true);
    push_hello_reply(&transport, &sp, "u:owner-s", 1, true);
    let generation = match ctrl.connect_host(&host).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    let open_sse: &'static [u8] = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";
    push_hello_reply(&transport, &sp, "u:owner-s", 1, true);
    push_stream_open_reply(&transport, &sp, open_sse);
    let stream_id = ctrl
        .stream_open(&host, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.stream_read(&stream_id).unwrap().unwrap(), open_sse);

    for _ in 0..2 {
        push_hello_reply(&transport, &sp, "u:owner-s", 1, true);
        push_status_reply(&transport, &sp);
        ctrl.invoke(&host, &generation, "daemon.status", json!({}))
            .unwrap();
    }

    let history = b"event: history\ndata: {\"type\":\"history\",\"seq\":2}\n\n";
    transport.push_sse(&sp, history);
    assert_eq!(
        ctrl.stream_read(&stream_id).unwrap().as_deref(),
        Some(&history[..])
    );
    assert_eq!(transport.max_live_clients(), 1);

    ctrl.stream_close(&stream_id);
    push_hello_reply(&transport, &sp, "u:owner-s", 1, true);
    push_status_reply(&transport, &sp);
    ctrl.invoke(&host, &generation, "daemon.status", json!({}))
        .unwrap();
    assert_eq!(transport.max_live_clients(), 1);
}

#[test]
fn event_stream_reopens_on_one_client_after_transient_loss() {
    let tmp = TempDir::new().unwrap();
    let transport = ScriptedStreamTransport::default();
    let vault = InMemoryVault::default();
    let sp = server_pub(10);
    let (host, intro) = intro_json("u:owner-r", &sp, 7461);
    vault
        .store_bearer(&host, "RRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRR")
        .unwrap();
    let mut config = MobileControllerConfig::default();
    config.session_timeouts.idle_reconnect_ms = 0;
    let ctrl = MobileController::open_in_dir(transport.clone(), vault, tmp.path(), config).unwrap();
    ctrl.import_intro(&intro, Some("PC R")).unwrap();
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    let generation = match ctrl.connect_host(&host).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected, got {other:?}"),
    };

    let open_sse: &'static [u8] = b"event: reset\ndata: {\"type\":\"reset\",\"seq\":1,\"epoch\":\"e1\",\"phase\":\"serving\",\"reason\":\"open\"}\n\n";
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    push_stream_open_reply(&transport, &sp, open_sse);
    let first = ctrl
        .stream_open(&host, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.stream_read(&first).unwrap().unwrap(), open_sse);
    transport.fail_next_dials(1);
    let lost = ctrl
        .invoke(&host, &generation, "daemon.status", json!({}))
        .unwrap_err();
    assert_eq!(lost.code, "HOST_BRIDGE_TRANSPORT_ERROR");
    assert_eq!(ctrl.active_stream_count(), 0);
    assert_eq!(transport.live_clients(&sp), 0);

    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    let generation = match ctrl.connect_host(&host).unwrap() {
        ShellState::Connected { descriptor, .. } => descriptor.generation,
        other => panic!("expected connected after reconnect, got {other:?}"),
    };
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    push_stream_open_reply(&transport, &sp, open_sse);
    let second = ctrl
        .stream_open(&host, &generation, "daemon.subscribe", json!({}))
        .unwrap();
    assert_eq!(ctrl.stream_read(&second).unwrap().unwrap(), open_sse);
    push_hello_reply(&transport, &sp, "u:owner-r", 1, true);
    push_status_reply(&transport, &sp);
    ctrl.invoke(&host, &generation, "daemon.status", json!({}))
        .unwrap();
    let history = b"event: history\ndata: {\"type\":\"history\",\"seq\":2}\n\n";
    transport.push_sse(&sp, history);
    assert_eq!(
        ctrl.stream_read(&second).unwrap().as_deref(),
        Some(&history[..])
    );
    assert_eq!(transport.live_clients(&sp), 1);
    assert_eq!(transport.max_live_clients(), 1);
}
