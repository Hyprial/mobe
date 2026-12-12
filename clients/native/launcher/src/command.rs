//! Which installed or bundled program the shell starts as `mobe gui`.
//!
//! Decisions (desktop shared-install plan section 5; retained OD-11):
//! - A non-empty `MOBE_SHELL_LAUNCHER` wins before receipt parsing or bundled
//!   runtime lookup and receives no interpreter prefix. It is the explicit
//!   development/test trust override.
//! - macOS bounded receipt resolution selects an absolute installed tool
//!   interpreter, launched with exactly `-I -m mobe.cli` before fixed GUI args.
//! - Windows and Linux select `<resources>/runtime/python.exe` or
//!   `<resources>/runtime/bin/python3.12` respectively, with the same isolated
//!   module prefix. A missing runtime is a typed error, never a PATH fallback.
//! - Missing or malformed macOS receipts and unusable interpreters fail closed.
//!   Resolution has no process-global environment reads.
//! - A command carries environment changes (`home::app_environment`) applied by
//!   the child layer without mutating the shell's own process environment.

use crate::bootstrap::receipt::resolve_interpreter;
pub use crate::bootstrap::receipt::ResolveError;
use crate::home::EnvChange;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};

#[cfg(windows)]
pub const RUNTIME_INTERPRETER: &str = "runtime\\python.exe";
#[cfg(not(windows))]
pub const RUNTIME_INTERPRETER: &str = "runtime/bin/python3.12";
pub const INSTALLED_PREFIX: &[&str] = &["-I", "-m", "mobe.cli"];
pub const RUNTIME_PREFIX: &[&str] = INSTALLED_PREFIX;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LaunchCommand {
    program: PathBuf,
    prefix: Vec<OsString>,
    environment: Vec<EnvChange>,
}

impl LaunchCommand {
    pub fn new(program: impl Into<PathBuf>) -> Self {
        Self {
            program: program.into(),
            prefix: Vec::new(),
            environment: Vec::new(),
        }
    }

    pub fn with_prefix<I, S>(mut self, prefix: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<OsStr>,
    {
        self.prefix = prefix
            .into_iter()
            .map(|value| value.as_ref().to_owned())
            .collect();
        self
    }

    pub fn with_environment(mut self, changes: Vec<EnvChange>) -> Self {
        self.environment = changes;
        self
    }

    pub fn environment(&self) -> &[EnvChange] {
        &self.environment
    }

    pub fn program(&self) -> &Path {
        &self.program
    }

    pub fn prefix(&self) -> &[OsString] {
        &self.prefix
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NoRuntime;

impl std::fmt::Display for NoRuntime {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(
            "no bundled runtime was found and MOBE_SHELL_LAUNCHER is not set; \
             this build cannot start mobe gui",
        )
    }
}

impl std::error::Error for NoRuntime {}

pub fn resolve_bundled_command(
    launcher_override: Option<&OsStr>,
    resource_dir: Option<&Path>,
) -> Result<LaunchCommand, NoRuntime> {
    if let Some(program) = launcher_override.filter(|value| !value.is_empty()) {
        return Ok(LaunchCommand::new(program));
    }
    let interpreter = resource_dir
        .map(|dir| dir.join(RUNTIME_INTERPRETER))
        .filter(|path| path.is_file())
        .ok_or(NoRuntime)?;
    Ok(LaunchCommand::new(interpreter).with_prefix(RUNTIME_PREFIX))
}

pub fn resolve_command(
    launcher_override: Option<&OsStr>,
    receipt_path: &Path,
    uv_tool_dir: Option<&Path>,
    xdg_data_home: Option<&Path>,
    user_home: Option<&Path>,
) -> Result<LaunchCommand, ResolveError> {
    if let Some(program) = launcher_override.filter(|value| !value.is_empty()) {
        return Ok(LaunchCommand::new(program));
    }
    let interpreter = resolve_interpreter(receipt_path, uv_tool_dir, xdg_data_home, user_home)?;
    Ok(LaunchCommand::new(interpreter).with_prefix(INSTALLED_PREFIX))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    fn write_receipt(receipt: &Path, tool_dir: Option<&Path>) {
        fs::create_dir_all(receipt.parent().unwrap()).unwrap();
        let mut install = serde_json::json!({
            "track": "stable",
            "method": "wheel",
            "installed_version": "0.5.6",
            "wheel_asset_name": "mobe-0.5.6-py3-none-any.whl",
            "wheel_sha256": "a".repeat(64),
        });
        if let Some(tool_dir) = tool_dir {
            install["tool_dir"] = tool_dir.to_string_lossy().into_owned().into();
        }
        fs::write(
            receipt,
            serde_json::to_vec(&serde_json::json!({
                "schema": 1,
                "install": install,
            }))
            .unwrap(),
        )
        .unwrap();
    }

    fn resolve(
        receipt: &Path,
        uv_tool_dir: Option<&Path>,
        xdg_data_home: Option<&Path>,
        user_home: Option<&Path>,
    ) -> Result<LaunchCommand, Box<dyn std::error::Error>> {
        resolve_command(None, receipt, uv_tool_dir, xdg_data_home, user_home)
            .map_err(|error| Box::new(error) as Box<dyn std::error::Error>)
    }

    #[cfg(unix)]
    fn interpreter(tool_dir: &Path) -> PathBuf {
        tool_dir.join("mobe/bin/python")
    }

    #[cfg(unix)]
    fn create_interpreter(tool_dir: &Path) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;

        let path = interpreter(tool_dir);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, "").unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
        path
    }

    #[test]
    fn override_wins_before_an_invalid_receipt_and_has_no_prefix() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("config/mobe/install.json");
        fs::create_dir_all(receipt.parent().unwrap()).unwrap();
        fs::write(&receipt, "not JSON").unwrap();
        let command = resolve_command(
            Some(OsStr::new("/opt/fake-mobe")),
            &receipt,
            Some(Path::new("relative/uv-tools")),
            None,
            None,
        )
        .unwrap();
        assert_eq!(command.program(), Path::new("/opt/fake-mobe"));
        assert!(command.prefix().is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn valid_receipt_tool_dir_runs_the_absolute_installed_interpreter_isolated() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("config/mobe/install.json");
        let tool_dir = dir.path().join("uv-tools");
        let installed = create_interpreter(&tool_dir);
        write_receipt(&receipt, Some(&tool_dir));
        let command = resolve(&receipt, None, None, None).unwrap();
        assert_eq!(command.program(), installed);
        assert!(command.program().is_absolute());
        assert_eq!(command.prefix(), ["-I", "-m", "mobe.cli"]);
    }

    #[cfg(unix)]
    #[test]
    fn empty_override_is_unset_and_uses_the_receipt() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        let tool_dir = dir.path().join("tools");
        let installed = create_interpreter(&tool_dir);
        write_receipt(&receipt, Some(&tool_dir));
        let command = resolve_command(Some(OsStr::new("")), &receipt, None, None, None).unwrap();
        assert_eq!(command.program(), installed);
    }

    #[cfg(unix)]
    #[test]
    fn valid_old_receipt_uses_only_the_three_conventional_locations_in_order() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        write_receipt(&receipt, None);
        let explicit = dir.path().join("explicit-tools");
        let data_home = dir.path().join("xdg-data");
        let user_home = dir.path().join("user-home");

        let explicit_python = create_interpreter(&explicit);
        create_interpreter(&data_home.join("uv/tools"));
        create_interpreter(&user_home.join(".local/share/uv/tools"));
        let command = resolve(
            &receipt,
            Some(&explicit),
            Some(&data_home),
            Some(&user_home),
        )
        .unwrap();
        assert_eq!(command.program(), explicit_python);

        let xdg_python = interpreter(&data_home.join("uv/tools"));
        let command = resolve(&receipt, None, Some(&data_home), Some(&user_home)).unwrap();
        assert_eq!(command.program(), xdg_python);

        let default_python = interpreter(&user_home.join(".local/share/uv/tools"));
        let command = resolve(&receipt, None, None, Some(&user_home)).unwrap();
        assert_eq!(command.program(), default_python);
    }

    #[cfg(unix)]
    #[test]
    fn relative_uv_tool_dir_is_not_a_legacy_fallback() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        write_receipt(&receipt, None);
        assert!(resolve(&receipt, Some(Path::new("relative/tools")), None, None).is_err());
    }

    #[test]
    fn malformed_receipt_fails_closed() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        fs::write(&receipt, "{not JSON").unwrap();
        assert!(resolve(&receipt, None, None, None).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn invalid_receipt_fields_fail_closed_even_with_a_resolvable_interpreter() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        let tool_dir = dir.path().join("tools");
        create_interpreter(&tool_dir);
        for (label, pointer, invalid) in [
            ("schema", "/schema", serde_json::json!(2)),
            ("method", "/install/method", serde_json::json!("script")),
            ("track", "/install/track", serde_json::json!("unknown")),
            (
                "digest",
                "/install/wheel_sha256",
                serde_json::json!("not-a-digest"),
            ),
            ("tool_dir", "/install/tool_dir", serde_json::json!(42)),
        ] {
            write_receipt(&receipt, Some(&tool_dir));
            let mut record: serde_json::Value =
                serde_json::from_slice(&fs::read(&receipt).unwrap()).unwrap();
            *record.pointer_mut(pointer).unwrap() = invalid;
            fs::write(&receipt, serde_json::to_vec(&record).unwrap()).unwrap();
            assert!(resolve(&receipt, None, None, None).is_err(), "{label}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn relative_or_traversing_receipt_tool_dir_fails_closed() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        let tool_dir = dir.path().join("tools");
        create_interpreter(&tool_dir);
        for candidate in [
            PathBuf::from("relative/tools"),
            tool_dir.join("..").join("tools"),
        ] {
            write_receipt(&receipt, Some(&candidate));
            assert!(
                resolve(&receipt, None, None, None).is_err(),
                "{candidate:?}"
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn missing_or_non_executable_receipt_interpreter_fails_closed_without_legacy_fallback() {
        let dir = tempdir().unwrap();
        let receipt = dir.path().join("install.json");
        let tool_dir = dir.path().join("tools");
        let legacy = dir.path().join("legacy");
        create_interpreter(&legacy);
        write_receipt(&receipt, Some(&tool_dir));
        assert!(resolve(&receipt, Some(&legacy), None, None).is_err());

        let installed = interpreter(&tool_dir);
        fs::create_dir_all(installed.parent().unwrap()).unwrap();
        fs::write(&installed, "").unwrap();
        assert!(resolve(&receipt, Some(&legacy), None, None).is_err());
    }

    #[test]
    fn no_receipt_is_an_error_and_never_a_path_python_lookup() {
        let dir = tempdir().unwrap();
        let missing = dir.path().join("missing/install.json");
        assert!(resolve(&missing, None, None, None).is_err());
    }

    #[test]
    fn bundled_override_wins_before_a_missing_runtime_and_has_no_prefix() {
        let dir = tempdir().unwrap();
        let command =
            resolve_bundled_command(Some(OsStr::new("/opt/fake-mobe")), Some(dir.path())).unwrap();
        assert_eq!(command.program(), Path::new("/opt/fake-mobe"));
        assert!(command.prefix().is_empty());
    }

    #[test]
    fn bundled_runtime_runs_the_cli_module_isolated() {
        let dir = tempdir().unwrap();
        let runtime_path = dir.path().join(RUNTIME_INTERPRETER);
        fs::create_dir_all(runtime_path.parent().unwrap()).unwrap();
        fs::write(&runtime_path, "").unwrap();
        let command = resolve_bundled_command(None, Some(dir.path())).unwrap();
        assert_eq!(command.program(), runtime_path);
        assert_eq!(command.prefix(), ["-I", "-m", "mobe.cli"]);
    }

    #[test]
    fn empty_bundled_override_is_unset() {
        let dir = tempdir().unwrap();
        assert_eq!(
            resolve_bundled_command(Some(OsStr::new("")), Some(dir.path())),
            Err(NoRuntime)
        );
    }

    #[test]
    fn missing_bundled_runtime_is_a_clear_error_not_a_path_lookup() {
        let dir = tempdir().unwrap();
        fs::create_dir_all(dir.path().join(RUNTIME_INTERPRETER)).unwrap();
        assert_eq!(
            resolve_bundled_command(None, Some(dir.path())),
            Err(NoRuntime)
        );
        assert_eq!(resolve_bundled_command(None, None), Err(NoRuntime));
        assert!(NoRuntime.to_string().contains("MOBE_SHELL_LAUNCHER"));
    }
}
