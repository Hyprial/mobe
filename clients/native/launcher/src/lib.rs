//! `mobe_shell_launcher`: everything the native shell does that is not a
//! window. No Tauri, no webview.
//!
//! Decisions (shell-6.md §B.3, §C.4, §D.3):
//! - `start` reads the startup record, derives the origin and reads the
//!   handoff. On any error it stops the child before returning, so a failed
//!   start never leaves `mobe gui` running behind a status page.
//! - `STARTUP_TIMEOUT` is 200 s (GUI line decision, review round 2): above the
//!   sum of the CLI's own stage budgets (daemon start 30 s, restore wait 60 s,
//!   backend ready 60 s, frontend 30 s = 180 s), so the CLI's own failure line
//!   (for example `GUI_READY_TIMEOUT` with `stages_seconds`) can reach the
//!   status page first. A timeout stops the child with the planned gentle
//!   sequence (close stdin, SIGTERM, SIGKILL), never an immediate SIGKILL.
//!   The status page stays on "starting" while waiting.
//! - The returned launch URL is redacted in `Debug`/`Display`; only
//!   `LaunchUrl::as_str` exposes it, for the webview.
//! - macOS bootstrap uses the same child backend through a shared registration
//!   slot. Spawn and registration are atomic against stop; the runner-owned
//!   generation clears its registration only after the existing stop/reap path.

#[cfg(target_os = "macos")]
mod app_update;
mod bootstrap;
mod child;
mod command;
mod handoff;
mod home;
mod origin;
mod platform;
mod record;

#[cfg(target_os = "macos")]
pub use app_update::{try_app_update, Outcome as AppUpdateOutcome};
pub use bootstrap::{
    init_ready, initialize_bundled_home, prepare_gui, BootstrapConfig, BootstrapError,
    BootstrapRepair, ChildProcessRunner, ProcessError, ProcessOutput, ProcessRequest,
    ProcessRunner,
};
pub use child::{
    spawn, ChildProcess, ChildStatus, LauncherError, SessionEnd, StopBudget, CLI_ARGS,
};
pub use command::{resolve_bundled_command, LaunchCommand, INSTALLED_PREFIX};
pub use handoff::{read_handoff, HandoffError, LaunchUrl};
pub use home::{
    app_environment, apply_environment, ensure_app_home, AppHomeError, EnvChange, NoHome,
    APP_HOME_DIR, HOME_VARIABLE, STATE_VARIABLE,
};
pub use origin::{
    allowed_main_frame, authorization_answer, authorization_target, external_target,
    is_status_page, same_origin, shell_request, status_page_url, ShellRequest, SHELL_CHANNEL,
};
#[cfg(target_os = "macos")]
pub use platform::TerminationSignals;
pub use record::{parse_line, FailureRecord, LaunchLine, RecordError, StartupRecord};

use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;
use url::Url;

pub const STARTUP_TIMEOUT: Duration = Duration::from_secs(200);

#[derive(Default)]
struct BootstrapChildState {
    registration: Option<RegisteredBootstrapChild>,
    stopping: bool,
    next_id: u64,
}

struct RegisteredBootstrapChild {
    id: u64,
    process: ChildProcess,
}

#[derive(Default)]
struct BootstrapChildInner {
    state: Mutex<BootstrapChildState>,
}

#[derive(Clone, Default)]
pub struct BootstrapChildSlot {
    inner: Arc<BootstrapChildInner>,
}

pub(crate) struct BootstrapChildRegistration {
    slot: BootstrapChildSlot,
    id: u64,
}

impl BootstrapChildSlot {
    pub fn is_registered(&self) -> bool {
        lock(&self.inner.state).registration.is_some()
    }

    pub fn stop(&self) {
        let _ = self.stop_with(StopBudget::BOOTSTRAP);
    }

    pub fn stop_with(&self, budget: StopBudget) -> Result<(), LauncherError> {
        let process = {
            let mut state = lock(&self.inner.state);
            state.stopping = true;
            state
                .registration
                .as_ref()
                .map(|registered| registered.process.clone())
        };
        match process {
            Some(process) => process.stop_with(budget).map(|_| ()),
            None => Ok(()),
        }
    }

    pub(crate) fn spawn_captured(
        &self,
        command: &LaunchCommand,
        args: &[std::ffi::OsString],
    ) -> Result<
        (
            ChildProcess,
            child::CaptureEvents,
            BootstrapChildRegistration,
        ),
        LauncherError,
    > {
        let mut state = lock(&self.inner.state);
        if state.stopping || state.registration.is_some() {
            return Err(LauncherError::Io);
        }
        let (process, events) = child::spawn_captured(command, args)?;
        let id = state.next_id;
        state.next_id = state.next_id.wrapping_add(1);
        state.registration = Some(RegisteredBootstrapChild {
            id,
            process: process.clone(),
        });
        drop(state);
        Ok((
            process,
            events,
            BootstrapChildRegistration {
                slot: self.clone(),
                id,
            },
        ))
    }
}

impl Drop for BootstrapChildRegistration {
    fn drop(&mut self) {
        let mut state = lock(&self.slot.inner.state);
        if state
            .registration
            .as_ref()
            .is_some_and(|registered| registered.id == self.id)
        {
            state.registration = None;
        }
    }
}

pub struct SupervisedChildProcessRunner {
    slot: BootstrapChildSlot,
}

impl SupervisedChildProcessRunner {
    pub fn new(slot: BootstrapChildSlot) -> Self {
        Self { slot }
    }
}

impl ProcessRunner for SupervisedChildProcessRunner {
    fn run(&self, request: &ProcessRequest) -> Result<ProcessOutput, ProcessError> {
        ChildProcessRunner.run_supervised(request, &self.slot)
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[derive(Debug)]
pub struct Session {
    pub origin: Url,
    pub launch_url: LaunchUrl,
}

pub fn start(
    process: &ChildProcess,
    timeout: Duration,
    budget: StopBudget,
) -> Result<Session, LauncherError> {
    let result = read_session(process, timeout);
    if result.is_err() {
        let _ = process.stop_with(budget);
    }
    result
}

fn read_session(process: &ChildProcess, timeout: Duration) -> Result<Session, LauncherError> {
    let record = process.read_startup(timeout)?;
    let origin = Url::parse(&record.url)
        .map_err(|_| LauncherError::InvalidRecord(RecordError::InvalidUrl))?;
    let handoff = record
        .handoff_path
        .ok_or(LauncherError::InvalidRecord(RecordError::InvalidHandoff))?;
    let launch_url = read_handoff(handoff, &origin).map_err(LauncherError::InvalidHandoff)?;
    Ok(Session { origin, launch_url })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn startup_budget_exceeds_the_cli_stage_budgets() {
        assert_eq!(STARTUP_TIMEOUT, Duration::from_secs(200));
        assert!(STARTUP_TIMEOUT > Duration::from_secs(30 + 60 + 60 + 30));
    }
}
