//! Key generation, HKDF-SHA256 per-server X25519 derivation, `targetHost`
//! derivation, canonical JSON, and zero-dependency hex/base32/base64url helpers.
//!
//! Matches WP3 <-> WP4 spec sections 0.1, 1.2, 7.1, 7.2, and 7.5 and Go
//! `internal/keys/keys.go::DeriveClientPrivate` byte-for-byte.

use std::fmt;

use hkdf::Hkdf;
use serde_json::Value;
use sha2::{Digest, Sha256};
use x25519_dalek::{PublicKey, StaticSecret};

use crate::ClientError;

/// Required prefix for serialized X25519 public keys on the wire.
pub const NODEKEY_PREFIX: &str = "nodekey:";
/// Maximum magnitude for safe JSON integers (`2^53 - 1`) per wire spec.
pub const MAX_SAFE_INT: i64 = (1i64 << 53) - 1;

const HKDF_INFO_PREFIX: &[u8] = b"mobe-tailcat/client-per-server/v1\x00";
const HEX_LOWER: &[u8; 16] = b"0123456789abcdef";
const BASE32_LOWER: &[u8; 32] = b"abcdefghijklmnopqrstuvwxyz234567";
const BASE64URL: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

/// Per-server X25519 keypair derived from the installation master private key.
#[derive(Clone, PartialEq, Eq)]
pub struct DerivedClientKey {
    private_raw: [u8; 32],
    public_raw: [u8; 32],
}

impl DerivedClientKey {
    pub fn private_raw(&self) -> &[u8; 32] {
        &self.private_raw
    }

    pub fn public_raw(&self) -> &[u8; 32] {
        &self.public_raw
    }

    pub fn public_nodekey(&self) -> String {
        format!("{NODEKEY_PREFIX}{}", encode_hex_lower(&self.public_raw))
    }
}

impl fmt::Debug for DerivedClientKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("DerivedClientKey")
            .field("private_raw", &"<redacted>")
            .field("public_nodekey", &self.public_nodekey())
            .finish()
    }
}

/// Apply WireGuard / X25519 scalar clamping to a 32-byte private key.
pub fn clamp_x25519(mut bytes: [u8; 32]) -> [u8; 32] {
    bytes[0] &= 248;
    bytes[31] &= 127;
    bytes[31] |= 64;
    bytes
}

/// Generate a fresh clamped 32-byte master private key from the OS CSPRNG.
pub fn generate_master_private() -> Result<[u8; 32], ClientError> {
    let mut raw = [0u8; 32];
    getrandom::fill(&mut raw).map_err(|e| ClientError::InvalidKey(e.to_string()))?;
    Ok(clamp_x25519(raw))
}

/// Parse `nodekey:<64 lowercase hex>` into 32 raw bytes.
pub fn parse_nodekey(nodekey: &str) -> Result<[u8; 32], ClientError> {
    let hex_part = nodekey
        .strip_prefix(NODEKEY_PREFIX)
        .filter(|s| s.len() == 64)
        .ok_or_else(|| ClientError::InvalidKey("expected nodekey:<64 hex>".into()))?;
    decode_hex_lower(hex_part)
        .and_then(|v| v.try_into().ok())
        .ok_or_else(|| ClientError::InvalidKey("expected lowercase hex".into()))
}

/// Derive a per-server X25519 client keypair per spec section 7.5.
pub fn derive_client_keypair(
    master_raw: &[u8; 32],
    server_public: &str,
) -> Result<DerivedClientKey, ClientError> {
    let server_pub_raw = parse_nodekey(server_public)?;
    let mut info = Vec::with_capacity(HKDF_INFO_PREFIX.len() + 32);
    info.extend_from_slice(HKDF_INFO_PREFIX);
    info.extend_from_slice(&server_pub_raw);
    let mut derived = [0u8; 32];
    Hkdf::<Sha256>::new(None, master_raw)
        .expand(&info, &mut derived)
        .map_err(|_| ClientError::InvalidKey("hkdf expand failed".into()))?;
    let private_raw = clamp_x25519(derived);
    let public = PublicKey::from(&StaticSecret::from(private_raw));
    Ok(DerivedClientKey {
        private_raw,
        public_raw: *public.as_bytes(),
    })
}

/// Derive `targetHost` per spec section 7.2.
pub fn derive_target_host(owner_uid: &str, server_public: &str) -> Result<String, ClientError> {
    if owner_uid.is_empty() {
        return Err(ClientError::InvalidKey(
            "owner uid must not be empty".into(),
        ));
    }
    let _ = parse_nodekey(server_public)?;
    let mut hasher = Sha256::new();
    hasher.update(owner_uid.as_bytes());
    hasher.update([0x00]);
    hasher.update(server_public.as_bytes());
    Ok(format!(
        "h.{}",
        &encode_bits(&hasher.finalize(), 5, BASE32_LOWER)[..26]
    ))
}

/// Serialize a JSON value in canonical form (sorted keys, compact separators, UTF-8).
pub fn canonical_json(value: &Value) -> Result<String, ClientError> {
    let mut out = String::new();
    write_canonical(value, &mut out)?;
    Ok(out)
}

fn write_canonical(value: &Value, out: &mut String) -> Result<(), ClientError> {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => {
            let formatted = if let Some(i) = n.as_i64() {
                (i.unsigned_abs() <= MAX_SAFE_INT as u64).then(|| i.to_string())
            } else if let Some(u) = n.as_u64() {
                (u <= MAX_SAFE_INT as u64).then(|| u.to_string())
            } else {
                None
            };
            let text = formatted.ok_or_else(|| {
                ClientError::InvalidRequest(format!("canonical json requires safe integer: {n}"))
            })?;
            out.push_str(&text);
        }
        Value::String(s) => out.push_str(
            &serde_json::to_string(s).map_err(|e| ClientError::InvalidRequest(e.to_string()))?,
        ),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical(item, out)?;
            }
            out.push(']');
        }
        Value::Object(map) => {
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            entries.sort_by(|(a, _), (b, _)| a.cmp(b));
            out.push('{');
            for (i, (k, v)) in entries.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(
                    &serde_json::to_string(k)
                        .map_err(|e| ClientError::InvalidRequest(e.to_string()))?,
                );
                out.push(':');
                write_canonical(v, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

/// Compute lowercase hexadecimal SHA-256 digest.
pub fn sha256_hex(data: &[u8]) -> String {
    encode_hex_lower(&Sha256::digest(data))
}

/// Encode bytes as lowercase hexadecimal.
pub fn encode_hex_lower(data: &[u8]) -> String {
    let mut out = String::with_capacity(data.len() * 2);
    for &b in data {
        out.push(HEX_LOWER[(b >> 4) as usize] as char);
        out.push(HEX_LOWER[(b & 0x0f) as usize] as char);
    }
    out
}

/// Decode strictly lowercase hexadecimal into bytes.
pub fn decode_hex_lower(input: &str) -> Option<Vec<u8>> {
    if !input.len().is_multiple_of(2) {
        return None;
    }
    let nibble = |b| match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        _ => None,
    };
    input
        .as_bytes()
        .chunks_exact(2)
        .map(|p| Some((nibble(p[0])? << 4) | nibble(p[1])?))
        .collect()
}

fn encode_bits(data: &[u8], width: u32, alphabet: &[u8]) -> String {
    let mask = (1u32 << width) - 1;
    let mut out = String::with_capacity((data.len() * 8).div_ceil(width as usize));
    let (mut acc, mut bits) = (0u32, 0u32);
    for &b in data {
        acc = (acc << 8) | u32::from(b);
        bits += 8;
        while bits >= width {
            bits -= width;
            out.push(alphabet[((acc >> bits) & mask) as usize] as char);
        }
    }
    if bits > 0 {
        out.push(alphabet[((acc << (width - bits)) & mask) as usize] as char);
    }
    out
}

/// Generate a wire request ID `<prefix>_<22 base64url chars>`.
pub fn generate_request_id(prefix: char) -> Result<String, ClientError> {
    let mut raw = [0u8; 16];
    getrandom::fill(&mut raw).map_err(|e| ClientError::InvalidKey(e.to_string()))?;
    Ok(format!("{prefix}_{}", encode_bits(&raw, 6, BASE64URL)))
}

/// Generate a 32-byte URL-safe base64 operation/idempotency key (43 chars).
pub fn generate_operation_key() -> Result<String, ClientError> {
    let mut raw = [0u8; 32];
    getrandom::fill(&mut raw).map_err(|e| ClientError::InvalidKey(e.to_string()))?;
    Ok(encode_bits(&raw, 6, BASE64URL))
}

/// Validate `^h\.[a-z2-7]{26}$`.
pub fn is_valid_target_host(s: &str) -> bool {
    s.strip_prefix("h.")
        .is_some_and(|r| r.len() == 26 && r.bytes().all(|b| matches!(b, b'a'..=b'z' | b'2'..=b'7')))
}

/// Validate a URL-safe base64 token with exact byte length bounds.
pub fn is_valid_base64url_token(s: &str, min_len: usize, max_len: usize) -> bool {
    (min_len..=max_len).contains(&s.len())
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// Validate `^sha256:[0-9a-f]{64}$`.
pub fn is_valid_sha256_digest(s: &str) -> bool {
    s.strip_prefix("sha256:")
        .is_some_and(|h| h.len() == 64 && decode_hex_lower(h).is_some())
}
