//! Write invocation using the catalog active after session reconnection.

use mobe_client_core::{StoreBackend, TunnelTransport, WriteOutcome};
use serde_json::Value;

use super::{ControllerState, RuntimePhase};
use crate::types::{extract_write_resource, map_client_error, BridgeError};

pub(super) fn invoke_write_locked<T: TunnelTransport, B: StoreBackend>(
    guard: &mut ControllerState<T, B>,
    method: &str,
    params: Value,
    now_ms: i64,
) -> Result<Value, BridgeError> {
    let ControllerState { ledger, phase, .. } = guard;
    let RuntimePhase::Connected { session, .. } = phase else {
        return Err(BridgeError::not_dispatched(
            "BACKEND_CONNECTION_RETIRED",
            "session not connected",
        ));
    };
    let resource = extract_write_resource(method, &params);
    match session.call_write_with_catalog_key(ledger, method, &resource, params, now_ms) {
        Ok(WriteOutcome::Settled { result, .. }) => Ok(result),
        Ok(WriteOutcome::Unknown { reason, .. }) => {
            Err(BridgeError::unknown("IPC_TIMEOUT", reason))
        }
        Err(err) => Err(map_client_error(err)),
    }
}
