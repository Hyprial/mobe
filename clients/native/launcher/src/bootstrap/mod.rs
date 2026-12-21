//! Shared-install bootstrap policy and fixed offline-seed first-install invocation.
//!
//! A missing receipt verifies the outer macOS app signature and starts the
//! embedded repository installer in `--local-seed` mode with a sanitized
//! environment; the installer takes the track from the verified seed manifest.
//! Other platforms run the online installer on the stable track. The service
//! readiness response belongs to the CLI for the selected home.

mod process;
pub(crate) mod receipt;
#[cfg(target_os = "macos")]
mod seed;

pub use process::{
    initialize_bundled_home, prepare_gui, BootstrapConfig, BootstrapError, ChildProcessRunner,
    ProcessError, ProcessOutput, ProcessRequest, ProcessRunner,
};

#[cfg(target_os = "macos")]
pub(crate) use seed::{codesign_invocation, resolve_offline_seed};

use crate::command::LaunchCommand;
#[cfg(not(target_os = "macos"))]
use crate::home::EnvChange;
use std::ffi::OsString;
#[cfg(target_os = "macos")]
use std::path::Path;

pub(crate) const EMBEDDED_INSTALL_SCRIPT: &str = include_str!("../../../../../install.sh");
pub(crate) const INSTALLER_PROGRAM: &str = "/bin/sh";
#[cfg(target_os = "macos")]
pub(crate) const INSTALLER_ARGS: &[&str] = &["-s", "--", "--local-seed"];
#[cfg(not(target_os = "macos"))]
pub(crate) const INSTALLER_ARGS: &[&str] = &["-s"];
#[cfg(not(target_os = "macos"))]
pub(crate) const FIRST_INSTALL_TRACK: &str = "stable";

pub(crate) struct InstallerInvocation {
    pub(crate) command: LaunchCommand,
    pub(crate) args: Vec<OsString>,
    pub(crate) script: &'static str,
}

#[cfg(target_os = "macos")]
pub(crate) fn installer_invocation(seed_dir: &Path) -> InstallerInvocation {
    let command = LaunchCommand::new(INSTALLER_PROGRAM)
        .with_prefix(INSTALLER_ARGS)
        .with_environment(seed::sanitized_installer_env());
    InstallerInvocation {
        command,
        args: vec![seed_dir.as_os_str().to_os_string()],
        script: EMBEDDED_INSTALL_SCRIPT,
    }
}

#[cfg(not(target_os = "macos"))]
pub(crate) fn installer_invocation() -> InstallerInvocation {
    let command = LaunchCommand::new(INSTALLER_PROGRAM)
        .with_prefix(INSTALLER_ARGS)
        .with_environment(vec![EnvChange::Set(
            OsString::from("MOBE_TRACK"),
            OsString::from(FIRST_INSTALL_TRACK),
        )]);
    InstallerInvocation {
        command,
        args: Vec::new(),
        script: EMBEDDED_INSTALL_SCRIPT,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BootstrapRepair {
    InvalidInstall,
    MissingInterpreter,
}

impl std::fmt::Display for BootstrapRepair {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let message = match self {
            Self::InvalidInstall => "the mobe install receipt is invalid or unreadable",
            Self::MissingInterpreter => "the installed mobe interpreter is missing or unusable",
        };
        f.write_str(message)
    }
}

impl std::error::Error for BootstrapRepair {}

pub fn init_ready(exit_code: Option<i32>, output: &str, service: bool) -> bool {
    if exit_code != Some(0) {
        return false;
    }
    serde_json::from_str::<serde_json::Value>(output)
        .ok()
        .and_then(|record| {
            let result = if service {
                record.get("service")?
            } else {
                &record
            };
            result.get("ok")?.as_bool()
        })
        == Some(true)
}
