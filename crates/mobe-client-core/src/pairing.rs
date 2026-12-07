//! Strict carrier parsing (`mobe-mobile-intro`, `mobe-mobile-pairing`) and pairing exchange.
//!
//! Implements WP3 <-> WP4 spec sections 1.2, 1.3, 1.3.1, 3.2, 3.4, and 7.3.
//! Missing local intro returns `ClientError::IntroRequired` with zero network I/O.

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::keys::{
    canonical_json, derive_client_keypair, generate_request_id, is_valid_base64url_token,
    is_valid_target_host, parse_nodekey, sha256_hex, MAX_SAFE_INT,
};
use crate::transport::{OpenParams, TunnelClient, TunnelTransport};
use crate::wire::frame::FramedStream;
use crate::wire::{parse_wire_error_object, INTERFACE_VERSION, WIRE_VERSION};
use crate::ClientError;

pub const INTRO_KIND: &str = "mobe-mobile-intro";
pub const PAIRING_KIND: &str = "mobe-mobile-pairing";
pub const CARRIER_VERSION: u64 = 1;

const INTRO_KEYS: &[&str] = &["address", "kind", "port", "serverPublic", "targetHost", "v"];
const PAIRING_KEYS: &[&str] = &["expiresAtMs", "kind", "secret", "targetHost", "v"];

/// Parsed host introduction carrier (`mobe-mobile-intro`); `address` is redacted in `Debug`.
#[derive(Clone, PartialEq, Eq)]
pub struct IntroCarrier {
    pub target_host: String,
    pub address: String,
    pub server_public: String,
    pub port: u16,
}

impl fmt::Debug for IntroCarrier {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "IntroCarrier(host={}, port={}, address=<redacted>)",
            self.target_host, self.port
        )
    }
}

impl IntroCarrier {
    pub fn to_canonical_json(&self) -> Result<String, ClientError> {
        let v = json!({"address": self.address, "kind": INTRO_KIND, "port": self.port, "serverPublic": self.server_public, "targetHost": self.target_host, "v": CARRIER_VERSION});
        canonical_json(&v)
    }
}

/// Parsed pairing carrier (`mobe-mobile-pairing`); `secret` is redacted in `Debug`.
#[derive(Clone, PartialEq, Eq)]
pub struct PairingCarrier {
    pub target_host: String,
    pub secret: String,
    pub expires_at_ms: i64,
}

impl fmt::Debug for PairingCarrier {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "PairingCarrier(host={}, secret=<redacted>)",
            self.target_host
        )
    }
}

impl PairingCarrier {
    pub fn to_canonical_json(&self) -> Result<String, ClientError> {
        let v = json!({"expiresAtMs": self.expires_at_ms, "kind": PAIRING_KIND, "secret": self.secret, "targetHost": self.target_host, "v": CARRIER_VERSION});
        canonical_json(&v)
    }
}

/// Timeouts governing pairing open, dial, and frame I/O operations.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PairingTimeouts {
    pub open_ms: u64,
    pub dial_ms: u64,
    pub io_ms: u64,
}

impl Default for PairingTimeouts {
    fn default() -> Self {
        Self {
            open_ms: 15_000,
            dial_ms: 15_000,
            io_ms: 15_000,
        }
    }
}

/// Successful `PairResponse` payload returned when PC records a pending pair.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PairPendingResponse {
    pub request_id: String,
    pub status: String,
    pub generation: u64,
    pub expires_at_ms: i64,
    pub daemon_version: String,
}

/// Parsed outcome of a `PairStatusResponse` frame; `bearer` is redacted in `Debug`.
#[derive(Clone, PartialEq, Eq)]
pub enum PairStatusOutcome {
    Pending {
        generation: u64,
        expires_at_ms: i64,
        daemon_version: String,
    },
    Confirmed {
        bearer: String,
        generation: u64,
        expires_at_ms: i64,
        daemon_version: String,
    },
}

impl fmt::Debug for PairStatusOutcome {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Pending { generation, .. } => write!(f, "Pending(gen={generation})"),
            Self::Confirmed { generation, .. } => {
                write!(f, "Confirmed(gen={generation}, <redacted>)")
            }
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct PairWireReq<'a> {
    wire: &'static str,
    #[serde(rename = "type")]
    kind: &'static str,
    request_id: &'a str,
    target_host: &'a str,
    secret: &'a str,
    client_public: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    installation_name: Option<&'a str>,
    interface_version: u32,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct RawPairReply {
    #[allow(dead_code)]
    wire: String,
    #[serde(rename = "type")]
    kind: String,
    #[allow(dead_code)]
    request_id: String,
    #[allow(dead_code)]
    ok: bool,
    status: String,
    generation: Option<u64>,
    expires_at_ms: Option<i64>,
    bearer: Option<String>,
    daemon_version: Option<String>,
}

/// Strictly parse and validate a `mobe-mobile-intro` JSON payload.
pub fn parse_intro_carrier(raw: &str) -> Result<IntroCarrier, ClientError> {
    let obj = parse_exact_carrier(raw, INTRO_KEYS, INTRO_KIND)?;
    let (host, addr, sp) = (
        req_str(&obj, "targetHost")?,
        req_str(&obj, "address")?,
        req_str(&obj, "serverPublic")?,
    );
    let addr_ok = addr.strip_prefix("tc").is_some_and(|r| {
        !r.is_empty()
            && r.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    });
    if !is_valid_target_host(host) || !addr_ok {
        return Err(ClientError::InvalidCarrier(
            "invalid targetHost or address".into(),
        ));
    }
    parse_nodekey(sp).map_err(|e| ClientError::InvalidCarrier(e.to_string()))?;
    let port = obj
        .get("port")
        .and_then(Value::as_u64)
        .filter(|p| (1024..=65535).contains(p))
        .ok_or_else(|| ClientError::InvalidCarrier("invalid port".into()))?;
    Ok(IntroCarrier {
        target_host: host.into(),
        address: addr.into(),
        server_public: sp.into(),
        port: port as u16,
    })
}

/// Strictly parse and validate a `mobe-mobile-pairing` JSON payload.
pub fn parse_pairing_carrier(raw: &str) -> Result<PairingCarrier, ClientError> {
    let obj = parse_exact_carrier(raw, PAIRING_KEYS, PAIRING_KIND)?;
    let (host, secret) = (req_str(&obj, "targetHost")?, req_str(&obj, "secret")?);
    if !is_valid_target_host(host) || !is_valid_secret(secret) {
        return Err(ClientError::InvalidCarrier(
            "invalid targetHost or secret".into(),
        ));
    }
    let exp = obj
        .get("expiresAtMs")
        .and_then(Value::as_i64)
        .filter(|n| n.abs() <= MAX_SAFE_INT)
        .ok_or_else(|| ClientError::InvalidCarrier("invalid expiresAtMs".into()))?;
    Ok(PairingCarrier {
        target_host: host.into(),
        secret: secret.into(),
        expires_at_ms: exp,
    })
}

/// Normalize a human-entered 8-digit short code into `"code:########"`.
pub fn normalize_short_code(raw: &str) -> Result<String, ClientError> {
    let c: String = raw
        .chars()
        .filter(|ch| !matches!(ch, ' ' | '\t' | '\r' | '\n' | '-'))
        .collect();
    let b = c.as_bytes();
    if b.len() != 8 || !matches!(b[0], b'1'..=b'9') || !b.iter().all(u8::is_ascii_digit) {
        return Err(ClientError::InvalidShortCode);
    }
    Ok(format!("code:{c}"))
}

/// Compute lowercase SHA-256 hex digest of a pairing secret or bearer string.
pub fn secret_hash_hex(secret: &str) -> String {
    sha256_hex(secret.as_bytes())
}

/// Look up a locally stored intro for `target_host`, returning `IntroRequired` if absent.
pub fn resolve_intro<'a>(
    intros: &'a [IntroCarrier],
    host: &str,
) -> Result<&'a IntroCarrier, ClientError> {
    intros
        .iter()
        .find(|i| i.target_host == host)
        .ok_or_else(|| ClientError::IntroRequired {
            target_host: host.into(),
        })
}

/// Send a `PairRequest` frame over a fresh tunnel stream and parse the response.
pub fn submit_pair_request<T: TunnelTransport>(
    transport: &T,
    intros: &[IntroCarrier],
    master: &[u8; 32],
    pairing: &PairingCarrier,
    install_name: &str,
    timeouts: PairingTimeouts,
) -> Result<PairPendingResponse, ClientError> {
    let name = install_name.trim();
    if name.is_empty() || name.chars().count() > 64 || name.chars().any(char::is_control) {
        return Err(ClientError::InvalidInstallationName);
    }
    let (id, r) = run_pair_exchange(
        transport,
        intros,
        master,
        pairing,
        "pair",
        Some(name),
        timeouts,
    )?;
    if r.kind != "pair-response" || r.status != "pending" || r.bearer.is_some() {
        return Err(ClientError::InvalidResponse("invalid pair-response".into()));
    }
    let (Some(generation), Some(expires_at_ms), Some(daemon_version)) =
        (r.generation, r.expires_at_ms, r.daemon_version)
    else {
        return Err(ClientError::InvalidResponse(
            "missing pair-response fields".into(),
        ));
    };
    if expires_at_ms.unsigned_abs() > MAX_SAFE_INT as u64 || daemon_version.is_empty() {
        return Err(ClientError::InvalidResponse(
            "invalid pair-response metadata".into(),
        ));
    }
    Ok(PairPendingResponse {
        request_id: id,
        status: r.status,
        generation,
        expires_at_ms,
        daemon_version,
    })
}

/// Poll `PairStatusRequest` over a fresh tunnel stream and parse pending/confirmed state.
pub fn poll_pair_status<T: TunnelTransport>(
    transport: &T,
    intros: &[IntroCarrier],
    master: &[u8; 32],
    pairing: &PairingCarrier,
    timeouts: PairingTimeouts,
) -> Result<PairStatusOutcome, ClientError> {
    let (_, r) = run_pair_exchange(
        transport,
        intros,
        master,
        pairing,
        "pair-status",
        None,
        timeouts,
    )?;
    let (Some(generation), Some(expires_at_ms), Some(daemon_version)) =
        (r.generation, r.expires_at_ms, r.daemon_version)
    else {
        return Err(ClientError::InvalidResponse(
            "missing pair-status fields".into(),
        ));
    };
    if r.kind != "pair-status-response"
        || expires_at_ms.unsigned_abs() > MAX_SAFE_INT as u64
        || daemon_version.is_empty()
    {
        return Err(ClientError::InvalidResponse(
            "unexpected pair-status type or metadata".into(),
        ));
    }
    match (r.status.as_str(), r.bearer) {
        ("pending", None) => Ok(PairStatusOutcome::Pending {
            generation,
            expires_at_ms,
            daemon_version,
        }),
        ("confirmed", Some(bearer)) if is_valid_base64url_token(&bearer, 43, 43) => {
            Ok(PairStatusOutcome::Confirmed {
                bearer,
                generation,
                expires_at_ms,
                daemon_version,
            })
        }
        _ => Err(ClientError::InvalidResponse(
            "invalid pair-status payload".into(),
        )),
    }
}

fn run_pair_exchange<T: TunnelTransport>(
    transport: &T,
    intros: &[IntroCarrier],
    master: &[u8; 32],
    pairing: &PairingCarrier,
    kind: &'static str,
    install_name: Option<&str>,
    timeouts: PairingTimeouts,
) -> Result<(String, RawPairReply), ClientError> {
    if !is_valid_secret(&pairing.secret) {
        return Err(ClientError::InvalidCarrier("invalid secret".into()));
    }
    let intro = resolve_intro(intros, &pairing.target_host)?;
    let client_pub = derive_client_keypair(master, &intro.server_public)?.public_nodekey();
    let req_id = generate_request_id('p')?;
    let wire_req = PairWireReq {
        wire: WIRE_VERSION,
        kind,
        request_id: &req_id,
        target_host: &pairing.target_host,
        secret: &pairing.secret,
        client_public: &client_pub,
        installation_name: install_name,
        interface_version: INTERFACE_VERSION,
    };
    let mut client = transport.open(&OpenParams {
        address: intro.address.clone(),
        master_private: *master,
        expected_server_public: intro.server_public.clone(),
        timeout_ms: timeouts.open_ms,
    })?;
    let stream = client.dial(intro.port, timeouts.dial_ms).inspect_err(|_| {
        let _ = client.close();
    })?;
    let mut framed = FramedStream::new(stream);
    let bytes =
        serde_json::to_vec(&wire_req).map_err(|e| ClientError::InvalidRequest(e.to_string()))?;
    let raw = framed.write_frame(&bytes, timeouts.io_ms).and_then(|()| {
        let _ = framed.close_write();
        framed.read_frame(timeouts.io_ms)
    });
    let _ = framed.close();
    let _ = client.close();
    let val: Value =
        serde_json::from_str(&raw?).map_err(|e| ClientError::InvalidResponse(e.to_string()))?;
    let obj = val
        .as_object()
        .ok_or_else(|| ClientError::InvalidResponse("response not object".into()))?;
    if obj.get("wire").and_then(Value::as_str) != Some(WIRE_VERSION)
        || obj.get("requestId").and_then(Value::as_str) != Some(req_id.as_str())
    {
        return Err(ClientError::InvalidResponse(
            "wire or requestId mismatch".into(),
        ));
    }
    match obj.get("ok").and_then(Value::as_bool) {
        Some(true) => Ok((
            req_id,
            serde_json::from_value(val).map_err(|e| ClientError::InvalidResponse(e.to_string()))?,
        )),
        Some(false) => Err(ClientError::Wire(
            parse_wire_error_object(obj).map_err(ClientError::InvalidResponse)?,
        )),
        None => Err(ClientError::InvalidResponse("missing ok".into())),
    }
}

fn parse_exact_carrier(
    raw: &str,
    keys: &[&str],
    kind: &str,
) -> Result<Map<String, Value>, ClientError> {
    let val: Value =
        serde_json::from_str(raw).map_err(|e| ClientError::InvalidCarrier(e.to_string()))?;
    let obj = val
        .as_object()
        .ok_or_else(|| ClientError::InvalidCarrier("not object".into()))?;
    if obj.len() != keys.len()
        || !keys.iter().all(|k| obj.contains_key(*k))
        || obj.get("v").and_then(Value::as_u64) != Some(CARRIER_VERSION)
        || req_str(obj, "kind")? != kind
    {
        return Err(ClientError::InvalidCarrier(
            "carrier schema mismatch".into(),
        ));
    }
    Ok(obj.clone())
}

fn req_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Result<&'a str, ClientError> {
    obj.get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| ClientError::InvalidCarrier(format!("{key} must be string")))
}

fn is_valid_secret(s: &str) -> bool {
    is_valid_base64url_token(s, 43, 43)
        || s.strip_prefix("code:").is_some_and(|d| {
            let b = d.as_bytes();
            b.len() == 8 && matches!(b[0], b'1'..=b'9') && b.iter().all(u8::is_ascii_digit)
        })
}
