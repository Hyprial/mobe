//! Bounded schema-1 wheel receipt parsing and installed interpreter resolution.
//!
//! Decisions (desktop shared-install plan section 5):
//! - A present absolute `install.tool_dir` is authoritative and never falls back
//!   after validation or interpreter checks fail. Normal uv interpreter symlinks
//!   are followed, while parent and current-directory components are rejected.
//! - Legacy receipts try only absolute `UV_TOOL_DIR`, `XDG_DATA_HOME/uv/tools`,
//!   and `<user home>/.local/share/uv/tools`, in that order. No PATH or bundled
//!   interpreter is consulted. All environment values arrive as explicit inputs.

use serde_json::Value;
use std::fmt;
use std::fs;
use std::io::{self, Read};
use std::path::{Component, Path, PathBuf};

const MAX_RECEIPT_BYTES: u64 = 64 * 1024;
const MAX_FIELD_CHARS: usize = 1024;

pub(crate) struct ResolvedInstall {
    pub(crate) installed_version: String,
    pub(crate) tool_dir: PathBuf,
    pub(crate) interpreter: PathBuf,
}

#[derive(Debug)]
pub enum ResolveError {
    Io(io::Error),
    ReceiptTooLarge,
    MalformedReceipt(&'static str),
    InvalidToolDirectory(PathBuf),
    InvalidInterpreter(PathBuf),
    NoUsableInterpreter,
}

impl fmt::Display for ResolveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(f, "could not read the mobe install receipt: {error}"),
            Self::ReceiptTooLarge => f.write_str("the mobe install receipt is too large"),
            Self::MalformedReceipt(field) => {
                write!(f, "the mobe install receipt has an invalid {field}")
            }
            Self::InvalidToolDirectory(path) => {
                write!(
                    f,
                    "the receipt tool directory is not a clean absolute path: {path:?}"
                )
            }
            Self::InvalidInterpreter(path) => {
                write!(
                    f,
                    "the installed mobe interpreter is not executable: {path:?}"
                )
            }
            Self::NoUsableInterpreter => {
                f.write_str("no installed mobe interpreter was found in the receipt locations")
            }
        }
    }
}

impl std::error::Error for ResolveError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            _ => None,
        }
    }
}

impl From<io::Error> for ResolveError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

pub(crate) fn resolve_install(
    receipt_path: &Path,
    uv_tool_dir: Option<&Path>,
    xdg_data_home: Option<&Path>,
    user_home: Option<&Path>,
) -> Result<ResolvedInstall, ResolveError> {
    let bytes = read_bounded(receipt_path)?;
    let record: Value = serde_json::from_slice(&bytes)
        .map_err(|_| ResolveError::MalformedReceipt("JSON document"))?;
    let object = record
        .as_object()
        .ok_or(ResolveError::MalformedReceipt("top-level object"))?;
    if object.get("schema").and_then(Value::as_u64) != Some(1) {
        return Err(ResolveError::MalformedReceipt("schema"));
    }
    let install = object
        .get("install")
        .and_then(Value::as_object)
        .ok_or(ResolveError::MalformedReceipt("install"))?;
    if required_string(install, "method")? != "wheel" {
        return Err(ResolveError::MalformedReceipt("method"));
    }
    if !matches!(
        required_string(install, "track")?,
        "stable" | "nightly" | "internal"
    ) {
        return Err(ResolveError::MalformedReceipt("track"));
    }
    let installed_version = required_string(install, "installed_version")?.to_owned();
    for field in ["installed_version", "wheel_asset_name"] {
        let value = required_string(install, field)?;
        if value.chars().count() > MAX_FIELD_CHARS
            || !value
                .chars()
                .all(|character| character.is_ascii_alphanumeric() || ".!+_-".contains(character))
        {
            return Err(ResolveError::MalformedReceipt(field));
        }
    }
    let digest = required_string(install, "wheel_sha256")?;
    if digest.len() != 64 || !digest.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(ResolveError::MalformedReceipt("wheel_sha256"));
    }

    if let Some(value) = install.get("tool_dir") {
        let text = value
            .as_str()
            .ok_or(ResolveError::MalformedReceipt("tool_dir"))?;
        if text.is_empty() || text.chars().count() > MAX_FIELD_CHARS {
            return Err(ResolveError::MalformedReceipt("tool_dir"));
        }
        let tool_dir = PathBuf::from(text);
        validate_absolute_directory(&tool_dir)
            .map_err(|_| ResolveError::InvalidToolDirectory(tool_dir.clone()))?;
        let interpreter = tool_interpreter(&tool_dir);
        if !executable_file(&interpreter) {
            return Err(ResolveError::InvalidInterpreter(interpreter));
        }
        return Ok(ResolvedInstall {
            installed_version,
            tool_dir,
            interpreter,
        });
    }

    let explicit = uv_tool_dir.map(Path::to_path_buf);
    let xdg = xdg_data_home.map(|path| path.join("uv/tools"));
    let conventional = user_home.map(|path| path.join(".local/share/uv/tools"));
    for candidate in [explicit, xdg, conventional].into_iter().flatten() {
        if validate_absolute_directory(&candidate).is_err() {
            continue;
        }
        let interpreter = tool_interpreter(&candidate);
        if executable_file(&interpreter) {
            return Ok(ResolvedInstall {
                installed_version,
                tool_dir: candidate,
                interpreter,
            });
        }
    }
    Err(ResolveError::NoUsableInterpreter)
}

pub(crate) fn resolve_interpreter(
    receipt_path: &Path,
    uv_tool_dir: Option<&Path>,
    xdg_data_home: Option<&Path>,
    user_home: Option<&Path>,
) -> Result<PathBuf, ResolveError> {
    resolve_install(receipt_path, uv_tool_dir, xdg_data_home, user_home)
        .map(|install| install.interpreter)
}

fn read_bounded(path: &Path) -> Result<Vec<u8>, ResolveError> {
    let file = fs::File::open(path)?;
    if file.metadata()?.len() > MAX_RECEIPT_BYTES {
        return Err(ResolveError::ReceiptTooLarge);
    }
    let mut bytes = Vec::new();
    file.take(MAX_RECEIPT_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_RECEIPT_BYTES {
        return Err(ResolveError::ReceiptTooLarge);
    }
    Ok(bytes)
}

fn required_string<'a>(
    install: &'a serde_json::Map<String, Value>,
    field: &'static str,
) -> Result<&'a str, ResolveError> {
    install
        .get(field)
        .and_then(Value::as_str)
        .filter(|value| !value.is_empty())
        .ok_or(ResolveError::MalformedReceipt(field))
}

fn validate_absolute_directory(path: &Path) -> Result<(), ()> {
    if path.as_os_str().is_empty() || !path.is_absolute() {
        return Err(());
    }
    if path
        .components()
        .any(|component| matches!(component, Component::ParentDir | Component::CurDir))
    {
        return Err(());
    }
    Ok(())
}

#[cfg(not(windows))]
fn tool_interpreter(tool_dir: &Path) -> PathBuf {
    tool_dir.join("mobe/bin/python")
}

#[cfg(windows)]
fn tool_interpreter(tool_dir: &Path) -> PathBuf {
    tool_dir.join("mobe/Scripts/python.exe")
}

#[cfg(not(windows))]
fn executable_file(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;

    fs::metadata(path)
        .map(|metadata| metadata.is_file() && metadata.permissions().mode() & 0o111 != 0)
        .unwrap_or(false)
}

#[cfg(windows)]
fn executable_file(path: &Path) -> bool {
    fs::metadata(path)
        .map(|metadata| metadata.is_file())
        .unwrap_or(false)
}
