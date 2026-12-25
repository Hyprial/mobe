//! Wire protocol constants, shared error envelope parsing, and protocol modules.
//!
//! All error codes adhere to the frozen daemon error registry in WP3 <-> WP4
//! spec section 5. Protocol major-version mismatch uses `VERSION_MISMATCH` with
//! `data.reason == "protocol-version"` carrying both `client` and `daemon`.
//! `CAPABILITY_SERVER_STREAM` negotiates read-only SSE streams with a 45 s
//! `DEFAULT_STREAM_READ_TIMEOUT_MS` liveness budget.

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

pub mod descriptor;
pub mod frame;
pub mod rpc;
pub mod session;
pub mod stream;

/// Current mobile wire protocol major version.
pub const INTERFACE_VERSION: u32 = 1;
/// Wire identifier string required on every frame.
pub const WIRE_VERSION: &str = "mobe-mobile/1";
pub const CAPABILITY_SERVER_STREAM: &str = "server-stream";
pub const CAPABILITY_METHOD_METADATA: &str = "method-metadata-v1";
/// Asks for the optional `ownerName`; it adds no method and is not echoed back.
pub const CAPABILITY_OWNER_NAME: &str = "owner-name";
pub const DEFAULT_HANDSHAKE_TIMEOUT_MS: u64 = 30_000;
pub const DEFAULT_REQUEST_TIMEOUT_MS: u64 = 15_000;
pub const DEFAULT_STREAM_READ_TIMEOUT_MS: u64 = 45_000;

/// Dispatch certainty reported by the PC daemon on wire responses.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum DispatchState {
    #[serde(rename = "dispatched")]
    Dispatched,
    #[serde(rename = "not-dispatched")]
    NotDispatched,
    #[serde(rename = "unknown")]
    Unknown,
}

/// Structured error returned by the PC daemon in any `ok: false` wire frame.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WireError {
    pub code: String,
    pub dispatch: DispatchState,
    pub message: String,
    pub data: Option<Value>,
}

impl WireError {
    /// Return `data.reason` if `data` is a JSON object with a string `reason`.
    pub fn reason(&self) -> Option<&str> {
        self.data.as_ref()?.as_object()?.get("reason")?.as_str()
    }

    /// Extract `(client, daemon)` versions for `VERSION_MISMATCH` (`protocol-version`).
    pub fn protocol_version_mismatch(&self) -> Option<(Option<u64>, Option<u64>)> {
        if self.code != "VERSION_MISMATCH" || self.reason() != Some("protocol-version") {
            return None;
        }
        let obj = self.data.as_ref()?.as_object()?;
        Some((
            obj.get("client").and_then(Value::as_u64),
            obj.get("daemon").and_then(Value::as_u64),
        ))
    }

    /// Return true when this error reports a per-method revision mismatch.
    pub fn is_method_revision_mismatch(&self) -> bool {
        self.code == "VERSION_MISMATCH" && self.reason() != Some("protocol-version")
    }
}

impl fmt::Display for WireError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} ({:?}): {}", self.code, self.dispatch, self.message)
    }
}

impl std::error::Error for WireError {}

pub(crate) fn parse_wire_error_object(obj: &Map<String, Value>) -> Result<WireError, String> {
    let code = obj
        .get("code")
        .and_then(Value::as_str)
        .ok_or_else(|| "missing error code".to_string())?
        .to_string();
    let message = obj
        .get("message")
        .and_then(Value::as_str)
        .ok_or_else(|| "missing error message".to_string())?
        .to_string();
    let dispatch: DispatchState = obj
        .get("dispatch")
        .cloned()
        .ok_or_else(|| "missing dispatch".to_string())
        .and_then(|v| serde_json::from_value(v).map_err(|e| format!("invalid dispatch: {e}")))?;
    let data = obj.get("data").cloned().filter(|v| !v.is_null());
    Ok(WireError {
        code,
        dispatch,
        message,
        data,
    })
}
