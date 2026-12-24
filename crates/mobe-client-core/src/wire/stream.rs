//! Dedicated read-only server-stream connection for mobile SSE subscriptions.
//!
//! Opens an isolated tunnel client and stream, performs an independent `hello`
//! handshake negotiating `server-stream` and `method-metadata-v1` (the daemon's catalog, and so
//! its digest, depends on both; it must equal the session's), sends one `stream-request`, verifies
//! the `stream-open` confirmation, and yields raw SSE bytes without exposing
//! any write method on the active stream. Sticky trailing bytes captured right
//! after `stream-open` are drained first via `MobileEventStream::read_chunk`.

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::keys::{generate_request_id, is_valid_base64url_token, is_valid_sha256_digest};
use crate::pairing::IntroCarrier;
use crate::transport::{OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport};
use crate::wire::descriptor::{HelloOk, MethodDescriptor, ValidatedDescriptor};
use crate::wire::frame::{FramedStream, MAX_REQUEST_PARAMS_BYTES};
use crate::wire::rpc::FORBIDDEN_IDENTITY_FIELDS;
use crate::wire::session::SessionTimeouts;
use crate::wire::{
    parse_wire_error_object, DispatchState, CAPABILITY_METHOD_METADATA, CAPABILITY_SERVER_STREAM,
    INTERFACE_VERSION, WIRE_VERSION,
};
use crate::ClientError;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct StreamRequest {
    pub wire: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub request_id: String,
    pub method: String,
    pub revision: String,
    pub params: Value,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct StreamHelloReq<'a> {
    wire: &'static str,
    #[serde(rename = "type")]
    kind: &'static str,
    request_id: &'a str,
    interface_version: u32,
    target_host: &'a str,
    bearer: &'a str,
    capabilities: &'a [&'static str],
}

pub fn build_stream_request(
    request_id: String,
    method: &MethodDescriptor,
    params: Value,
) -> Result<StreamRequest, ClientError> {
    if method.mutates || !method.is_server_stream() || !method.callable {
        return Err(ClientError::InvalidRequest(
            "expected callable read-only server-stream method".into(),
        ));
    }
    if !request_id
        .strip_prefix("r_")
        .is_some_and(|s| is_valid_base64url_token(s, 22, 22))
    {
        return Err(ClientError::InvalidRequest("invalid requestId".into()));
    }
    if !is_valid_sha256_digest(&method.revision) {
        return Err(ClientError::InvalidRequest("invalid method revision".into()));
    }
    let obj = params
        .as_object()
        .ok_or_else(|| ClientError::InvalidRequest("params must be object".into()))?;
    for &field in FORBIDDEN_IDENTITY_FIELDS {
        if obj.contains_key(field) {
            return Err(ClientError::ForbiddenIdentityField(field.into()));
        }
    }
    let len = serde_json::to_vec(&params)
        .map_err(|e| ClientError::InvalidRequest(e.to_string()))?
        .len();
    if len > MAX_REQUEST_PARAMS_BYTES {
        return Err(ClientError::ParamsTooLarge {
            actual: len,
            limit: MAX_REQUEST_PARAMS_BYTES,
        });
    }
    Ok(StreamRequest {
        wire: WIRE_VERSION.into(),
        kind: "stream-request".into(),
        request_id,
        method: method.name.clone(),
        revision: method.revision.clone(),
        params,
    })
}

pub fn parse_stream_open_response(
    raw_json: &str,
    expected_request_id: &str,
    expected_method: &str,
) -> Result<(), ClientError> {
    let val: Value =
        serde_json::from_str(raw_json).map_err(|e| ClientError::InvalidResponse(e.to_string()))?;
    let obj = val
        .as_object()
        .ok_or_else(|| ClientError::InvalidResponse("stream response must be object".into()))?;
    let method_ok = obj
        .get("method")
        .and_then(Value::as_str)
        .is_none_or(|m| m == expected_method);
    if obj.get("wire").and_then(Value::as_str) != Some(WIRE_VERSION)
        || obj.get("requestId").and_then(Value::as_str) != Some(expected_request_id)
        || !method_ok
    {
        return Err(ClientError::InvalidResponse(
            "stream response header mismatch".into(),
        ));
    }
    let ok = obj
        .get("ok")
        .and_then(Value::as_bool)
        .ok_or_else(|| ClientError::InvalidResponse("missing ok".into()))?;
    let dispatch: DispatchState = obj
        .get("dispatch")
        .cloned()
        .ok_or_else(|| ClientError::InvalidResponse("missing dispatch".into()))
        .and_then(|v| {
            serde_json::from_value(v).map_err(|e| ClientError::InvalidResponse(e.to_string()))
        })?;
    if !ok {
        return Err(ClientError::Wire(
            parse_wire_error_object(obj).map_err(ClientError::InvalidResponse)?,
        ));
    }
    if obj.get("type").and_then(Value::as_str) != Some("stream-open")
        || dispatch != DispatchState::Dispatched
        || obj.get("mediaType").and_then(Value::as_str) != Some("text/event-stream")
    {
        return Err(ClientError::InvalidResponse(
            "invalid stream-open confirmation".into(),
        ));
    }
    Ok(())
}

pub struct MobileEventStream<C: TunnelClient, S: TunnelStream> {
    client: C,
    stream: S,
    buffered: Vec<u8>,
    descriptor: ValidatedDescriptor,
    closed: bool,
}

impl<C: TunnelClient, S: TunnelStream> fmt::Debug for MobileEventStream<C, S> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("MobileEventStream")
            .field("owner_scope", &self.descriptor.owner_scope())
            .field("generation", &self.descriptor.generation())
            .field("closed", &self.closed)
            .finish()
    }
}

impl<C: TunnelClient, S: TunnelStream> MobileEventStream<C, S> {
    pub fn descriptor(&self) -> &ValidatedDescriptor {
        &self.descriptor
    }

    pub fn read_chunk(&mut self, buf: &mut [u8], timeout_ms: u64) -> Result<usize, ClientError> {
        if self.closed || buf.is_empty() {
            return Ok(0);
        }
        if !self.buffered.is_empty() {
            let count = buf.len().min(self.buffered.len());
            buf[..count].copy_from_slice(&self.buffered[..count]);
            self.buffered.drain(..count);
            return Ok(count);
        }
        match self.stream.read(buf, timeout_ms) {
            Ok(0) => {
                self.close();
                Ok(0)
            }
            Ok(n) => Ok(n),
            Err(TransportError::Closed) => {
                self.close();
                Ok(0)
            }
            Err(err) => Err(ClientError::Transport(err)),
        }
    }

    pub fn close(&mut self) {
        if self.closed {
            return;
        }
        self.closed = true;
        self.buffered.clear();
        let _ = self.stream.close();
        let _ = self.client.close();
    }
}

impl<C: TunnelClient, S: TunnelStream> Drop for MobileEventStream<C, S> {
    fn drop(&mut self) {
        self.close();
    }
}

#[allow(clippy::too_many_arguments)]
pub fn open_event_stream<T: TunnelTransport>(
    transport: &T,
    intro: &IntroCarrier,
    master_private: &[u8; 32],
    bearer: &str,
    timeouts: SessionTimeouts,
    method: &str,
    params: Value,
    expected_owner_scope: Option<&str>,
    expected_catalog_digest: Option<&str>,
    expected_generation: Option<u64>,
) -> Result<MobileEventStream<T::Client, <T::Client as TunnelClient>::Stream>, ClientError> {
    let mut client = transport.open(&OpenParams {
        address: intro.address.clone(),
        master_private: *master_private,
        expected_server_public: intro.server_public.clone(),
        timeout_ms: timeouts.open_ms,
    })?;
    let stream = client.dial(intro.port, timeouts.dial_ms).inspect_err(|_| {
        let _ = client.close();
    })?;
    let mut framed = FramedStream::new(stream);
    let open_res = (|| -> Result<ValidatedDescriptor, ClientError> {
        let hello_id = generate_request_id('h')?;
        let hello_req = StreamHelloReq {
            wire: WIRE_VERSION,
            kind: "hello",
            request_id: &hello_id,
            interface_version: INTERFACE_VERSION,
            target_host: &intro.target_host,
            bearer,
            capabilities: &[CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA],
        };
        let hello_bytes = serde_json::to_vec(&hello_req)
            .map_err(|e| ClientError::InvalidRequest(e.to_string()))?;
        framed.write_frame(&hello_bytes, timeouts.handshake_ms)?;
        let raw_hello = framed.read_frame(timeouts.handshake_ms)?;
        let descriptor = parse_stream_hello_response(&raw_hello, &hello_id)?;
        if !descriptor.supports_server_stream() || !descriptor.is_streamable(method) {
            return Err(ClientError::MethodNotFound(method.into()));
        }
        if let Some(expected_owner) = expected_owner_scope {
            if descriptor.owner_scope() != expected_owner {
                return Err(ClientError::InvalidResponse(
                    "stream ownerScope mismatch".into(),
                ));
            }
        }
        if let Some(expected_digest) = expected_catalog_digest {
            if descriptor.catalog_digest() != expected_digest {
                return Err(ClientError::CatalogDigestMismatch {
                    expected: expected_digest.to_string(),
                    actual: descriptor.catalog_digest().to_string(),
                });
            }
        }
        if let Some(expected_gen) = expected_generation {
            if descriptor.generation() != expected_gen {
                return Err(ClientError::InvalidResponse(
                    "stream generation mismatch".into(),
                ));
            }
        }
        let method_desc = descriptor
            .method(method)
            .ok_or_else(|| ClientError::MethodNotFound(method.into()))?;
        let req = build_stream_request(generate_request_id('r')?, method_desc, params)?;
        let req_bytes =
            serde_json::to_vec(&req).map_err(|e| ClientError::InvalidRequest(e.to_string()))?;
        framed.write_frame(&req_bytes, timeouts.request_ms)?;
        let raw_open = framed.read_frame(timeouts.request_ms)?;
        parse_stream_open_response(&raw_open, &req.request_id, method)?;
        Ok(descriptor)
    })();

    match open_res {
        Ok(descriptor) => {
            let (raw_stream, buffered) = framed.into_inner();
            Ok(MobileEventStream {
                client,
                stream: raw_stream,
                buffered,
                descriptor,
                closed: false,
            })
        }
        Err(err) => {
            let _ = framed.close();
            let _ = client.close();
            Err(err)
        }
    }
}

fn parse_stream_hello_response(
    raw: &str,
    expected_id: &str,
) -> Result<ValidatedDescriptor, ClientError> {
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
