//! System secret storage abstraction (`SecretVault`) and cross-platform adapters.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Keeps all high-value secrets (`master_key`, per-host `bearer`, and Tailcat
//!   `address` containing embedded PSK) behind a narrow trait so iOS Keychain,
//!   AndroidKeyStore AES-256-GCM sealed storage, and host `InMemoryVault` share
//!   one contract without writing plaintext secrets to ordinary JSON files.

use std::collections::BTreeMap;
use std::fmt;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use mobe_client_core::generate_master_private;

/// Account key for the installation-scoped 32-byte X25519 master private key.
pub const MASTER_KEY_ACCOUNT: &str = "master_key";

/// Errors raised while reading, writing, or deleting protected secret items.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum VaultError {
    Io(String),
    Platform(String),
    Corrupted(String),
    Unsupported(String),
}

impl fmt::Display for VaultError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for VaultError {}

/// Narrow secret storage interface implemented by iOS Keychain, AndroidKeyStore,
/// and the in-memory host test vault.
pub trait SecretVault: Send + Sync {
    /// Return the persisted 32-byte X25519 master private key, generating and
    /// persisting one with OS CSPRNG on first installation.
    fn get_or_create_master_key(&self) -> Result<[u8; 32], VaultError>;

    /// Load the per-host pairing bearer token if present.
    fn load_bearer(&self, target_host: &str) -> Result<Option<String>, VaultError>;

    /// Store or replace the per-host pairing bearer token.
    fn store_bearer(&self, target_host: &str, bearer: &str) -> Result<(), VaultError>;

    /// Remove any stored bearer token for `target_host` (idempotent).
    fn delete_bearer(&self, target_host: &str) -> Result<(), VaultError>;

    /// Load the secret Tailcat server address (`tc...`, containing PSK) for `target_host`.
    fn load_intro_address(&self, target_host: &str) -> Result<Option<String>, VaultError>;

    /// Store or replace the secret Tailcat server address for `target_host`.
    fn store_intro_address(&self, target_host: &str, address: &str) -> Result<(), VaultError>;

    /// Remove any stored Tailcat server address for `target_host` (idempotent).
    fn delete_intro_address(&self, target_host: &str) -> Result<(), VaultError>;
}

/// Format the vault key for a host bearer token.
pub fn bearer_account_key(target_host: &str) -> String {
    format!("bearer:{target_host}")
}

/// Format the vault key for a host Tailcat introduction address.
pub fn intro_account_key(target_host: &str) -> String {
    format!("intro:{target_host}")
}

/// Thread-safe in-memory vault used by host tests; cloning shares underlying state
/// to simulate app restarts across persisted secure storage.
#[derive(Debug, Clone, Default)]
pub struct InMemoryVault {
    entries: Arc<Mutex<BTreeMap<String, Vec<u8>>>>,
}

impl InMemoryVault {
    /// Create a fresh empty in-memory vault.
    pub fn new() -> Self {
        Self::default()
    }

    /// Return true when `account` is currently stored in this vault.
    pub fn contains_account(&self, account: &str) -> bool {
        let guard = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        guard.contains_key(account)
    }

    fn load_utf8(&self, account: &str) -> Result<Option<String>, VaultError> {
        let guard = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        match guard.get(account) {
            Some(bytes) => String::from_utf8(bytes.clone())
                .map(Some)
                .map_err(|_| VaultError::Corrupted(format!("non-utf8 secret {account}"))),
            None => Ok(None),
        }
    }

    fn store_utf8(&self, account: &str, value: &str) -> Result<(), VaultError> {
        let mut guard = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        guard.insert(account.to_string(), value.as_bytes().to_vec());
        Ok(())
    }

    fn delete_entry(&self, account: &str) -> Result<(), VaultError> {
        let mut guard = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        guard.remove(account);
        Ok(())
    }
}

impl SecretVault for InMemoryVault {
    fn get_or_create_master_key(&self) -> Result<[u8; 32], VaultError> {
        let mut guard = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some(raw) = guard.get(MASTER_KEY_ACCOUNT) {
            let key: [u8; 32] = raw
                .as_slice()
                .try_into()
                .map_err(|_| VaultError::Corrupted("invalid master key length".into()))?;
            return Ok(key);
        }
        let key = generate_master_private().map_err(|err| VaultError::Platform(err.to_string()))?;
        guard.insert(MASTER_KEY_ACCOUNT.to_string(), key.to_vec());
        Ok(key)
    }

    fn load_bearer(&self, target_host: &str) -> Result<Option<String>, VaultError> {
        self.load_utf8(&bearer_account_key(target_host))
    }

    fn store_bearer(&self, target_host: &str, bearer: &str) -> Result<(), VaultError> {
        self.store_utf8(&bearer_account_key(target_host), bearer)
    }

    fn delete_bearer(&self, target_host: &str) -> Result<(), VaultError> {
        self.delete_entry(&bearer_account_key(target_host))
    }

    fn load_intro_address(&self, target_host: &str) -> Result<Option<String>, VaultError> {
        self.load_utf8(&intro_account_key(target_host))
    }

    fn store_intro_address(&self, target_host: &str, address: &str) -> Result<(), VaultError> {
        self.store_utf8(&intro_account_key(target_host), address)
    }

    fn delete_intro_address(&self, target_host: &str) -> Result<(), VaultError> {
        self.delete_entry(&intro_account_key(target_host))
    }
}

#[cfg(all(test, target_os = "macos"))]
#[test]
#[ignore = "requires a disposable macOS runner and a dedicated test service"]
fn mac_keychain_survives_reopening_without_plaintext_files() {
    let dir = tempfile::TempDir::new().unwrap();
    let open = || PlatformVault::new(dir.path().to_owned()).unwrap();
    let host = "h.aaaaaaaaaaaaaaaaaaaaaaaaaa";
    let keychain = crate::vault_ios::AppleKeychainVault::new();
    let check_empty = || {
        assert!(keychain.test_identity().unwrap().is_none());
        assert!(keychain.load_bearer(host).unwrap().is_none());
        assert!(keychain.load_intro_address(host).unwrap().is_none());
    };
    check_empty();
    let outcome = std::panic::catch_unwind(|| {
        let first = open();
        let key = first.get_or_create_master_key().unwrap();
        first.store_intro_address(host, "tcFixture").unwrap();
        first.store_bearer(host, "first").unwrap();
        first.store_bearer(host, "replacement").unwrap();
        drop(first);
        let second = open();
        assert!(
            second.get_or_create_master_key().unwrap() == key,
            "installation identity lost on reopen"
        );
        assert!(keychain.test_identity().unwrap().as_deref() == Some(key.as_slice()));
        assert!(keychain.load_intro_address(host).unwrap().as_deref() == Some("tcFixture"));
        assert!(keychain.load_bearer(host).unwrap().as_deref() == Some("replacement"));
        assert!(second.load_intro_address(host).unwrap().as_deref() == Some("tcFixture"));
        assert!(second.load_bearer(host).unwrap().as_deref() == Some("replacement"));
        for _ in 0..2 {
            second.delete_bearer(host).unwrap();
            second.delete_intro_address(host).unwrap();
        }
        assert!(keychain.load_intro_address(host).unwrap().is_none());
        assert!(keychain.load_bearer(host).unwrap().is_none());
        assert!(dir.path().read_dir().unwrap().next().is_none());
        println!("Keychain readback verified: identity, address, updated bearer");
    });
    let cleanup = [
        keychain.delete_bearer(host),
        keychain.delete_intro_address(host),
        keychain.clear_test_identity(),
    ];
    for result in cleanup {
        result.unwrap();
    }
    check_empty();
    println!("Disposable Keychain service verified empty");
    if let Err(payload) = outcome {
        std::panic::resume_unwind(payload);
    }
}

/// Apple Keychain and AndroidKeyStore are mandatory on supported app targets.
pub struct PlatformVault {
    #[cfg(any(target_os = "ios", target_os = "macos"))]
    inner: crate::vault_ios::AppleKeychainVault,
    #[cfg(target_os = "android")]
    inner: crate::vault_android::AndroidKeystoreVault,
    #[cfg(not(any(target_os = "ios", target_os = "macos", target_os = "android")))]
    inner: InMemoryVault,
}

impl PlatformVault {
    /// Construct the platform-appropriate vault rooted at `app_data_dir`.
    pub fn new(app_data_dir: PathBuf) -> Result<Self, VaultError> {
        #[cfg(any(target_os = "ios", target_os = "macos"))]
        {
            let _ = app_data_dir;
            Ok(Self {
                inner: crate::vault_ios::AppleKeychainVault::new(),
            })
        }
        #[cfg(target_os = "android")]
        {
            Ok(Self {
                inner: crate::vault_android::AndroidKeystoreVault::new(app_data_dir)?,
            })
        }
        #[cfg(not(any(target_os = "ios", target_os = "macos", target_os = "android")))]
        {
            let _ = app_data_dir;
            Ok(Self {
                inner: InMemoryVault::new(),
            })
        }
    }
}

impl SecretVault for PlatformVault {
    fn get_or_create_master_key(&self) -> Result<[u8; 32], VaultError> {
        self.inner.get_or_create_master_key()
    }

    fn load_bearer(&self, target_host: &str) -> Result<Option<String>, VaultError> {
        self.inner.load_bearer(target_host)
    }

    fn store_bearer(&self, target_host: &str, bearer: &str) -> Result<(), VaultError> {
        self.inner.store_bearer(target_host, bearer)
    }

    fn delete_bearer(&self, target_host: &str) -> Result<(), VaultError> {
        self.inner.delete_bearer(target_host)
    }

    fn load_intro_address(&self, target_host: &str) -> Result<Option<String>, VaultError> {
        self.inner.load_intro_address(target_host)
    }

    fn store_intro_address(&self, target_host: &str, address: &str) -> Result<(), VaultError> {
        self.inner.store_intro_address(target_host, address)
    }

    fn delete_intro_address(&self, target_host: &str) -> Result<(), VaultError> {
        self.inner.delete_intro_address(target_host)
    }
}
