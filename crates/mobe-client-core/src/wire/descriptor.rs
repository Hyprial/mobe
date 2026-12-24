//! Session descriptor validation for `HelloOk` frames (spec sections 4.1, 4.4, 7.4).
//!
//! Rejects missing/empty `methods`, `interfaceVersion != 1`, and mismatched
//! `catalogDigest`. Per-method `revision` mismatches disable only affected
//! write methods while keeping read methods operational.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::keys::{canonical_json, is_valid_sha256_digest, sha256_hex};
use crate::wire::{CAPABILITY_SERVER_STREAM, INTERFACE_VERSION, WIRE_VERSION};
use crate::ClientError;

/// Method descriptor item carried inside `HelloOk.methods`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct MethodDescriptor {
    pub name: String,
    pub callable: bool,
    pub state: String,
    pub mutates: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    pub revision: String,
    pub params_schema: Value,
    pub result_schema: Value,
}

impl MethodDescriptor {
    pub fn effective_mode(&self) -> &str {
        self.mode.as_deref().unwrap_or("unary")
    }

    pub fn is_unary(&self) -> bool {
        self.effective_mode() == "unary"
    }

    pub fn is_server_stream(&self) -> bool {
        self.effective_mode() == "server-stream"
    }
}

/// Wire `hello-ok` frame returned by the PC daemon after a valid `hello`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct HelloOk {
    pub wire: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub request_id: String,
    pub ok: bool,
    pub interface_version: u32,
    pub generation: u64,
    pub owner_scope: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner_name: Option<String>,
    pub daemon_version: String,
    pub catalog_digest: String,
    #[serde(default)]
    pub methods: Vec<MethodDescriptor>,
    #[serde(default)]
    pub verified_writes: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub capabilities: Vec<String>,
}

/// Diagnostic recorded when local revision recomputation disagrees with daemon.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RevisionDiagnostic {
    pub method: String,
    pub expected: String,
    pub received: String,
}

/// Single method entry projected for GUI `createBackendConnection`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProjectedMethod {
    pub name: String,
    pub callable: bool,
    pub state: String,
    pub mutates: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
}

/// Session projection passed to `createBackendConnection` per spec section 4.1.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendConnectionProjection {
    pub driver: &'static str,
    pub phase: &'static str,
    pub generation: String,
    pub catalog_digest: String,
    pub methods: Vec<ProjectedMethod>,
    pub verified_writes: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub capabilities: Vec<String>,
}

/// Validated session descriptor with runtime write-disablement tracking.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatedDescriptor {
    generation: u64,
    owner_scope: String,
    owner_name: Option<String>,
    daemon_version: String,
    catalog_digest: String,
    methods: BTreeMap<String, MethodDescriptor>,
    verified_writes: BTreeSet<String>,
    disabled_writes: BTreeSet<String>,
    disabled_streams: BTreeSet<String>,
    capabilities: BTreeSet<String>,
    diagnostics: Vec<RevisionDiagnostic>,
}

/// Compute `revision` and canonical byte count for a single method descriptor.
pub fn compute_method_revision(m: &MethodDescriptor) -> Result<(String, usize), ClientError> {
    let canon = canonical_json(&digest_obj(m))?;
    Ok((
        format!("sha256:{}", sha256_hex(canon.as_bytes())),
        canon.len(),
    ))
}

/// Compute `catalogDigest` across the descriptor method list per spec section 4.1.
pub fn compute_catalog_digest(methods: &[MethodDescriptor]) -> Result<String, ClientError> {
    let mut sorted: Vec<&MethodDescriptor> = methods.iter().collect();
    sorted.sort_by(|a, b| a.name.cmp(&b.name));
    let projected: Vec<Value> = sorted.into_iter().map(digest_obj).collect();
    let canon = canonical_json(&json!({ "schemaVersion": 1, "methods": projected }))?;
    Ok(format!("sha256:{}", sha256_hex(canon.as_bytes())))
}

fn digest_obj(m: &MethodDescriptor) -> Value {
    if let Some(mode) = m.mode.as_deref().filter(|mode| *mode != "unary") {
        json!({
            "mode": mode,
            "mutates": m.mutates,
            "name": m.name,
            "paramsSchema": m.params_schema,
            "resultSchema": m.result_schema,
        })
    } else {
        json!({
            "mutates": m.mutates,
            "name": m.name,
            "paramsSchema": m.params_schema,
            "resultSchema": m.result_schema,
        })
    }
}

impl ValidatedDescriptor {
    /// Validate a `HelloOk` payload against all spec section 4.1 / 4.4 / 7.4 rules.
    pub fn validate(hello: HelloOk, expected_request_id: &str) -> Result<Self, ClientError> {
        if hello.wire != WIRE_VERSION || hello.kind != "hello-ok" || !hello.ok {
            return Err(ClientError::InvalidResponse(
                "invalid hello-ok envelope".into(),
            ));
        }
        if hello.request_id != expected_request_id {
            return Err(ClientError::InvalidResponse(
                "hello-ok requestId mismatch".into(),
            ));
        }
        if hello.interface_version != INTERFACE_VERSION {
            return Err(ClientError::VersionMismatch {
                client: INTERFACE_VERSION,
                daemon: hello.interface_version,
            });
        }
        if hello.owner_scope.trim().is_empty() {
            return Err(ClientError::InvalidResponse("empty ownerScope".into()));
        }
        if hello.methods.is_empty() {
            return Err(ClientError::EmptyMethods);
        }
        let mut capabilities = BTreeSet::new();
        for cap in &hello.capabilities {
            if cap.trim().is_empty() || !capabilities.insert(cap.clone()) {
                return Err(ClientError::InvalidResponse(format!(
                    "invalid capability {cap}"
                )));
            }
        }
        let supports_stream = capabilities.contains(CAPABILITY_SERVER_STREAM);
        let mut methods = BTreeMap::new();
        for m in &hello.methods {
            match m.effective_mode() {
                "unary" => {}
                "server-stream" => {
                    if m.mutates || !supports_stream {
                        return Err(ClientError::InvalidResponse(format!(
                            "invalid server-stream method {}",
                            m.name
                        )));
                    }
                }
                other => {
                    return Err(ClientError::InvalidResponse(format!(
                        "unsupported method mode {other}"
                    )));
                }
            }
            if methods.insert(m.name.clone(), m.clone()).is_some() {
                return Err(ClientError::InvalidResponse(format!(
                    "duplicate method {}",
                    m.name
                )));
            }
        }
        let mut verified_writes = BTreeSet::new();
        for name in &hello.verified_writes {
            if !methods.get(name).is_some_and(|m| m.mutates && m.is_unary())
                || !verified_writes.insert(name.clone())
            {
                return Err(ClientError::InvalidResponse(format!(
                    "invalid verifiedWrites entry {name}"
                )));
            }
        }
        let expected = compute_catalog_digest(&hello.methods)?;
        if !is_valid_sha256_digest(&hello.catalog_digest) || expected != hello.catalog_digest {
            return Err(ClientError::CatalogDigestMismatch {
                expected,
                actual: hello.catalog_digest,
            });
        }
        let (mut disabled_writes, mut disabled_streams, mut diagnostics) =
            (BTreeSet::new(), BTreeSet::new(), Vec::new());
        for m in methods.values() {
            let (rev, _) = compute_method_revision(m)?;
            if rev != m.revision {
                diagnostics.push(RevisionDiagnostic {
                    method: m.name.clone(),
                    expected: rev,
                    received: m.revision.clone(),
                });
                if m.mutates {
                    disabled_writes.insert(m.name.clone());
                } else if m.is_server_stream() {
                    disabled_streams.insert(m.name.clone());
                }
            }
        }
        Ok(Self {
            generation: hello.generation,
            owner_scope: hello.owner_scope,
            owner_name: hello.owner_name.filter(|name| !name.trim().is_empty()),
            daemon_version: hello.daemon_version,
            catalog_digest: hello.catalog_digest,
            methods,
            verified_writes,
            disabled_writes,
            disabled_streams,
            capabilities,
            diagnostics,
        })
    }

    pub fn generation(&self) -> u64 {
        self.generation
    }

    pub fn owner_scope(&self) -> &str {
        &self.owner_scope
    }

    pub fn owner_name(&self) -> Option<&str> {
        self.owner_name.as_deref()
    }

    pub fn daemon_version(&self) -> &str {
        &self.daemon_version
    }

    pub fn catalog_digest(&self) -> &str {
        &self.catalog_digest
    }

    pub fn method(&self, name: &str) -> Option<&MethodDescriptor> {
        self.methods.get(name)
    }

    pub fn is_readable(&self, name: &str) -> bool {
        self.methods
            .get(name)
            .is_some_and(|m| !m.mutates && m.is_unary() && m.callable)
    }

    pub fn is_writable(&self, name: &str) -> bool {
        self.methods.get(name).is_some_and(|m| {
            m.mutates
                && m.is_unary()
                && m.callable
                && self.verified_writes.contains(name)
                && !self.disabled_writes.contains(name)
        })
    }

    pub fn supports_server_stream(&self) -> bool {
        self.capabilities.contains(CAPABILITY_SERVER_STREAM)
    }

    pub fn capabilities(&self) -> &BTreeSet<String> {
        &self.capabilities
    }

    pub fn is_streamable(&self, name: &str) -> bool {
        self.supports_server_stream()
            && self.methods.get(name).is_some_and(|m| {
                !m.mutates
                    && m.is_server_stream()
                    && m.callable
                    && !self.disabled_streams.contains(name)
            })
    }

    pub fn disable_write(&mut self, name: &str) {
        self.disabled_writes.insert(name.to_string());
    }

    pub fn diagnostics(&self) -> &[RevisionDiagnostic] {
        &self.diagnostics
    }

    pub fn backend_projection(&self) -> BackendConnectionProjection {
        BackendConnectionProjection {
            driver: "daemon",
            phase: "ready",
            generation: self.generation.to_string(),
            catalog_digest: self.catalog_digest.clone(),
            methods: self
                .methods
                .values()
                .map(|m| ProjectedMethod {
                    name: m.name.clone(),
                    callable: if m.mutates {
                        self.is_writable(&m.name)
                    } else if m.is_server_stream() {
                        self.is_streamable(&m.name)
                    } else {
                        m.callable
                    },
                    state: m.state.clone(),
                    mutates: m.mutates,
                    mode: m.mode.clone().filter(|mode| mode != "unary"),
                })
                .collect(),
            verified_writes: self
                .verified_writes
                .iter()
                .filter(|n| self.is_writable(n))
                .cloned()
                .collect(),
            capabilities: self.capabilities.iter().cloned().collect(),
        }
    }
}
