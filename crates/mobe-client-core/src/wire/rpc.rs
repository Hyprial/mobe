//! RPC request and response envelope encoding and validation (spec section 4.3).
//!
//! Read requests omit `operationKey`; write requests require `revision` and an
//! envelope `operationKey`. A business `idempotencyKey` is matched only when
//! declared by the method schema. Without negotiated method metadata,
//! self-declared identity fields are rejected locally; params are capped at
//! 1 MiB and results at 8 MiB.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::keys::{is_valid_base64url_token, is_valid_sha256_digest};
use crate::wire::descriptor::MethodDescriptor;
use crate::wire::frame::{MAX_REQUEST_PARAMS_BYTES, MAX_RESPONSE_RESULT_BYTES};
use crate::wire::{parse_wire_error_object, DispatchState, WIRE_VERSION};
use crate::ClientError;

/// Legacy identity fields forbidden in unary mobile RPC request params.
pub const FORBIDDEN_IDENTITY_FIELDS: &[&str] = &[
    "actor",
    "from",
    "onBehalfOf",
    "operator",
    "principal",
    "owner",
    "sessionRef",
];

/// Wire RPC request envelope sent from mobile client to PC daemon.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RpcRequest {
    pub wire: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub request_id: String,
    pub method: String,
    pub revision: String,
    pub params: Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub operation_key: Option<String>,
}

/// Build and validate a read-only RPC request (omits `operationKey`).
pub fn build_read_request(
    request_id: String,
    method: &MethodDescriptor,
    params: Value,
) -> Result<RpcRequest, ClientError> {
    build_read_request_with_metadata(request_id, method, params, false)
}

pub(crate) fn build_read_request_with_metadata(
    request_id: String,
    method: &MethodDescriptor,
    params: Value,
    metadata_negotiated: bool,
) -> Result<RpcRequest, ClientError> {
    if method.mutates || !method.is_unary() {
        return Err(ClientError::InvalidRequest(
            "expected unary read method".into(),
        ));
    }
    validate_req(&request_id, &params, !metadata_negotiated)?;
    Ok(RpcRequest {
        wire: WIRE_VERSION.into(),
        kind: "request".into(),
        request_id,
        method: method.name.clone(),
        revision: method.revision.clone(),
        params,
        operation_key: None,
    })
}

/// Build and validate a mutating RPC request (requires `revision` and `operationKey`).
pub fn build_write_request(
    request_id: String,
    method: &MethodDescriptor,
    params: Value,
    operation_key: String,
) -> Result<RpcRequest, ClientError> {
    build_write_request_with_metadata(request_id, method, params, operation_key, false)
}

pub(crate) fn build_write_request_with_metadata(
    request_id: String,
    method: &MethodDescriptor,
    params: Value,
    operation_key: String,
    metadata_negotiated: bool,
) -> Result<RpcRequest, ClientError> {
    if !method.mutates || !method.is_unary() {
        return Err(ClientError::InvalidRequest("expected write method".into()));
    }
    validate_req(&request_id, &params, !metadata_negotiated)?;
    let business_key_matches = !method.declares_idempotency_key()
        || params
            .as_object()
            .and_then(|o| o.get("idempotencyKey"))
            .and_then(Value::as_str)
            == Some(operation_key.as_str());
    if !is_valid_sha256_digest(&method.revision)
        || !is_valid_base64url_token(&operation_key, 22, 128)
        || !business_key_matches
    {
        return Err(ClientError::InvalidRequest(
            "write requires valid revision, operationKey, and any declared idempotencyKey".into(),
        ));
    }
    Ok(RpcRequest {
        wire: WIRE_VERSION.into(),
        kind: "request".into(),
        request_id,
        method: method.name.clone(),
        revision: method.revision.clone(),
        params,
        operation_key: Some(operation_key),
    })
}

/// Parse and validate a wire RPC response frame for `expected_request_id` and `expected_method`.
pub fn parse_rpc_response(
    raw_json: &str,
    expected_request_id: &str,
    expected_method: &str,
) -> Result<Value, ClientError> {
    let val: Value =
        serde_json::from_str(raw_json).map_err(|e| ClientError::InvalidResponse(e.to_string()))?;
    let obj = val
        .as_object()
        .ok_or_else(|| ClientError::InvalidResponse("response must be object".into()))?;
    let method_ok = obj
        .get("method")
        .and_then(Value::as_str)
        .is_none_or(|m| m == expected_method);
    if obj.get("wire").and_then(Value::as_str) != Some(WIRE_VERSION)
        || obj.get("type").and_then(Value::as_str) != Some("response")
        || obj.get("requestId").and_then(Value::as_str) != Some(expected_request_id)
        || !method_ok
    {
        return Err(ClientError::InvalidResponse(
            "response header mismatch".into(),
        ));
    }
    let ok = obj
        .get("ok")
        .and_then(Value::as_bool)
        .ok_or_else(|| ClientError::InvalidResponse("missing ok".into()))?;
    let _dispatch: DispatchState = obj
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
    let result = obj
        .get("result")
        .cloned()
        .ok_or_else(|| ClientError::InvalidResponse("missing result".into()))?;
    let len = serde_json::to_vec(&result)
        .map_err(|e| ClientError::InvalidResponse(e.to_string()))?
        .len();
    if len > MAX_RESPONSE_RESULT_BYTES {
        return Err(ClientError::ResponseTooLarge {
            actual: len,
            limit: MAX_RESPONSE_RESULT_BYTES,
        });
    }
    Ok(result)
}

fn validate_req(
    request_id: &str,
    params: &Value,
    enforce_identity_fields: bool,
) -> Result<(), ClientError> {
    if !request_id
        .strip_prefix("r_")
        .is_some_and(|s| is_valid_base64url_token(s, 22, 22))
    {
        return Err(ClientError::InvalidRequest("invalid requestId".into()));
    }
    let obj = params
        .as_object()
        .ok_or_else(|| ClientError::InvalidRequest("params must be object".into()))?;
    if enforce_identity_fields {
        for &field in FORBIDDEN_IDENTITY_FIELDS {
            if obj.contains_key(field) {
                return Err(ClientError::ForbiddenIdentityField(field.into()));
            }
        }
    }
    let len = serde_json::to_vec(params)
        .map_err(|e| ClientError::InvalidRequest(e.to_string()))?
        .len();
    if len > MAX_REQUEST_PARAMS_BYTES {
        return Err(ClientError::ParamsTooLarge {
            actual: len,
            limit: MAX_REQUEST_PARAMS_BYTES,
        });
    }
    Ok(())
}
