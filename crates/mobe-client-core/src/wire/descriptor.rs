//! Session descriptor validation for `HelloOk` frames (spec sections 4.1, 4.4, 7.4).
//!
//! Rejects missing/empty `methods`, `interfaceVersion != 1`, and mismatched
//! `catalogDigest`. Per-method `revision` mismatches disable affected writes
//! and streams while preserving unpaired reads. Preview/execute pairs and
//! runtime method mismatches disable only their related operations.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::{json, Value};

use crate::keys::{canonical_json, is_valid_sha256_digest, sha256_hex};
use crate::wire::{
    CAPABILITY_METHOD_METADATA, CAPABILITY_SERVER_STREAM, INTERFACE_VERSION, WIRE_VERSION,
};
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub confirmation: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preview: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preview_of: Option<String>,
    #[serde(
        rename = "timeoutSeconds",
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "deserialize_timeout_ms",
        serialize_with = "serialize_timeout_ms"
    )]
    pub timeout_ms: Option<u64>,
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

    pub fn declares_idempotency_key(&self) -> bool {
        self.params_schema
            .get("properties")
            .and_then(Value::as_object)
            .is_some_and(|properties| properties.contains_key("idempotencyKey"))
    }
}

const MAX_DECLARED_TIMEOUT_SECONDS: f64 = 120.0;

fn deserialize_timeout_ms<'de, D>(deserializer: D) -> Result<Option<u64>, D::Error>
where
    D: Deserializer<'de>,
{
    let value = Value::deserialize(deserializer)?;
    Ok(value.as_f64().and_then(|seconds| {
        (seconds.is_finite() && seconds > 0.0)
            .then(|| (seconds.min(MAX_DECLARED_TIMEOUT_SECONDS) * 1_000.0).ceil() as u64)
    }))
}

fn serialize_timeout_ms<S>(timeout_ms: &Option<u64>, serializer: S) -> Result<S::Ok, S::Error>
where
    S: Serializer,
{
    match timeout_ms {
        Some(ms) if ms % 1_000 == 0 => serializer.serialize_u64(ms / 1_000),
        Some(ms) => serializer.serialize_f64(*ms as f64 / 1_000.0),
        None => serializer.serialize_none(),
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

/// Validated session descriptor with runtime method-disablement tracking.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatedDescriptor {
    generation: u64,
    owner_scope: String,
    owner_name: Option<String>,
    daemon_version: String,
    catalog_digest: String,
    methods: BTreeMap<String, MethodDescriptor>,
    verified_writes: BTreeSet<String>,
    disabled_reads: BTreeSet<String>,
    disabled_writes: BTreeSet<String>,
    disabled_streams: BTreeSet<String>,
    preview_pairs: BTreeMap<String, BTreeSet<String>>,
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
    let mut value = json!({
        "mutates": m.mutates,
        "name": m.name,
        "paramsSchema": m.params_schema,
        "resultSchema": m.result_schema,
    });
    if let Some(mode) = m.mode.as_deref().filter(|mode| *mode != "unary") {
        value["mode"] = json!(mode);
    }
    if let Some(confirmation) = &m.confirmation {
        value["confirmation"] = json!(confirmation);
    }
    if let Some(preview) = &m.preview {
        value["preview"] = preview.clone();
    }
    if let Some(preview_of) = &m.preview_of {
        value["previewOf"] = json!(preview_of);
    }
    value
}

fn link_confirmation_methods(
    links: &mut BTreeMap<String, BTreeSet<String>>,
    left: &str,
    right: &str,
) {
    links.entry(left.into()).or_default().insert(right.into());
    links.entry(right.into()).or_default().insert(left.into());
}

fn valid_preview_declaration(method: &MethodDescriptor) -> bool {
    if method.mutates || !method.is_unary() || method.preview_of.is_some() {
        return false;
    }
    let Some(preview) = method.preview.as_ref().and_then(Value::as_object) else {
        return false;
    };
    let Some(properties) = method
        .result_schema
        .get("properties")
        .and_then(Value::as_object)
    else {
        return false;
    };
    let Some(required) = method
        .result_schema
        .get("required")
        .and_then(Value::as_array)
    else {
        return false;
    };
    let fields_valid = ["operationField", "expiresField", "summaryField"]
        .into_iter()
        .all(|key| {
            preview
                .get(key)
                .and_then(Value::as_str)
                .filter(|field| !field.is_empty())
                .is_some_and(|field| {
                    properties.contains_key(field)
                        && (key == "summaryField"
                            || required.iter().any(|value| value.as_str() == Some(field)))
                })
        });
    let binds_valid = preview
        .get("binds")
        .and_then(Value::as_array)
        .is_some_and(|binds| {
            binds.iter().all(|value| value.as_str().is_some())
                && binds
                    .iter()
                    .filter_map(Value::as_str)
                    .collect::<BTreeSet<_>>()
                    == BTreeSet::from(["caller", "method", "paramsDigest", "expiry"])
        });
    preview.len() == 5
        && preview.get("operationField").and_then(Value::as_str) == Some("operationId")
        && preview
            .get("ttlSeconds")
            .and_then(Value::as_u64)
            .is_some_and(|ttl| (1..=3_600).contains(&ttl))
        && binds_valid
        && required.iter().all(|value| value.as_str().is_some())
        && fields_valid
}

fn valid_execute_declaration(
    method: &MethodDescriptor,
    methods: &BTreeMap<String, MethodDescriptor>,
) -> bool {
    if !method.mutates || method.preview.is_some() {
        return false;
    }
    let preview_valid = method
        .preview_of
        .as_deref()
        .filter(|name| !name.is_empty())
        .and_then(|name| methods.get(name))
        .is_some_and(|preview| preview.confirmation.as_deref() == Some("preview"));
    let Some(params) = method.params_schema.as_object() else {
        return false;
    };
    let Some(properties) = params.get("properties").and_then(Value::as_object) else {
        return false;
    };
    let operation_valid = properties
        .get("operationId")
        .and_then(Value::as_object)
        .is_some_and(|operation| {
            operation.get("type").and_then(Value::as_str) == Some("string")
                && operation
                    .get("x-mobe-http-forbidden")
                    .and_then(Value::as_bool)
                    != Some(true)
        });
    preview_valid
        && params.get("type").and_then(Value::as_str) == Some("object")
        && params.get("additionalProperties").and_then(Value::as_bool) == Some(false)
        && properties.len() == 1
        && operation_valid
        && params
            .get("required")
            .and_then(Value::as_array)
            .is_some_and(|required| {
                required.len() == 1 && required[0].as_str() == Some("operationId")
            })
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
        let supports_metadata = capabilities.contains(CAPABILITY_METHOD_METADATA);
        let mut methods = BTreeMap::new();
        let mut unnegotiated_metadata = BTreeSet::new();
        for original in &hello.methods {
            let mut m = original.clone();
            if !supports_metadata {
                if m.confirmation.is_some()
                    || m.preview.is_some()
                    || m.preview_of.is_some()
                    || m.timeout_ms.is_some()
                {
                    unnegotiated_metadata.insert(m.name.clone());
                }
                m.confirmation = None;
                m.preview = None;
                m.preview_of = None;
                m.timeout_ms = None;
            }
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
        let mut revision_mismatches = BTreeSet::new();
        let mut diagnostics = Vec::new();
        for m in methods.values() {
            let (rev, _) = compute_method_revision(m)?;
            if rev != m.revision {
                diagnostics.push(RevisionDiagnostic {
                    method: m.name.clone(),
                    expected: rev,
                    received: m.revision.clone(),
                });
                revision_mismatches.insert(m.name.clone());
            }
        }
        let mut preview_pairs: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        let mut invalid_confirmations = BTreeSet::new();
        for m in methods.values() {
            if let Some(preview) = m.preview_of.as_deref().and_then(|name| methods.get(name)) {
                let linked = m.confirmation.as_deref() != Some("preview")
                    && preview.confirmation.as_deref() == Some("preview")
                    && (m.confirmation.as_deref() == Some("execute") || m.mutates);
                if linked {
                    link_confirmation_methods(&mut preview_pairs, &m.name, &preview.name);
                }
            }
            let valid = match m.confirmation.as_deref() {
                Some("preview") => valid_preview_declaration(m),
                Some("execute") => valid_execute_declaration(m, &methods),
                Some("none") | None => m.preview.is_none() && m.preview_of.is_none(),
                Some(_) => !m.mutates,
            };
            if !valid {
                invalid_confirmations.insert(m.name.clone());
            }
        }
        let mut descriptor = Self {
            generation: hello.generation,
            owner_scope: hello.owner_scope,
            owner_name: hello.owner_name.filter(|name| !name.trim().is_empty()),
            daemon_version: hello.daemon_version,
            catalog_digest: hello.catalog_digest,
            methods,
            verified_writes,
            disabled_reads: BTreeSet::new(),
            disabled_writes: BTreeSet::new(),
            disabled_streams: BTreeSet::new(),
            preview_pairs,
            capabilities,
            diagnostics,
        };
        let to_disable: Vec<String> = descriptor
            .methods
            .values()
            .filter(|m| {
                let paired = descriptor.preview_pairs.contains_key(&m.name);
                let revision_disables = revision_mismatches.contains(&m.name)
                    && (m.mutates || m.is_server_stream() || paired);
                invalid_confirmations.contains(&m.name)
                    || unnegotiated_metadata.contains(&m.name)
                    || revision_disables
            })
            .map(|m| m.name.clone())
            .collect();
        for name in to_disable {
            descriptor.disable_method(&name);
        }
        Ok(descriptor)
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
        self.methods.get(name).is_some_and(|m| {
            !m.mutates && m.is_unary() && m.callable && !self.disabled_reads.contains(name)
        })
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

    pub fn is_method_disabled(&self, name: &str) -> bool {
        self.disabled_reads.contains(name)
            || self.disabled_writes.contains(name)
            || self.disabled_streams.contains(name)
    }

    pub fn incompatible_methods(&self) -> Vec<String> {
        self.disabled_reads
            .iter()
            .chain(&self.disabled_writes)
            .chain(&self.disabled_streams)
            .cloned()
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect()
    }

    pub fn disable_method(&mut self, name: &str) -> Vec<String> {
        let mut affected = Vec::new();
        let mut visited = BTreeSet::new();
        let mut pending = vec![name.to_string()];
        while let Some(current) = pending.pop() {
            if !visited.insert(current.clone()) {
                continue;
            }
            self.disable_one(&current, &mut affected);
            if let Some(partners) = self.preview_pairs.get(&current) {
                pending.extend(partners.iter().cloned());
            }
        }
        affected
    }

    fn disable_one(&mut self, name: &str, affected: &mut Vec<String>) {
        let Some(method) = self.methods.get(name) else {
            return;
        };
        let inserted = if method.mutates {
            self.disabled_writes.insert(name.to_string())
        } else if method.is_server_stream() {
            self.disabled_streams.insert(name.to_string())
        } else {
            self.disabled_reads.insert(name.to_string())
        };
        if inserted {
            affected.push(name.to_string());
        }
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
                        self.is_readable(&m.name)
                    },
                    state: if self.is_method_disabled(&m.name) {
                        "incompatible".into()
                    } else {
                        m.state.clone()
                    },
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
