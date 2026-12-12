//! Shared-install bootstrap policy and fixed first-install invocation.
//!
//! Decisions (desktop shared-install plan sections 4, 5, and 8):
//! - A valid installed wheel is adopted regardless of version. Installation is
//!   selected only for genuinely fresh state or an app-owned incomplete attempt.
//! - Initialization requires exit zero and a JSON `service.ok=true` response.
//! - The unchanged repository installer is embedded at compile time and invoked
//!   only as fixed `/bin/sh -s` with `MOBE_TRACK=stable`; this module performs no
//!   process execution, network access, proxy discovery, or resource lookup.

mod process;
pub(crate) mod receipt;
pub(crate) mod state;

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
pub enum BootstrapState {
    Missing,
    Installing,
    Installed,
    Ready,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ExistingInstall {
    pub installed_version: String,
    pub interpreter_exists: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BootstrapFacts {
    pub install: Option<ExistingInstall>,
    pub tool_environment_exists: bool,
    pub state: BootstrapState,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BootstrapDecision {
    Install,
    Initialize,
    Launch,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BootstrapRepair {
    InvalidInstall,
    MissingInterpreter,
    UnreceiptedToolEnvironment,
    ConflictingState,
}

impl std::fmt::Display for BootstrapRepair {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let message = match self {
            Self::InvalidInstall => "the installed mobe receipt has an invalid version",
            Self::MissingInterpreter => "the installed mobe interpreter is missing or unusable",
            Self::UnreceiptedToolEnvironment => {
                "an existing uv tool environment has no valid install receipt"
            }
            Self::ConflictingState => {
                "the shell bootstrap state conflicts with the install receipt"
            }
        };
        f.write_str(message)
    }
}

impl std::error::Error for BootstrapRepair {}

pub fn bootstrap_decision(facts: &BootstrapFacts) -> Result<BootstrapDecision, BootstrapRepair> {
    if let Some(install) = &facts.install {
        if install.installed_version.trim().is_empty()
            || install.installed_version.trim() != install.installed_version
        {
            return Err(BootstrapRepair::InvalidInstall);
        }
        if !install.interpreter_exists {
            return Err(BootstrapRepair::MissingInterpreter);
        }
        return match facts.state {
            BootstrapState::Ready => Ok(BootstrapDecision::Launch),
            BootstrapState::Missing | BootstrapState::Installing | BootstrapState::Installed => {
                Ok(BootstrapDecision::Initialize)
            }
        };
    }

    match facts.state {
        BootstrapState::Missing if facts.tool_environment_exists => {
            Err(BootstrapRepair::UnreceiptedToolEnvironment)
        }
        BootstrapState::Missing | BootstrapState::Installing => Ok(BootstrapDecision::Install),
        BootstrapState::Installed | BootstrapState::Ready => Err(BootstrapRepair::ConflictingState),
    }
}

pub fn init_service_ready(exit_code: Option<i32>, output: &str) -> bool {
    if exit_code != Some(0) {
        return false;
    }
    serde_json::from_str::<serde_json::Value>(output)
        .ok()
        .and_then(|record| record.get("service")?.get("ok")?.as_bool())
        == Some(true)
}
