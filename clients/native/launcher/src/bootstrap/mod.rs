//! Shared-install bootstrap policy and fixed first-install invocation.
//!
//! A missing receipt starts the embedded repository installer with the stable
//! track. The service readiness response belongs to the CLI for the selected home.

mod process;
pub(crate) mod receipt;

pub use process::{
    prepare_gui, BootstrapConfig, BootstrapError, ChildProcessRunner, ProcessError, ProcessOutput,
    ProcessRequest, ProcessRunner,
};

use crate::command::LaunchCommand;
use crate::home::EnvChange;
use std::ffi::OsString;

pub(crate) const EMBEDDED_INSTALL_SCRIPT: &str = include_str!("../../../../../install.sh");
pub(crate) const INSTALLER_PROGRAM: &str = "/bin/sh";
pub(crate) const INSTALLER_ARGS: &[&str] = &["-s"];
pub(crate) const FIRST_INSTALL_TRACK: &str = "stable";

pub(crate) struct InstallerInvocation {
    pub(crate) command: LaunchCommand,
    pub(crate) script: &'static str,
}

pub(crate) fn installer_invocation() -> InstallerInvocation {
    let command = LaunchCommand::new(INSTALLER_PROGRAM)
        .with_prefix(INSTALLER_ARGS)
        .with_environment(vec![EnvChange::Set(
            OsString::from("MOBE_TRACK"),
            OsString::from(FIRST_INSTALL_TRACK),
        )]);
    InstallerInvocation {
        command,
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

pub fn init_service_ready(exit_code: Option<i32>, output: &str) -> bool {
    if exit_code != Some(0) {
        return false;
    }
    serde_json::from_str::<serde_json::Value>(output)
        .ok()
        .and_then(|record| record.get("service")?.get("ok")?.as_bool())
        == Some(true)
}
