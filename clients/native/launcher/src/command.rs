//! Which installed or bundled program the shell starts as `mobe gui`.
//!
//! The macOS bootstrap resolves the installed interpreter. Windows and Linux
//! select the bundled interpreter here. Both launch the isolated CLI module,
//! with an explicit launcher override available for development and tests.

use crate::home::EnvChange;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};

#[cfg(windows)]
pub const RUNTIME_INTERPRETER: &str = "runtime\\python.exe";
#[cfg(not(windows))]
pub const RUNTIME_INTERPRETER: &str = "runtime/bin/python3.12";
pub const INSTALLED_PREFIX: &[&str] = &["-I", "-m", "mobe.cli"];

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
    Ok(LaunchCommand::new(interpreter).with_prefix(INSTALLED_PREFIX))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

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
