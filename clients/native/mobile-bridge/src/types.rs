//! Public serializable DTOs returned across the narrow Tauri mobile bridge.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Every type serialized to the WebView is strictly non-secret: no bearer,
//!   master private key, pairing secret, or Tailcat address field exists here.
//! - Version mismatch errors carry both client and daemon protocol versions and
//!   explicitly identify which side should upgrade.

use std::collections::BTreeMap;
use std::fmt;
use std::time::{SystemTime, UNIX_EPOCH};

use mobe_client_core::{
    normalize_short_code, parse_pairing_carrier, ClientError, DispatchState, IntroCarrier,
    PairingCarrier, ReconcileReport, StoreBackend, ValidatedDescriptor, WireError,
    INTERFACE_VERSION,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::vault::SecretVault;

/// Which side must upgrade when `interfaceVersion` major versions disagree.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum UpgradeSide {
    Mobile,
    Daemon,
}

/// Both protocol versions extracted from a major-version mismatch handshake.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct VersionMismatchInfo {
    pub client_version: u64,
    pub daemon_version: u64,
    pub upgrade_side: UpgradeSide,
}

impl VersionMismatchInfo {
    /// Construct mismatch metadata indicating whether mobile or daemon is older.
    pub fn from_versions(client_version: u64, daemon_version: u64) -> Self {
        let upgrade_side = if client_version < daemon_version {
            UpgradeSide::Mobile
        } else {
            UpgradeSide::Daemon
        };
        Self {
            client_version,
            daemon_version,
            upgrade_side,
        }
    }
}

/// Sanitized bridge error returned by narrow mobile commands.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BridgeError {
    pub code: String,
    pub dispatch: String,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub data: Option<Box<Value>>,
    #[serde(default)]
    pub revoked: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version_mismatch: Option<Box<VersionMismatchInfo>>,
}

impl BridgeError {
    /// Build a `not-dispatched` local or admission refusal error.
    pub fn not_dispatched(code: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            code: code.into(),
            dispatch: "not-dispatched".into(),
            message: message.into(),
            data: None,
            revoked: false,
            version_mismatch: None,
        }
    }

    /// Build an `unknown` dispatch error after an indeterminate write outcome.
    pub fn unknown(code: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            code: code.into(),
            dispatch: "unknown".into(),
            message: message.into(),
            data: None,
            revoked: false,
            version_mismatch: None,
        }
    }
}

impl fmt::Display for BridgeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} ({}): {}", self.code, self.dispatch, self.message)
    }
}

impl std::error::Error for BridgeError {}

/// Non-secret summary of a known target host shown in the mobile host switcher.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HostSummary {
    pub target_host: String,
    pub label: String,
    pub port: u16,
    pub active: bool,
    pub paired: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub last_connected_ms: Option<i64>,
}

/// Method metadata entry projected for GUI `createBackendConnection`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ProjectedMethodDto {
    pub name: String,
    pub callable: bool,
    pub state: String,
    pub mutates: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
}

/// Verified public session descriptor projected from `HelloOk` for the GUI.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PublicDescriptor {
    pub interface_version: u32,
    pub driver: String,
    pub phase: String,
    pub generation: String,
    pub catalog_digest: String,
    pub owner_scope: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner_name: Option<String>,
    pub daemon_version: String,
    pub methods: Vec<ProjectedMethodDto>,
    pub verified_writes: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub capabilities: Vec<String>,
}

/// Non-blocking notice surfaced when one or more write revisions are skewed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SkewNotice {
    pub kind: String,
    pub disabled_methods: Vec<String>,
    pub message: String,
}

/// Summary of `message.send.key_lookup` reconciliation performed on connect.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ReconcileSummary {
    pub settled_count: usize,
    pub still_unknown_count: usize,
    pub skipped_unsupported_count: usize,
}

/// Narrow public shell state snapshot returned to the mobile WebView wrapper.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum ShellState {
    Unpaired {
        hosts: Vec<HostSummary>,
        #[serde(skip_serializing_if = "Option::is_none")]
        notice: Option<String>,
        #[serde(rename = "lastError", skip_serializing_if = "Option::is_none")]
        last_error: Option<BridgeError>,
    },
    PairingPending {
        #[serde(rename = "targetHost")]
        target_host: String,
        #[serde(rename = "installationName")]
        installation_name: String,
        #[serde(rename = "expiresAtMs")]
        expires_at_ms: i64,
        #[serde(rename = "daemonVersion")]
        daemon_version: String,
        hosts: Vec<HostSummary>,
    },
    Connected {
        #[serde(rename = "targetHost")]
        target_host: String,
        hosts: Vec<HostSummary>,
        descriptor: PublicDescriptor,
        #[serde(rename = "skewNotice", skip_serializing_if = "Option::is_none")]
        skew_notice: Option<SkewNotice>,
        #[serde(rename = "lastReconcile", skip_serializing_if = "Option::is_none")]
        last_reconcile: Option<ReconcileSummary>,
    },
    Disconnected {
        #[serde(rename = "targetHost", skip_serializing_if = "Option::is_none")]
        target_host: Option<String>,
        hosts: Vec<HostSummary>,
        error: BridgeError,
        #[serde(rename = "versionMismatch", skip_serializing_if = "Option::is_none")]
        version_mismatch: Option<VersionMismatchInfo>,
    },
}

/// Project a validated `HelloOk` descriptor into public GUI DTOs and optional skew notice.
pub fn build_public_descriptor(
    validated: &ValidatedDescriptor,
    generation: &str,
) -> (PublicDescriptor, Option<SkewNotice>) {
    let projection = validated.backend_projection();
    let mut disabled_methods: Vec<String> = validated
        .diagnostics()
        .iter()
        .map(|diag| diag.method.clone())
        .collect();
    for method in &projection.methods {
        if method.mutates && !method.callable && !disabled_methods.contains(&method.name) {
            disabled_methods.push(method.name.clone());
        }
    }
    disabled_methods.sort();
    disabled_methods.dedup();

    let skew_notice = (!disabled_methods.is_empty()).then(|| SkewNotice {
        kind: "write-revision-skew".into(),
        disabled_methods: disabled_methods.clone(),
        message: format!(
            "当前与目标电脑存在版本差异，部分写入已停用（{}）；只读浏览不受影响，请升级手机应用或目标电脑服务端。",
            disabled_methods.join(", ")
        ),
    });

    let descriptor = PublicDescriptor {
        interface_version: INTERFACE_VERSION,
        driver: projection.driver.to_string(),
        phase: projection.phase.to_string(),
        generation: generation.to_string(),
        catalog_digest: projection.catalog_digest,
        owner_scope: validated.owner_scope().to_string(),
        owner_name: validated.owner_name().map(str::to_string),
        daemon_version: validated.daemon_version().to_string(),
        methods: projection
            .methods
            .into_iter()
            .map(|m| ProjectedMethodDto {
                name: m.name,
                callable: m.callable,
                state: m.state,
                mutates: m.mutates,
                mode: m.mode,
            })
            .collect(),
        verified_writes: projection.verified_writes,
        capabilities: projection.capabilities,
    };
    (descriptor, skew_notice)
}

/// Convert a core write-reconciliation report into a public counter summary.
pub fn reconcile_summary(report: &ReconcileReport) -> ReconcileSummary {
    ReconcileSummary {
        settled_count: report.settled.len(),
        still_unknown_count: report.still_unknown.len(),
        skipped_unsupported_count: report.skipped_unsupported.len(),
    }
}

/// Translate `mobe_client_core::ClientError` into a sanitized `BridgeError`.
pub fn map_client_error(err: ClientError) -> BridgeError {
    match err {
        ClientError::IntroRequired { target_host } => BridgeError::not_dispatched(
            "INTRO_REQUIRED",
            format!("请先导入目标电脑 {target_host} 的引介码。"),
        ),
        ClientError::InvalidShortCode => {
            BridgeError::not_dispatched("INVALID_ARGUMENT", "配对短码必须为 8 位非零开头数字。")
        }
        ClientError::InvalidInstallationName => {
            BridgeError::not_dispatched("INVALID_ARGUMENT", "设备名称须为 1 至 64 个可见字符。")
        }
        ClientError::InvalidCarrier(msg) | ClientError::InvalidRequest(msg) => {
            BridgeError::not_dispatched("INVALID_ARGUMENT", msg)
        }
        ClientError::VersionMismatch { client, daemon } => {
            let vm = VersionMismatchInfo::from_versions(u64::from(client), u64::from(daemon));
            BridgeError {
                code: "VERSION_MISMATCH".into(),
                dispatch: "not-dispatched".into(),
                message: format!(
                    "协议主版本不兼容（手机端 v{client}，目标电脑 daemon v{daemon}）。"
                ),
                data: Some(Box::new(json!({
                    "reason": "protocol-version",
                    "client": client,
                    "daemon": daemon,
                }))),
                revoked: false,
                version_mismatch: Some(Box::new(vm)),
            }
        }
        ClientError::Wire(wire) => map_wire_error(wire),
        ClientError::MethodNotFound(method) => {
            BridgeError::not_dispatched("METHOD_NOT_FOUND", format!("未开放方法 {method}。"))
        }
        ClientError::CatalogDigestMismatch { expected, actual } => BridgeError::not_dispatched(
            "CATALOG_MISMATCH",
            format!("目录摘要不一致（预期 {expected}，实际 {actual}）。"),
        ),
        ClientError::WriteMethodDisabled(method) => BridgeError::not_dispatched(
            "WRITE_METHOD_UNVERIFIED",
            format!("写方法 {method} 已停用。"),
        ),
        ClientError::CannotResendUnknown(key) => BridgeError::unknown(
            "OPERATION_UNKNOWN",
            format!("写入结果未知（{key}），不会自动重发。"),
        ),
        ClientError::Transport(transport) => {
            BridgeError::not_dispatched("HOST_BRIDGE_TRANSPORT_ERROR", transport.to_string())
        }
        other => BridgeError::not_dispatched("CLIENT_ERROR", other.to_string()),
    }
}

/// Translate a wire-level error envelope into `BridgeError`.
pub fn map_wire_error(wire: WireError) -> BridgeError {
    let dispatch = match wire.dispatch {
        DispatchState::Dispatched => "dispatched",
        DispatchState::NotDispatched => "not-dispatched",
        DispatchState::Unknown => "unknown",
    };
    let version_mismatch = wire.protocol_version_mismatch().map(|(client, daemon)| {
        VersionMismatchInfo::from_versions(
            client.unwrap_or(u64::from(INTERFACE_VERSION)),
            daemon.unwrap_or(0),
        )
    });
    let revoked = wire.code == "CALLER_NOT_AUTHORIZED"
        && matches!(
            wire.reason(),
            Some("binding-revoked" | "binding-unknown" | "tunnel-mismatch" | "owner-changed")
        );
    BridgeError {
        code: wire.code,
        dispatch: dispatch.into(),
        message: wire.message,
        data: wire.data.map(Box::new),
        revoked,
        version_mismatch: version_mismatch.map(Box::new),
    }
}

pub(crate) fn extract_write_resource(method: &str, params: &Value) -> String {
    if let Some(conv) = params
        .get("conversationId")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    {
        return conv.to_string();
    }
    if method == "message.send" {
        if let Some(first_target) = params
            .get("to")
            .and_then(Value::as_array)
            .and_then(|arr| arr.first())
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            return first_target.to_string();
        }
    }
    "default".to_string()
}

pub(crate) fn non_empty_str(obj: &serde_json::Map<String, Value>, key: &str) -> Option<String> {
    obj.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

pub(crate) fn now_unix_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct KnownHostRecord {
    pub target_host: String,
    pub label: String,
    pub server_public: String,
    pub port: u16,
    pub paired: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub last_connected_ms: Option<i64>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct KnownHostsEnvelope {
    hosts: BTreeMap<String, KnownHostRecord>,
}

pub(crate) fn resolve_pairing_input(
    target_host_or_none: Option<&str>,
    secret_or_short_code: &str,
    hosts: &BTreeMap<String, KnownHostRecord>,
    now_ms: i64,
) -> Result<PairingCarrier, BridgeError> {
    let trimmed = secret_or_short_code.trim();
    if trimmed.starts_with('{') {
        let carrier = parse_pairing_carrier(trimmed).map_err(map_client_error)?;
        if let Some(explicit) = target_host_or_none.map(str::trim).filter(|s| !s.is_empty()) {
            if explicit != carrier.target_host {
                return Err(BridgeError::not_dispatched(
                    "INVALID_ARGUMENT",
                    "pairing carrier targetHost does not match selected host",
                ));
            }
        }
        return Ok(carrier);
    }

    let secret = if trimmed.starts_with("code:") {
        let digits = trimmed.strip_prefix("code:").unwrap_or_default();
        normalize_short_code(digits).map_err(map_client_error)?
    } else if trimmed.len() == 43
        && trimmed
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        trimmed.to_string()
    } else {
        normalize_short_code(trimmed).map_err(map_client_error)?
    };

    let target_host = match target_host_or_none.map(str::trim).filter(|s| !s.is_empty()) {
        Some(host) => host.to_string(),
        None if hosts.len() == 1 => hosts.keys().next().cloned().unwrap_or_default(),
        None if hosts.is_empty() => {
            return Err(BridgeError::not_dispatched(
                "INTRO_REQUIRED",
                "请先导入目标电脑的引介码，再输入配对码。",
            ))
        }
        None => {
            return Err(BridgeError::not_dispatched(
                "INVALID_ARGUMENT",
                "已保存多台电脑，请先选择要配对的目标电脑。",
            ))
        }
    };

    Ok(PairingCarrier {
        target_host,
        secret,
        expires_at_ms: now_ms.saturating_add(300_000),
    })
}

pub(crate) fn load_full_intro(
    hosts: &BTreeMap<String, KnownHostRecord>,
    vault: &dyn SecretVault,
    target_host: &str,
) -> Result<IntroCarrier, BridgeError> {
    let Some(record) = hosts.get(target_host) else {
        return Err(BridgeError::not_dispatched(
            "INTRO_REQUIRED",
            format!("缺少目标电脑 {target_host} 的引介码，请先导入引介码。"),
        ));
    };
    let Some(address) = vault
        .load_intro_address(target_host)
        .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?
    else {
        return Err(BridgeError::not_dispatched(
            "INTRO_REQUIRED",
            format!("安全存储中缺少目标电脑 {target_host} 的隧道地址，请重新导入引介码。"),
        ));
    };
    Ok(IntroCarrier {
        target_host: record.target_host.clone(),
        address,
        server_public: record.server_public.clone(),
        port: record.port,
    })
}

pub(crate) fn load_known_hosts<B: StoreBackend>(
    store: &B,
) -> Result<BTreeMap<String, KnownHostRecord>, BridgeError> {
    match store.load().map_err(map_client_error)? {
        Some(raw) => {
            let env: KnownHostsEnvelope = serde_json::from_value(raw)
                .map_err(|e| BridgeError::not_dispatched("STORE_CORRUPTED", e.to_string()))?;
            Ok(env.hosts)
        }
        None => Ok(BTreeMap::new()),
    }
}

pub(crate) fn save_known_hosts<B: StoreBackend>(
    store: &B,
    hosts: &BTreeMap<String, KnownHostRecord>,
) -> Result<(), BridgeError> {
    let raw = serde_json::to_value(&KnownHostsEnvelope {
        hosts: hosts.clone(),
    })
    .map_err(|e| BridgeError::not_dispatched("STORE_IO", e.to_string()))?;
    store.save(&raw).map_err(map_client_error)
}
