//! Bounded schema-1 wheel receipt parsing and installed interpreter resolution.
//!
//! Install receipt contract (`contract/cli/README.md`):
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

#[derive(Debug)]
pub(crate) enum ResolveError {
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
) -> Result<PathBuf, ResolveError> {
    if let Some(tool_dir) = parse_tool_dir(&read_bounded(receipt_path)?)? {
        let interpreter = tool_interpreter(&tool_dir);
        if !executable_file(&interpreter) {
            return Err(ResolveError::InvalidInterpreter(interpreter));
        }
        return Ok(interpreter);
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
            return Ok(interpreter);
        }
    }
    Err(ResolveError::NoUsableInterpreter)
}

fn parse_tool_dir(bytes: &[u8]) -> Result<Option<PathBuf>, ResolveError> {
    let record: Value = serde_json::from_slice(bytes)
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
        if text.is_empty() || text.contains('\0') || text.chars().count() > MAX_FIELD_CHARS {
            return Err(ResolveError::MalformedReceipt("tool_dir"));
        }
        let tool_dir = PathBuf::from(text);
        validate_absolute_directory(&tool_dir)
            .map_err(|_| ResolveError::InvalidToolDirectory(tool_dir.clone()))?;
        return Ok(Some(tool_dir));
    }
    Ok(None)
}

fn read_bounded(path: &Path) -> Result<Vec<u8>, ResolveError> {
    let file = match fs::File::open(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            return match fs::symlink_metadata(path) {
                Ok(_) => Err(ResolveError::MalformedReceipt("file")),
                Err(error) => Err(ResolveError::Io(error)),
            };
        }
        result => result?,
    };
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err(ResolveError::MalformedReceipt("file"));
    }
    if metadata.len() > MAX_RECEIPT_BYTES {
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

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn receipt_contract_shared_with_python() {
        let fixtures: Value = serde_json::from_str(include_str!(
            "../../../../../contract/cli/install-receipt-fixtures.json"
        ))
        .unwrap();
        let root = tempdir().unwrap();
        let tools = root.path().join("tools");
        for case in fixtures["cases"].as_array().unwrap() {
            let mut record = fixtures["legacy"].clone();
            if let Some(schema) = case.get("schema") {
                record["schema"] = schema.clone();
            }
            if let Some(overrides) = case["install"].as_object() {
                for (key, value) in overrides {
                    record["install"][key] = value.clone();
                }
            }
            if let Some(path) = record["install"]["tool_dir"].as_str() {
                record["install"]["tool_dir"] =
                    path.replace("$TOOL_DIR", &tools.to_string_lossy()).into();
            }
            let bytes = serde_json::to_vec(&record).unwrap();
            assert_eq!(
                Some(parse_tool_dir(&bytes).is_ok()),
                case["valid"].as_bool(),
                "{}",
                case["name"]
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn legacy_receipt_resolves_only_the_three_tool_locations_in_order() {
        use std::os::unix::fs::PermissionsExt;

        let root = tempdir().unwrap();
        let receipt = root.path().join("install.json");
        let fixtures: Value = serde_json::from_str(include_str!(
            "../../../../../contract/cli/install-receipt-fixtures.json"
        ))
        .unwrap();
        fs::write(&receipt, serde_json::to_vec(&fixtures["legacy"]).unwrap()).unwrap();
        let explicit = root.path().join("tools");
        let xdg = root.path().join("data");
        let home = root.path().join("home");
        let interpreters = [
            tool_interpreter(&explicit),
            tool_interpreter(&xdg.join("uv/tools")),
            tool_interpreter(&home.join(".local/share/uv/tools")),
        ];
        for path in &interpreters {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, "").unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        }
        for path in interpreters {
            assert_eq!(
                resolve_install(&receipt, Some(&explicit), Some(&xdg), Some(&home)).unwrap(),
                path
            );
            fs::remove_file(path).unwrap();
        }
        assert!(matches!(
            resolve_install(&receipt, Some(Path::new("tools")), Some(&xdg), Some(&home)),
            Err(ResolveError::NoUsableInterpreter)
        ));
    }
}
