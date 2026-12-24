//! Write invocation and schema-driven business idempotency key handling.

use mobe_client_core::{
    generate_operation_key, MethodDescriptor, StoreBackend, TunnelTransport, WriteOutcome,
};
use serde_json::Value;

use super::{ControllerState, RuntimePhase};
use crate::types::{extract_write_resource, map_client_error, BridgeError};

pub(super) fn prepare_operation_key(
    method: &MethodDescriptor,
    params: &mut Value,
) -> Result<String, BridgeError> {
    let declared = method.declares_idempotency_key();
    let supplied = declared
        .then(|| {
            params
                .get("idempotencyKey")
                .and_then(Value::as_str)
                .filter(|key| !key.is_empty())
        })
        .flatten()
        .map(str::to_string);
    let operation_key = match supplied {
        Some(key) => key,
        None => generate_operation_key().map_err(map_client_error)?,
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

pub(super) fn invoke_write_locked<T: TunnelTransport, B: StoreBackend>(
    guard: &mut ControllerState<T, B>,
    method: &str,
    mut params: Value,
    now_ms: i64,
) -> Result<Value, BridgeError> {
    let ControllerState { ledger, phase, .. } = guard;
    let RuntimePhase::Connected { session, .. } = phase else {
        return Err(BridgeError::not_dispatched(
            "BACKEND_CONNECTION_RETIRED",
            "session not connected",
        ));
    };
    let descriptor = session
        .descriptor()
        .and_then(|descriptor| descriptor.method(method))
        .cloned()
        .ok_or_else(|| {
            BridgeError::not_dispatched(
                "METHOD_NOT_FOUND",
                format!("method {method} is not in the active catalog"),
            )
        })?;
    let operation_key = prepare_operation_key(&descriptor, &mut params)?;
    let resource = extract_write_resource(method, &params);
    match session.call_write(ledger, method, &resource, params, &operation_key, now_ms) {
        Ok(WriteOutcome::Settled { result, .. }) => Ok(result),
        Ok(WriteOutcome::Unknown { reason, .. }) => {
            Err(BridgeError::unknown("IPC_TIMEOUT", reason))
        }
        Err(err) => Err(map_client_error(err)),
    }
}
