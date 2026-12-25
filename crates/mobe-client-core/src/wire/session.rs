//! Authenticated mobile RPC session lifecycle, write recovery, and history sync.
//!
//! Coordinates tunnel open/dial, `hello`/`hello-ok` handshake, descriptor
//! validation, serial one-request-per-stream RPC execution, pre-send write
//! ledger persistence, reconnect reconciliation (`message.send.key_lookup`),
//! incremental history cursor sync, and cross-host isolation.

use std::collections::BTreeSet;
use std::fmt;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{json, Value};

use crate::keys::{canonical_json, generate_operation_key, generate_request_id, sha256_hex};
use crate::pairing::IntroCarrier;
use crate::store::{
    CursorKey, CursorStore, HistoryMessage, LedgerKey, SettlementReceipt, StoreBackend, WriteLedger,
};
use crate::transport::{OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport};
use crate::wire::descriptor::{HelloOk, MethodDescriptor, ValidatedDescriptor};
use crate::wire::frame::FramedStream;
use crate::wire::rpc::{
    build_read_request_with_metadata, build_write_request_with_metadata, parse_rpc_response,
};
use crate::wire::{
    parse_wire_error_object, DispatchState, WireError, CAPABILITY_METHOD_METADATA,
    CAPABILITY_OWNER_NAME, CAPABILITY_SERVER_STREAM, DEFAULT_HANDSHAKE_TIMEOUT_MS,
    DEFAULT_REQUEST_TIMEOUT_MS, INTERFACE_VERSION, WIRE_VERSION,
};
use crate::ClientError;

/// Default idle reconnect threshold below the 60 s PC idle close timeout (45 s).
pub const DEFAULT_IDLE_RECONNECT_MS: u64 = 45_000;

/// Millisecond timeouts for session open, dial, handshake, RPC, and idle reconnect.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SessionTimeouts {
    pub open_ms: u64,
    pub dial_ms: u64,
    pub handshake_ms: u64,
    pub request_ms: u64,
    pub idle_reconnect_ms: u64,
}

impl Default for SessionTimeouts {
    fn default() -> Self {
        Self {
            open_ms: 15_000,
            dial_ms: 15_000,
            handshake_ms: DEFAULT_HANDSHAKE_TIMEOUT_MS,
            request_ms: DEFAULT_REQUEST_TIMEOUT_MS,
            idle_reconnect_ms: DEFAULT_IDLE_RECONNECT_MS,
        }
    }
}

/// Result of a write RPC after pre-send ledger persistence.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WriteOutcome {
    Settled { key: LedgerKey, result: Value },
    Unknown { key: LedgerKey, reason: String },
}

/// Summary of reconnecting and reconciling `unknown` writes for one host.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ReconcileReport {
    pub settled: Vec<LedgerKey>,
    pub still_unknown: Vec<LedgerKey>,
    pub skipped_unsupported: Vec<LedgerKey>,
}

/// Outcome of an incremental history fetch with cursor persistence.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HistorySyncResult {
    pub added_count: usize,
    pub reset_due_to_bad_cursor: bool,
    pub cursor: Option<String>,
}

struct ActiveConn<C: TunnelClient, S: TunnelStream> {
    target_host: String,
    client: C,
    stream: FramedStream<S>,
    descriptor: ValidatedDescriptor,
    last_io: Instant,
}

/// Stateful authenticated session to a single active `targetHost`.
pub struct MobileSession<T: TunnelTransport> {
    transport: T,
    intro: IntroCarrier,
    master_private: [u8; 32],
    bearer: String,
    timeouts: SessionTimeouts,
    clock: Box<dyn Fn() -> Instant + Send + Sync>,
    runtime_disabled_methods: Option<(String, BTreeSet<String>)>,
    active: Option<ActiveConn<T::Client, <T::Client as TunnelClient>::Stream>>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct HelloReq<'a> {
    wire: &'static str,
    #[serde(rename = "type")]
    kind: &'static str,
    request_id: &'a str,
    interface_version: u32,
    target_host: &'a str,
    bearer: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    capabilities: Option<&'a [&'static str]>,
}

impl<T: TunnelTransport> fmt::Debug for MobileSession<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "MobileSession(host={}, connected={})",
            self.intro.target_host,
            self.active.is_some()
        )
    }
}

impl<T: TunnelTransport> MobileSession<T> {
    pub fn new(
        transport: T,
        intro: IntroCarrier,
        master_private: [u8; 32],
        bearer: String,
        timeouts: SessionTimeouts,
    ) -> Self {
        Self {
            transport,
            intro,
            master_private,
            bearer,
            timeouts,
            clock: Box::new(Instant::now),
            runtime_disabled_methods: None,
            active: None,
        }
    }

    /// Override the monotonic clock used for idle-stream reconnect detection.
    pub fn with_clock(mut self, clock: impl Fn() -> Instant + Send + Sync + 'static) -> Self {
        self.clock = Box::new(clock);
        self
    }

    pub fn target_host(&self) -> &str {
        &self.intro.target_host
    }

    pub fn descriptor(&self) -> Option<&ValidatedDescriptor> {
        self.active.as_ref().map(|c| &c.descriptor)
    }

    pub fn switch_host(&mut self, intro: IntroCarrier, bearer: String) {
        self.disconnect();
        self.runtime_disabled_methods = None;
        self.intro = intro;
        self.bearer = bearer;
    }

    /// Open a tunnel stream, complete `hello`/`hello-ok`, and validate descriptor.
    pub fn connect(&mut self) -> Result<&ValidatedDescriptor, ClientError> {
        self.disconnect();
        let capabilities: Option<&[&str]> = Some(&[
            CAPABILITY_SERVER_STREAM,
            CAPABILITY_METHOD_METADATA,
            CAPABILITY_OWNER_NAME,
        ]);
        match self.connect_with_capabilities(capabilities) {
            Ok(()) => Ok(&self.active.as_ref().unwrap().descriptor),
            Err(ClientError::Wire(ref err))
                if err.code == "INVALID_ARGUMENT"
                    && err.dispatch == DispatchState::NotDispatched
                    && err.data.is_none()
                    && err.message.to_ascii_lowercase().contains("hello") =>
            {
                self.connect_with_capabilities(None)?;
                Ok(&self.active.as_ref().unwrap().descriptor)
            }
            Err(err) => Err(err),
        }
    }

    fn connect_with_capabilities(
        &mut self,
        capabilities: Option<&[&'static str]>,
    ) -> Result<(), ClientError> {
        let mut client = self.transport.open(&OpenParams {
            address: self.intro.address.clone(),
            master_private: self.master_private,
            expected_server_public: self.intro.server_public.clone(),
            timeout_ms: self.timeouts.open_ms,
        })?;
        let stream = client
            .dial(self.intro.port, self.timeouts.dial_ms)
            .inspect_err(|_| {
                let _ = client.close();
            })?;
        let mut framed = FramedStream::new(stream);
        let res = (|| -> Result<ValidatedDescriptor, ClientError> {
            let id = generate_request_id('h')?;
            let req = HelloReq {
                wire: WIRE_VERSION,
                kind: "hello",
                request_id: &id,
                interface_version: INTERFACE_VERSION,
                target_host: &self.intro.target_host,
                bearer: &self.bearer,
                capabilities,
            };
            let bytes =
                serde_json::to_vec(&req).map_err(|e| ClientError::InvalidRequest(e.to_string()))?;
            framed.write_frame(&bytes, self.timeouts.handshake_ms)?;
            let raw = framed.read_frame(self.timeouts.handshake_ms)?;
            parse_hello_response(&raw, &id)
        })();
        match res {
            Ok(mut descriptor) => {
                match &self.runtime_disabled_methods {
                    Some((digest, methods)) if digest == descriptor.catalog_digest() => {
                        for method in methods {
                            descriptor.disable_method(method);
                        }
                    }
                    _ => {
                        self.runtime_disabled_methods = None;
                    }
                }
                let now = (self.clock)();
                self.active = Some(ActiveConn {
                    target_host: self.intro.target_host.clone(),
                    client,
                    stream: framed,
                    descriptor,
                    last_io: now,
                });
                Ok(())
            }
            Err(err) => {
                let _ = framed.close();
                let _ = client.close();
                Err(err)
            }
        }
    }

    pub fn disconnect(&mut self) {
        if let Some(mut c) = self.active.take() {
            let _ = c.stream.close();
            let _ = c.client.close();
        }
    }

    /// Execute a read-only RPC method over the active session (connecting on demand).
    pub fn call_read(&mut self, method: &str, params: Value) -> Result<Value, ClientError> {
        self.ensure_connected()?;
        let (desc, metadata_negotiated) = {
            let descriptor = &self.active.as_ref().unwrap().descriptor;
            if descriptor.is_method_disabled(method) {
                return Err(ClientError::MethodDisabled(method.into()));
            }
            let desc = descriptor
                .method(method)
                .cloned()
                .filter(|m| !m.mutates && m.is_unary() && m.callable)
                .ok_or_else(|| ClientError::MethodNotFound(method.into()))?;
            (
                desc,
                descriptor
                    .capabilities()
                    .contains(CAPABILITY_METHOD_METADATA),
            )
        };
        let request_ms = request_timeout_ms(&desc, self.timeouts.request_ms);
        let req = build_read_request_with_metadata(
            generate_request_id('r')?,
            &desc,
            params,
            metadata_negotiated,
        )?;
        let raw = self.send_and_recv(&req, request_ms)?;
        match parse_rpc_response(&raw, &req.request_id, method) {
            Ok(val) => Ok(val),
            Err(ClientError::Wire(w)) => {
                if w.is_method_revision_mismatch() {
                    self.remember_disabled_method(method);
                }
                if should_disconnect_on_wire_error(&w) {
                    self.disconnect();
                }
                Err(ClientError::Wire(w))
            }
            Err(err) => {
                self.disconnect();
                Err(err)
            }
        }
    }

    /// Persist a `pending` ledger entry before transmitting a write RPC.
    pub fn call_write<B: StoreBackend>(
        &mut self,
        ledger: &mut WriteLedger<B>,
        method: &str,
        resource: &str,
        params: Value,
        operation_key: &str,
        now_ms: i64,
    ) -> Result<WriteOutcome, ClientError> {
        self.call_write_inner(
            ledger,
            method,
            resource,
            params,
            Some(operation_key),
            now_ms,
        )
    }

    /// Prepare the operation key from the catalog active after any reconnect.
    pub fn call_write_with_catalog_key<B: StoreBackend>(
        &mut self,
        ledger: &mut WriteLedger<B>,
        method: &str,
        resource: &str,
        params: Value,
        now_ms: i64,
    ) -> Result<WriteOutcome, ClientError> {
        self.call_write_inner(ledger, method, resource, params, None, now_ms)
    }

    fn call_write_inner<B: StoreBackend>(
        &mut self,
        ledger: &mut WriteLedger<B>,
        method: &str,
        resource: &str,
        mut params: Value,
        operation_key: Option<&str>,
        now_ms: i64,
    ) -> Result<WriteOutcome, ClientError> {
        self.ensure_connected()?;
        let (owner, generation, desc, writable, metadata_negotiated) = {
            let d = &self.active.as_ref().unwrap().descriptor;
            let m = d
                .method(method)
                .cloned()
                .ok_or_else(|| ClientError::MethodNotFound(method.into()))?;
            (
                d.owner_scope().to_string(),
                d.generation(),
                m,
                d.is_writable(method),
                d.capabilities().contains(CAPABILITY_METHOD_METADATA),
            )
        };
        if !desc.mutates {
            return Err(ClientError::InvalidRequest("expected write method".into()));
        }
        if self
            .active
            .as_ref()
            .unwrap()
            .descriptor
            .is_method_disabled(method)
        {
            return Err(ClientError::MethodDisabled(method.into()));
        }
        if !writable {
            return Err(ClientError::WriteMethodDisabled(method.into()));
        }
        let operation_key = prepare_write_operation_key(&desc, &mut params, operation_key)?;
        let request_ms = request_timeout_ms(&desc, self.timeouts.request_ms);
        let req = build_write_request_with_metadata(
            generate_request_id('r')?,
            &desc,
            params.clone(),
            operation_key.clone(),
            metadata_negotiated,
        )?;
        let digest = format!("sha256:{}", sha256_hex(canonical_json(&params)?.as_bytes()));
        let key = LedgerKey {
            owner_scope: owner,
            target_host: self.intro.target_host.clone(),
            method: method.into(),
            resource: resource.into(),
            operation_key: operation_key.into(),
        };
        ledger.record_pending(key.clone(), generation, digest, now_ms)?;

        let raw = match self.send_and_recv(&req, request_ms) {
            Ok(raw) => raw,
            Err(err) => {
                return Ok(unknown_outcome(ledger, key, err.to_string(), now_ms));
            }
        };
        match parse_rpc_response(&raw, &req.request_id, method) {
            Ok(result) => match ledger.mark_settled(&key, extract_receipt(&result), now_ms) {
                Ok(()) => Ok(WriteOutcome::Settled { key, result }),
                Err(err) => Ok(unknown_outcome(ledger, key, err.to_string(), now_ms)),
            },
            Err(ClientError::Wire(w)) => {
                if w.is_method_revision_mismatch() {
                    self.remember_disabled_method(method);
                }
                if should_disconnect_on_wire_error(&w) {
                    self.disconnect();
                }
                match w.dispatch {
                    DispatchState::Unknown => {
                        Ok(unknown_outcome(ledger, key, w.to_string(), now_ms))
                    }
                    DispatchState::NotDispatched => {
                        ledger.remove_not_dispatched(&key)?;
                        Err(ClientError::Wire(w))
                    }
                    DispatchState::Dispatched => match ledger.mark_settled(&key, None, now_ms) {
                        Ok(()) => Err(ClientError::Wire(w)),
                        Err(err) => Ok(unknown_outcome(ledger, key, err.to_string(), now_ms)),
                    },
                }
            }
            Err(err) => {
                self.disconnect();
                Ok(unknown_outcome(ledger, key, err.to_string(), now_ms))
            }
        }
    }

    /// Reconcile `unknown` writes strictly scoped to `(ownerScope, targetHost)`.
    pub fn reconcile_unknown_writes<B: StoreBackend>(
        &mut self,
        ledger: &mut WriteLedger<B>,
        now_ms: i64,
    ) -> Result<ReconcileReport, ClientError> {
        self.ensure_connected()?;
        let owner = self
            .active
            .as_ref()
            .unwrap()
            .descriptor
            .owner_scope()
            .to_string();
        let mut report = ReconcileReport::default();
        for entry in ledger.unknown_for_host(&owner, &self.intro.target_host) {
            if entry.key.method != "message.send" {
                report.skipped_unsupported.push(entry.key);
                continue;
            }
            let res = self.call_read(
                "message.send.key_lookup",
                json!({"operationKey": entry.key.operation_key}),
            )?;
            match res.get("status").and_then(Value::as_str) {
                Some("accepted") => {
                    ledger.mark_settled(&entry.key, extract_receipt(&res), now_ms)?;
                    report.settled.push(entry.key);
                }
                Some("unknown")
                    if matches!(
                        res.get("reason").and_then(Value::as_str),
                        Some("not-found" | "invalid-record" | "unavailable")
                    ) =>
                {
                    report.still_unknown.push(entry.key);
                }
                _ => {
                    return Err(ClientError::InvalidResponse(
                        "invalid key_lookup status".into(),
                    ))
                }
            }
        }
        Ok(report)
    }

    /// Fetch conversation history incrementally using persisted `after` cursor,
    /// deduplicating by `messageId` and resetting to `tail` on `bad-cursor`.
    pub fn sync_history<B: StoreBackend>(
        &mut self,
        cursors: &mut CursorStore<B>,
        resource: &str,
        existing: &mut Vec<HistoryMessage>,
        now_ms: i64,
    ) -> Result<HistorySyncResult, ClientError> {
        self.ensure_connected()?;
        let (owner, generation) = {
            let d = &self.active.as_ref().unwrap().descriptor;
            (d.owner_scope().to_string(), d.generation())
        };
        let key = CursorKey::history(owner, self.intro.target_host.clone(), resource);
        let mut reset_due_to_bad_cursor = false;
        let mut used_tail = false;
        let tail = json!({"conversationId": resource, "mode": "tail"});
        let res = match cursors.get(&key).map(|e| e.cursor.clone()) {
            Some(c) => match self.call_read(
                "conversations.history",
                json!({"conversationId": resource, "mode": "after", "cursor": c}),
            ) {
                Ok(v) => v,
                Err(ClientError::Wire(ref w)) if is_invalid_history_cursor(w) => {
                    cursors.reset(&key)?;
                    reset_due_to_bad_cursor = true;
                    used_tail = true;
                    self.call_read("conversations.history", tail)?
                }
                Err(e) => return Err(e),
            },
            None => {
                used_tail = true;
                self.call_read("conversations.history", tail)?
            }
        };
        let items = res
            .get("entries")
            .and_then(Value::as_array)
            .ok_or_else(|| ClientError::InvalidResponse("missing entries".into()))?;
        let incoming: Result<Vec<HistoryMessage>, ClientError> = items
            .iter()
            .map(|it| {
                let id = it
                    .get("messageId")
                    .and_then(Value::as_str)
                    .ok_or_else(|| ClientError::InvalidResponse("missing messageId".into()))?;
                Ok(HistoryMessage {
                    message_id: id.into(),
                    payload: it.clone(),
                })
            })
            .collect();
        let next_cursor = res.as_object().and_then(|o| {
            if used_tail {
                non_empty_str(o, "headCursor")
            } else {
                non_empty_str(o, "nextCursor").or_else(|| non_empty_str(o, "headCursor"))
            }
        });
        let added_count = cursors.dedup_merge_and_advance(
            key.clone(),
            existing,
            incoming?,
            next_cursor,
            generation,
            now_ms,
        )?;
        let effective_cursor = cursors.get(&key).map(|e| e.cursor.clone());
        Ok(HistorySyncResult {
            added_count,
            reset_due_to_bad_cursor,
            cursor: effective_cursor,
        })
    }

    fn remember_disabled_method(&mut self, method: &str) {
        let Some(connection) = self.active.as_mut() else {
            return;
        };
        let affected = connection.descriptor.disable_method(method);
        let digest = connection.descriptor.catalog_digest().to_string();
        match &mut self.runtime_disabled_methods {
            Some((saved, set)) if saved == &digest => set.extend(affected),
            slot => {
                *slot = Some((digest, affected.into_iter().collect()));
            }
        }
    }

    fn ensure_connected(&mut self) -> Result<(), ClientError> {
        let now = (self.clock)();
        let idle_limit = Duration::from_millis(self.timeouts.idle_reconnect_ms);
        let stale = self.active.as_ref().is_some_and(|c| {
            c.target_host != self.intro.target_host
                || now.saturating_duration_since(c.last_io) >= idle_limit
        });
        if self.active.is_none() || stale {
            let _ = self.connect()?;
        }
        Ok(())
    }

    fn send_and_recv<P: Serialize>(&mut self, payload: &P, ms: u64) -> Result<String, ClientError> {
        let bytes =
            serde_json::to_vec(payload).map_err(|e| ClientError::InvalidRequest(e.to_string()))?;
        let conn = self
            .active
            .as_mut()
            .ok_or(ClientError::Transport(TransportError::Closed))?;
        let res = conn
            .stream
            .write_frame(&bytes, ms)
            .and_then(|()| conn.stream.read_frame(ms));
        match res {
            Ok(raw) => {
                if let Some(c) = self.active.as_mut() {
                    c.last_io = (self.clock)();
                }
                Ok(raw)
            }
            Err(err) => {
                self.disconnect();
                Err(err)
            }
        }
    }
}

/// The outcome of a write that was sent. A ledger that cannot be saved must not turn it into an
/// error, because errors here are reported to the page as "not sent".
fn unknown_outcome<B: StoreBackend>(
    ledger: &mut WriteLedger<B>,
    key: LedgerKey,
    reason: String,
    now_ms: i64,
) -> WriteOutcome {
    let reason = match ledger.mark_unknown(&key, now_ms) {
        Ok(()) => reason,
        Err(err) => format!("{reason}; {err}"),
    };
    WriteOutcome::Unknown { key, reason }
}

fn prepare_write_operation_key(
    method: &MethodDescriptor,
    params: &mut Value,
    requested: Option<&str>,
) -> Result<String, ClientError> {
    let declared = method.declares_idempotency_key();
    if let Some(requested) = requested {
        return Ok(requested.to_string());
    }
    let supplied = declared
        .then(|| {
            params
                .get("idempotencyKey")
                .and_then(Value::as_str)
                .filter(|key| !key.is_empty())
        })
        .flatten();
    let operation_key = match supplied {
        Some(key) => key.to_string(),
        None => generate_operation_key()?,
    };
    let business_key = params.get("idempotencyKey").and_then(Value::as_str);
    if declared && business_key != Some(operation_key.as_str()) {
        if let Some(object) = params.as_object_mut() {
            object.insert(
                "idempotencyKey".into(),
                Value::String(operation_key.clone()),
            );
        }
    }
    Ok(operation_key)
}

fn request_timeout_ms(method: &MethodDescriptor, default_ms: u64) -> u64 {
    const TRANSPORT_MARGIN_MS: u64 = 10_000;
    const MAX_REQUEST_TIMEOUT_MS: u64 = 130_000;
    method.timeout_ms.map_or(default_ms, |server_ms| {
        server_ms
            .saturating_add(TRANSPORT_MARGIN_MS)
            .min(MAX_REQUEST_TIMEOUT_MS)
    })
}

fn should_disconnect_on_wire_error(w: &WireError) -> bool {
    w.dispatch == DispatchState::Unknown
        || matches!(
            w.code.as_str(),
            "IPC_TIMEOUT" | "INVALID_RESPONSE" | "DAEMON_ERROR" | "RATE_LIMITED"
        )
}

fn is_invalid_history_cursor(w: &WireError) -> bool {
    w.code == "INVALID_ARGUMENT" && w.dispatch != DispatchState::Unknown
}

fn non_empty_str(o: &serde_json::Map<String, Value>, key: &str) -> Option<String> {
    o.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

fn parse_hello_response(raw: &str, expected_id: &str) -> Result<ValidatedDescriptor, ClientError> {
    let val: Value =
        serde_json::from_str(raw).map_err(|e| ClientError::InvalidResponse(e.to_string()))?;
    let obj = val
        .as_object()
        .ok_or_else(|| ClientError::InvalidResponse("hello not object".into()))?;
    if obj.get("ok").and_then(Value::as_bool) == Some(false) {
        return Err(ClientError::Wire(
            parse_wire_error_object(obj).map_err(ClientError::InvalidResponse)?,
        ));
    }
    let hello_ok: HelloOk =
        serde_json::from_value(val).map_err(|e| ClientError::InvalidResponse(e.to_string()))?;
    ValidatedDescriptor::validate(hello_ok, expected_id)
}

fn extract_receipt(res: &Value) -> Option<SettlementReceipt> {
    let o = res.as_object()?;
    let r = SettlementReceipt {
        command_id: o.get("commandId").and_then(Value::as_str).map(Into::into),
        conversation_id: o
            .get("conversationId")
            .and_then(Value::as_str)
            .map(Into::into),
        message_id: o.get("messageId").and_then(Value::as_str).map(Into::into),
    };
    (r.command_id.is_some() || r.conversation_id.is_some() || r.message_id.is_some()).then_some(r)
}
