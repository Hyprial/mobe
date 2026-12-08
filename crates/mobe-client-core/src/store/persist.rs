//! Checksummed atomic JSON file storage and in-memory test backend.
//!
//! Wraps payloads in `{ schemaVersion: 1, sha256, payload }` where `sha256`
//! covers canonical JSON of `payload`. Saves write to a sibling temp file,
//! `sync_all`, atomically swap via `rename`, and mirror to `.bak`.

use std::fs::{self, File, OpenOptions};
use std::io::Write;
#[cfg(unix)]
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::keys::{canonical_json, sha256_hex};
use crate::store::StoreBackend;
use crate::ClientError;

/// Current on-disk envelope schema version.
pub const STORE_SCHEMA_VERSION: u32 = 1;

static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct StoreEnvelope {
    schema_version: u32,
    sha256: String,
    payload: Value,
}

/// Crash-safe JSON file backend with SHA-256 verification and backup recovery.
#[derive(Debug)]
pub struct AtomicJsonStore {
    path: PathBuf,
    recovered_from_backup: AtomicBool,
}

impl AtomicJsonStore {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            recovered_from_backup: AtomicBool::new(false),
        }
    }

    pub fn backup_path(&self) -> PathBuf {
        let mut os = self.path.as_os_str().to_os_string();
        os.push(".bak");
        PathBuf::from(os)
    }

    pub fn last_recovered_from_backup(&self) -> bool {
        self.recovered_from_backup.load(Ordering::SeqCst)
    }
}

impl StoreBackend for AtomicJsonStore {
    fn load(&self) -> Result<Option<Value>, ClientError> {
        self.recovered_from_backup.store(false, Ordering::SeqCst);
        let backup = self.backup_path();
        if !self.path.exists() && !backup.exists() {
            return Ok(None);
        }
        match read_and_verify(&self.path) {
            Ok(payload) => Ok(Some(payload)),
            Err(primary_err) => {
                if backup.exists() {
                    if let Ok(payload) = read_and_verify(&backup) {
                        self.recovered_from_backup.store(true, Ordering::SeqCst);
                        return Ok(Some(payload));
                    }
                }
                Err(primary_err)
            }
        }
    }

    fn save(&self, value: &Value) -> Result<(), ClientError> {
        if let Some(parent) = self.path.parent().filter(|p| !p.as_os_str().is_empty()) {
            create_private_dir_all(parent).map_err(|e| ClientError::StoreIo(e.to_string()))?;
        }
        let canon = canonical_json(value)?;
        let env = StoreEnvelope {
            schema_version: STORE_SCHEMA_VERSION,
            sha256: sha256_hex(canon.as_bytes()),
            payload: value.clone(),
        };
        let bytes = serde_json::to_vec(&env).map_err(|e| ClientError::StoreIo(e.to_string()))?;
        write_atomic(&self.path, &bytes)?;
        write_atomic(&self.backup_path(), &bytes)
    }
}

fn read_and_verify(path: &Path) -> Result<Value, ClientError> {
    let raw = fs::read_to_string(path).map_err(|e| ClientError::StoreIo(e.to_string()))?;
    let env: StoreEnvelope =
        serde_json::from_str(&raw).map_err(|e| ClientError::StoreCorrupted(e.to_string()))?;
    if env.schema_version != STORE_SCHEMA_VERSION {
        return Err(ClientError::StoreCorrupted(
            "schema version mismatch".into(),
        ));
    }
    let canon = canonical_json(&env.payload)?;
    if sha256_hex(canon.as_bytes()) != env.sha256 {
        return Err(ClientError::StoreCorrupted("checksum mismatch".into()));
    }
    Ok(env.payload)
}

fn create_private_dir_all(dir: &Path) -> std::io::Result<()> {
    #[cfg(unix)]
    {
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)
    }
    #[cfg(not(unix))]
    {
        fs::create_dir_all(dir)
    }
}

fn open_private_temp(path: &Path) -> std::io::Result<File> {
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    opts.mode(0o600);
    let file = opts.open(path)?;
    #[cfg(unix)]
    file.set_permissions(fs::Permissions::from_mode(0o600))?;
    Ok(file)
}

fn write_atomic(target: &Path, bytes: &[u8]) -> Result<(), ClientError> {
    let seq = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let mut tmp_os = target.as_os_str().to_os_string();
    tmp_os.push(format!(".tmp.{}.{seq}", std::process::id()));
    let tmp = PathBuf::from(tmp_os);
    let res = open_private_temp(&tmp)
        .and_then(|mut f| {
            f.write_all(bytes)?;
            f.sync_all()
        })
        .map_err(|e| ClientError::StoreIo(e.to_string()));
    if res.is_err() {
        let _ = fs::remove_file(&tmp);
        return res;
    }
    if let Err(err) = fs::rename(&tmp, target) {
        let _ = fs::remove_file(&tmp);
        return Err(ClientError::StoreIo(err.to_string()));
    }
    #[cfg(unix)]
    if let Some(parent) = target.parent().filter(|p| !p.as_os_str().is_empty()) {
        if let Ok(dir) = File::open(parent) {
            let _ = dir.sync_all();
        }
    }
    Ok(())
}

/// Thread-safe in-memory [`StoreBackend`] with optional failure injection.
#[derive(Debug, Default)]
pub struct InMemoryStore {
    state: Mutex<Option<Value>>,
    fail_next_save: AtomicBool,
}

impl InMemoryStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn fail_next_save(&self, fail: bool) {
        self.fail_next_save.store(fail, Ordering::SeqCst);
    }
}

impl StoreBackend for InMemoryStore {
    fn load(&self) -> Result<Option<Value>, ClientError> {
        Ok(self
            .state
            .lock()
            .map_err(|_| ClientError::StoreIo("poisoned".into()))?
            .clone())
    }

    fn save(&self, value: &Value) -> Result<(), ClientError> {
        if self.fail_next_save.swap(false, Ordering::SeqCst) {
            return Err(ClientError::StoreIo("injected save failure".into()));
        }
        *self
            .state
            .lock()
            .map_err(|_| ClientError::StoreIo("poisoned".into()))? = Some(value.clone());
        Ok(())
    }
}
