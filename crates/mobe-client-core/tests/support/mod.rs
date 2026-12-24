//! Unified in-process scripted fake transport and declarative wire helpers.
//!
//! Supports both raw byte-level chunk scripting (partial reads, sticky frames,
//! timeouts, EOF) and per-request responder callbacks in one fake.

#![allow(dead_code)]

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use mobe_client_core::{
    compute_catalog_digest, compute_method_revision, IntroCarrier, MethodDescriptor, OpenParams,
    TransportError, TunnelClient, TunnelStream, TunnelTransport, WIRE_VERSION,
};
use serde_json::{json, Value};

#[derive(Debug, Clone)]
pub enum ReadAction {
    Bytes(Vec<u8>),
    Error(TransportError),
}

pub type Responder = Box<dyn Fn(Value) -> ReadAction + Send + Sync>;

#[derive(Debug, Default)]
pub struct StreamTranscript {
    pub written: Vec<u8>,
    pub closed: bool,
    pub unread_actions: usize,
    pub unread_bytes: usize,
    pub read_timeouts: Vec<u64>,
    pub write_timeouts: Vec<u64>,
}

#[derive(Clone)]
pub struct FakeStream {
    reads: Arc<Mutex<VecDeque<ReadAction>>>,
    responders: Arc<Mutex<VecDeque<Responder>>>,
    tx: Arc<Mutex<StreamTranscript>>,
}

impl FakeStream {
    pub fn from_actions(actions: Vec<ReadAction>) -> (Self, Arc<Mutex<StreamTranscript>>) {
        let unread_bytes = actions
            .iter()
            .map(|a| match a {
                ReadAction::Bytes(b) => b.len(),
                ReadAction::Error(_) => 0,
            })
            .sum();
        let tx = Arc::new(Mutex::new(StreamTranscript {
            unread_actions: actions.len(),
            unread_bytes,
            ..Default::default()
        }));
        (
            Self {
                reads: Arc::new(Mutex::new(VecDeque::from(actions))),
                responders: Arc::new(Mutex::new(VecDeque::new())),
                tx: Arc::clone(&tx),
            },
            tx,
        )
    }

    pub fn from_responders(responders: Vec<Responder>) -> (Self, Arc<Mutex<StreamTranscript>>) {
        let tx = Arc::new(Mutex::new(StreamTranscript::default()));
        (
            Self {
                reads: Arc::new(Mutex::new(VecDeque::new())),
                responders: Arc::new(Mutex::new(VecDeque::from(responders))),
                tx: Arc::clone(&tx),
            },
            tx,
        )
    }
    pub fn push_read_action(&self, action: ReadAction) {
        self.reads.lock().unwrap().push_back(action);
    }
}

impl TunnelStream for FakeStream {
    fn read(&mut self, buf: &mut [u8], timeout_ms: u64) -> Result<usize, TransportError> {
        self.tx.lock().unwrap().read_timeouts.push(timeout_ms);
        let mut q = self.reads.lock().unwrap();
        let Some(front) = q.front_mut() else {
            return Ok(0);
        };
        let res = match front {
            ReadAction::Bytes(b) if b.is_empty() => {
                q.pop_front();
                Ok(0)
            }
            ReadAction::Bytes(b) => {
                let n = buf.len().min(b.len());
                buf[..n].copy_from_slice(&b[..n]);
                b.drain(..n);
                if b.is_empty() {
                    q.pop_front();
                }
                Ok(n)
            }
            ReadAction::Error(_) => match q.pop_front().unwrap() {
                ReadAction::Error(e) => Err(e),
                ReadAction::Bytes(_) => unreachable!(),
            },
        };
        let mut tx = self.tx.lock().unwrap();
        tx.unread_actions = q.len();
        tx.unread_bytes = q
            .iter()
            .map(|a| match a {
                ReadAction::Bytes(b) => b.len(),
                ReadAction::Error(_) => 0,
            })
            .sum();
        res
    }

    fn write(&mut self, buf: &[u8], timeout_ms: u64) -> Result<usize, TransportError> {
        let mut tx = self.tx.lock().unwrap();
        tx.write_timeouts.push(timeout_ms);
        let start = tx.written.len();
        tx.written.extend_from_slice(buf);
        let (mut off, mut decoded) = (0, None);
        while off + 4 <= tx.written.len() {
            let len = u32::from_be_bytes(tx.written[off..off + 4].try_into().unwrap()) as usize;
            if off + 4 + len > tx.written.len() {
                break;
            }
            if off + 4 + len > start {
                decoded =
                    Some(serde_json::from_slice(&tx.written[off + 4..off + 4 + len]).unwrap());
            }
            off += 4 + len;
        }
        drop(tx);
        if let Some(req) = decoded {
            if let Some(cb) = self.responders.lock().unwrap().pop_front() {
                self.reads.lock().unwrap().push_back(cb(req));
            }
        }
        Ok(buf.len())
    }

    fn close_write(&mut self) -> Result<(), TransportError> {
        Ok(())
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.tx.lock().unwrap().closed = true;
        Ok(())
    }
}

#[derive(Clone, Default)]
pub struct FakeTransport {
    opens: Arc<Mutex<Vec<OpenParams>>>,
    streams: Arc<Mutex<VecDeque<FakeStream>>>,
}

impl FakeTransport {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn push(&self, s: FakeStream) {
        self.streams.lock().unwrap().push_back(s);
    }
    pub fn open_calls(&self) -> Vec<OpenParams> {
        self.opens.lock().unwrap().clone()
    }
}

#[derive(Clone)]
pub struct FakeClient(Arc<Mutex<VecDeque<FakeStream>>>);

impl TunnelClient for FakeClient {
    type Stream = FakeStream;
    fn dial(&self, _port: u16, _timeout_ms: u64) -> Result<Self::Stream, TransportError> {
        self.0
            .lock()
            .unwrap()
            .pop_front()
            .ok_or(TransportError::Closed)
    }
    fn close(&mut self) -> Result<(), TransportError> {
        Ok(())
    }
}

impl TunnelTransport for FakeTransport {
    type Client = FakeClient;
    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        self.opens.lock().unwrap().push(params.clone());
        Ok(FakeClient(Arc::clone(&self.streams)))
    }
}

pub fn encode_frame(payload: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(4 + payload.len());
    out.extend_from_slice(&(payload.len() as u32).to_be_bytes());
    out.extend_from_slice(payload);
    out
}

pub fn json_frame(v: Value) -> ReadAction {
    ReadAction::Bytes(encode_frame(v.to_string().as_bytes()))
}

pub fn on_hello(owner: &'static str, generation: u64) -> Responder {
    Box::new(move |req| {
        assert_eq!(req["type"], "hello");
        json_frame(hello_ok_json(
            req["requestId"].as_str().unwrap(),
            owner,
            generation,
            whitelist_methods(),
        ))
    })
}

pub fn on_ok(method: &'static str, result: Value) -> Responder {
    Box::new(move |req| {
        assert_eq!(req["method"], method);
        json_frame(
            json!({"wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"], "ok": true, "method": method, "dispatch": "dispatched", "result": result}),
        )
    })
}

pub fn on_err(
    method: Option<&'static str>,
    dispatch: &'static str,
    code: &'static str,
    data: Value,
) -> Responder {
    Box::new(move |req| {
        let mut obj = json!({"wire": WIRE_VERSION, "type": "response", "requestId": req["requestId"], "ok": false, "dispatch": dispatch, "code": code, "message": code, "data": data});
        if let Some(m) = method {
            obj["method"] = json!(m);
        }
        json_frame(obj)
    })
}

pub fn decode_frames(raw: &[u8]) -> Vec<Value> {
    let (mut off, mut out) = (0, Vec::new());
    while off < raw.len() {
        let len = u32::from_be_bytes(raw[off..off + 4].try_into().unwrap()) as usize;
        out.push(serde_json::from_slice(&raw[off + 4..off + 4 + len]).unwrap());
        off += 4 + len;
    }
    out
}

pub fn intro_a() -> IntroCarrier {
    IntroCarrier {
        target_host: "h.g6emb5da7ocvmy7ms74nhhexwz".into(),
        address: "tcINTROPLACEHOLDER".into(),
        server_public: "nodekey:0000000000000000000000000000000000000000000000000000000000000001"
            .into(),
        port: 7448,
    }
}

pub fn intro_b() -> IntroCarrier {
    IntroCarrier {
        target_host: "h.aaaaaaaaaaaaaaaaaaaaaaaaaa".into(),
        address: "tcSECONDHOSTPLACEHOLDER".into(),
        server_public: "nodekey:0000000000000000000000000000000000000000000000000000000000000002"
            .into(),
        port: 7449,
    }
}

pub fn whitelist_methods() -> Vec<MethodDescriptor> {
    let obj = json!({"type": "object", "properties": {}});
    let specs = [
        ("conversations.history", false, obj.clone(), obj.clone()),
        ("conversations.list", false, obj.clone(), obj.clone()),
        ("conversations.post", true, obj.clone(), obj.clone()),
        (
            "daemon.status",
            false,
            json!({"additionalProperties": false, "properties": {}, "type": "object"}),
            json!({"additionalProperties": false, "properties": {"phase": {"type": "string"}, "running": {"const": true}, "version": {"minLength": 1, "type": "string"}}, "required": ["running", "version", "phase"], "type": "object"}),
        ),
        ("message.send", true, obj.clone(), obj.clone()),
        ("message.send.key_lookup", false, obj.clone(), obj),
    ];
    specs
        .into_iter()
        .map(|(name, mutates, params_schema, result_schema)| {
            let mut m = MethodDescriptor {
                name: name.into(),
                callable: true,
                state: "available".into(),
                mutates,
                mode: None,
                revision: String::new(),
                params_schema,
                result_schema,
                confirmation: None,
                preview: None,
                preview_of: None,
                timeout_ms: None,
            };
            if matches!(m.name.as_str(), "message.send" | "conversations.post") {
                m.params_schema["properties"] = json!({"idempotencyKey": {"type": "string"}});
            }
            m.revision = compute_method_revision(&m).unwrap().0;
            m
        })
        .collect()
}

pub fn hello_ok_json(
    req_id: &str,
    owner: &str,
    generation: u64,
    methods: Vec<MethodDescriptor>,
) -> Value {
    let digest = compute_catalog_digest(&methods).unwrap();
    let writes: Vec<String> = methods
        .iter()
        .filter(|m| m.mutates)
        .map(|m| m.name.clone())
        .collect();
    json!({"wire": WIRE_VERSION, "type": "hello-ok", "requestId": req_id, "ok": true, "interfaceVersion": 1, "generation": generation, "ownerScope": owner, "daemonVersion": "0.5.5.4", "catalogDigest": digest, "methods": methods, "verifiedWrites": writes})
}
