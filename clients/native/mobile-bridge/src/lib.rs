//! Narrow mobile shell bridge over `mobe-client-core` and WP5 `mobe-tailcat-mobile`.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Decouples mobile pairing, multi-host session control, OS secret vaulting,
//!   and WP5 Tailcat transport adaptation from Tauri WebView APIs so the full
//!   lifecycle runs under host unit and integration tests without a WebView.
//! - Secrets (`master_private`, per-host `bearer`, and Tailcat `address` with
//!   embedded PSK) live exclusively in `SecretVault` and are never written to
//!   `known-hosts.json` or serialized into `ShellState`.

pub mod controller;
pub mod tailcat_transport;
pub mod types;
pub mod vault;
pub mod vault_android;
pub mod vault_ios;

pub use controller::{MobileController, MobileControllerConfig};
pub use mobe_client_core::AtomicJsonStore;
pub use tailcat_transport::{format_master_private_key, map_tailcat_error};
#[cfg(feature = "native-tailcat")]
pub use tailcat_transport::{TailcatMobileClient, TailcatMobileStream, TailcatMobileTransport};
pub use types::{
    BridgeError, HostSummary, ProjectedMethodDto, PublicDescriptor, ReconcileSummary, ShellState,
    SkewNotice, UpgradeSide, VersionMismatchInfo,
};
pub use vault::{InMemoryVault, PlatformVault, SecretVault, VaultError};
