//! Private, bounded, atomic shell-bootstrap bookkeeping for the process slice.
//!
//! Decisions (desktop shared-install plan section 4):
//! - A missing file means `Missing`; only installing, installed, and ready are
//!   serialized. Schema mismatches, unknown fields, malformed paths, excessive
//!   input, non-private Unix files, and non-regular files fail closed.
//! - Writes use a unique same-directory temporary file, mode 0600, and rename.
//!   The state is shell bookkeeping only, never another install receipt or mobe
//!   business-state database. No process-global environment is read here.

use super::BootstrapState;
use serde::{Deserialize, Serialize};
use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

const STATE_SCHEMA: u32 = 1;
const MAX_STATE_BYTES: u64 = 16 * 1024;
static TEMP_SEQUENCE: AtomicU64 = AtomicU64::new(0);

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct BootstrapRecord {
    pub(crate) state: BootstrapState,
    pub(crate) home: PathBuf,
    pub(crate) tool_dir: PathBuf,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct StoredRecord {
    schema: u32,
    state: StoredState,
    home: PathBuf,
    tool_dir: PathBuf,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum StoredState {
    Installing,
    Installed,
    Ready,
}

#[derive(Debug)]
pub(crate) enum StateError {
    Io(io::Error),
    TooLarge,
    Malformed,
    InvalidPath(&'static str),
    NotPrivate,
    MissingState,
    TemporarilyUnavailable,
}

impl fmt::Display for StateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(f, "shell bootstrap state I/O failed: {error}"),
            Self::TooLarge => f.write_str("shell bootstrap state is too large"),
            Self::Malformed => f.write_str("shell bootstrap state is malformed or conflicting"),
            Self::InvalidPath(field) => {
                write!(f, "shell bootstrap state has an invalid {field}")
            }
            Self::NotPrivate => f.write_str("shell bootstrap state is not a private regular file"),
            Self::MissingState => f.write_str("missing state cannot be written as a shell record"),
            Self::TemporarilyUnavailable => {
                f.write_str("a unique shell bootstrap temporary file could not be allocated")
            }
        }
    }
}

impl std::error::Error for StateError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            _ => None,
        }
    }
}

impl From<io::Error> for StateError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

pub(crate) fn read_state(path: &Path) -> Result<Option<BootstrapRecord>, StateError> {
    let file = match open_state(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(StateError::Io(error)),
    };
    validate_open_file(&file)?;
    let mut bytes = Vec::new();
    file.take(MAX_STATE_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_STATE_BYTES {
        return Err(StateError::TooLarge);
    }
    let stored: StoredRecord = serde_json::from_slice(&bytes).map_err(|_| StateError::Malformed)?;
    if stored.schema != STATE_SCHEMA {
        return Err(StateError::Malformed);
    }
    validate_absolute(&stored.home, "home")?;
    validate_absolute(&stored.tool_dir, "tool_dir")?;
    Ok(Some(BootstrapRecord {
        state: match stored.state {
            StoredState::Installing => BootstrapState::Installing,
            StoredState::Installed => BootstrapState::Installed,
            StoredState::Ready => BootstrapState::Ready,
        },
        home: stored.home,
        tool_dir: stored.tool_dir,
    }))
}

pub(crate) fn write_state(path: &Path, record: &BootstrapRecord) -> Result<(), StateError> {
    if record.state == BootstrapState::Missing {
        return Err(StateError::MissingState);
    }
    validate_absolute(&record.home, "home")?;
    validate_absolute(&record.tool_dir, "tool_dir")?;
    let stored = StoredRecord {
        schema: STATE_SCHEMA,
        state: match record.state {
            BootstrapState::Installing => StoredState::Installing,
            BootstrapState::Installed => StoredState::Installed,
            BootstrapState::Ready => StoredState::Ready,
            BootstrapState::Missing => return Err(StateError::MissingState),
        },
        home: record.home.clone(),
        tool_dir: record.tool_dir.clone(),
    };
    let mut bytes = serde_json::to_vec(&stored).map_err(|_| StateError::Malformed)?;
    bytes.push(b'\n');
    if bytes.len() as u64 > MAX_STATE_BYTES {
        return Err(StateError::TooLarge);
    }
    let parent = path.parent().ok_or(StateError::InvalidPath("state file"))?;
    fs::create_dir_all(parent)?;
    let (temporary, mut file) = create_temporary(path, parent)?;
    let result = (|| -> Result<(), StateError> {
        file.write_all(&bytes)?;
        file.sync_all()?;
        drop(file);
        fs::rename(&temporary, path)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

fn open_state(path: &Path) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    options.open(path)
}

fn validate_open_file(file: &File) -> Result<(), StateError> {
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err(StateError::NotPrivate);
    }
    if metadata.len() > MAX_STATE_BYTES {
        return Err(StateError::TooLarge);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if metadata.permissions().mode() & 0o077 != 0 {
            return Err(StateError::NotPrivate);
        }
    }
    Ok(())
}

fn create_temporary(path: &Path, parent: &Path) -> Result<(PathBuf, File), StateError> {
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(StateError::InvalidPath("state file"))?;
    for _ in 0..32 {
        let sequence = TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let temporary = parent.join(format!(".{name}.{}.{}.tmp", std::process::id(), sequence));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.open(&temporary) {
            Ok(file) => return Ok((temporary, file)),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(StateError::Io(error)),
        }
    }
    Err(StateError::TemporarilyUnavailable)
}

fn validate_absolute(path: &Path, field: &'static str) -> Result<(), StateError> {
    if path.as_os_str().is_empty()
        || !path.is_absolute()
        || path
            .components()
            .any(|component| matches!(component, Component::CurDir | Component::ParentDir))
    {
        return Err(StateError::InvalidPath(field));
    }
    Ok(())
}
