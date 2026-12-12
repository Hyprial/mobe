//! Resumable bootstrap orchestration and bounded one-shot child execution.
//!
//! Decisions (desktop shared-install plan sections 4, 8.2, and 10.1):
//! - The process runner is the only replaceable side effect. Receipt parsing,
//!   private state transitions, serialization, and bounded diagnostics remain
//!   production behavior under both fake and real runners.
//! - Unix attempts serialize on an OS-backed flock whose ownership ends on file
//!   close or process death. State is re-read after acquisition so a waiter
//!   adopts a completed install. Windows compilation is retained without
//!   claiming equivalent concurrency semantics in this slice.
//! - Child stdout/stderr travel through bounded channels and fixed-size reads.
//!   Timeout, overflow, and I/O failures all use the existing planned stop/reap
//!   path. Typed errors and the webview never receive arbitrary child output.
//! - Default-home absence is observed before creation; a matching ready record
//!   alone returns to init. Explicit homes retain their inherited state root,
//!   while the default home drops an unrelated inherited state override.
//! - Only NotFound proves that a tool environment is absent. An app-owned
//!   installing record may adopt a valid receipt's authoritative tool root;
//!   other state/receipt mismatches remain fail closed.

use super::receipt::{resolve_install, ResolveError, ResolvedInstall};
use super::state::{read_state, write_state, BootstrapRecord, StateError};
use super::{
    bootstrap_decision, init_service_ready, installer_invocation, BootstrapDecision,
    BootstrapFacts, BootstrapRepair, BootstrapState, ExistingInstall,
};
use crate::child::{spawn_captured, CaptureEvent, ChildProcess, StopBudget};
use crate::command::{LaunchCommand, INSTALLED_PREFIX};
use crate::home::{ensure_app_home, EnvChange};
use crate::BootstrapChildSlot;
use std::ffi::OsString;
use std::fmt::{Display, Formatter};
#[cfg(unix)]
use std::fs::File;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::RecvTimeoutError;
use std::thread;
use std::time::{Duration, Instant};

const OUTPUT_LIMIT: usize = 64 * 1024;
const LOG_LIMIT: usize = 64 * 1024;
static LOG_SEQUENCE: AtomicU64 = AtomicU64::new(0);

#[derive(Clone, Debug)]
pub struct ProcessRequest {
    pub command: LaunchCommand,
    pub args: Vec<OsString>,
    pub stdin: Vec<u8>,
    pub timeout: Duration,
    pub stop_budget: StopBudget,
    pub output_limit: usize,
}

#[derive(Clone, Debug)]
pub struct ProcessOutput {
    pub status: Option<i32>,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

#[derive(Debug)]
pub enum ProcessError {
    Io,
    Timeout,
    OutputTooLarge,
}

pub trait ProcessRunner {
    fn run(&self, request: &ProcessRequest) -> Result<ProcessOutput, ProcessError>;
}

pub struct ChildProcessRunner;

impl ProcessRunner for ChildProcessRunner {
    fn run(&self, request: &ProcessRequest) -> Result<ProcessOutput, ProcessError> {
        self.run_inner(request, None)
    }
}

impl ChildProcessRunner {
    pub(crate) fn run_supervised(
        &self,
        request: &ProcessRequest,
        slot: &BootstrapChildSlot,
    ) -> Result<ProcessOutput, ProcessError> {
        self.run_inner(request, Some(slot))
    }

    fn run_inner(
        &self,
        request: &ProcessRequest,
        slot: Option<&BootstrapChildSlot>,
    ) -> Result<ProcessOutput, ProcessError> {
        let (child, events, _registration) = match slot {
            Some(slot) => {
                let (child, events, registration) = slot
                    .spawn_captured(&request.command, &request.args)
                    .map_err(|_| ProcessError::Io)?;
                (child, events, Some(registration))
            }
            None => {
                let (child, events) = spawn_captured(&request.command, &request.args)
                    .map_err(|_| ProcessError::Io)?;
                (child, events, None)
            }
        };
        if let Some(mut stdin) = child.take_stdin() {
            let bytes = request.stdin.clone();
            let sender = events.sender();
            thread::spawn(move || {
                let event = match stdin.write_all(&bytes) {
                    Ok(()) => CaptureEvent::StdinClosed,
                    Err(_) => CaptureEvent::Failed,
                };
                drop(stdin);
                let _ = sender.send(event);
            });
        }

        let deadline = Instant::now() + request.timeout;
        let mut stdout = Vec::new();
        let mut stderr = Vec::new();
        let mut stdout_closed = false;
        let mut stderr_closed = false;
        while !stdout_closed || !stderr_closed {
            let remaining = remaining(deadline).ok_or_else(|| {
                stop_after_error(&child, request.stop_budget);
                ProcessError::Timeout
            })?;
            match events.receiver().recv_timeout(remaining) {
                Ok(CaptureEvent::Stdout(bytes)) => {
                    append_bounded(&mut stdout, bytes, request.output_limit).map_err(|error| {
                        stop_after_error(&child, request.stop_budget);
                        error
                    })?;
                }
                Ok(CaptureEvent::Stderr(bytes)) => {
                    append_bounded(&mut stderr, bytes, request.output_limit).map_err(|error| {
                        stop_after_error(&child, request.stop_budget);
                        error
                    })?;
                }
                Ok(CaptureEvent::StdoutClosed) => stdout_closed = true,
                Ok(CaptureEvent::StderrClosed) => stderr_closed = true,
                Ok(CaptureEvent::StdinClosed) => {}
                Ok(CaptureEvent::Failed) | Err(RecvTimeoutError::Disconnected) => {
                    stop_after_error(&child, request.stop_budget);
                    return Err(ProcessError::Io);
                }
                Err(RecvTimeoutError::Timeout) => {
                    stop_after_error(&child, request.stop_budget);
                    return Err(ProcessError::Timeout);
                }
            }
        }
        let status = match child.wait_for_exit(remaining(deadline).unwrap_or(Duration::ZERO)) {
            Ok(status) => status,
            Err(_) => {
                stop_after_error(&child, request.stop_budget);
                return Err(ProcessError::Io);
            }
        };
        if status.is_none() {
            stop_after_error(&child, request.stop_budget);
            return Err(ProcessError::Timeout);
        }
        let status = match child.stop_with(request.stop_budget) {
            Ok(status) => status.code(),
            Err(_) => {
                stop_after_error(&child, request.stop_budget);
                return Err(ProcessError::Io);
            }
        };
        Ok(ProcessOutput {
            status,
            stdout,
            stderr,
        })
    }
}

fn remaining(deadline: Instant) -> Option<Duration> {
    deadline.checked_duration_since(Instant::now())
}

fn append_bounded(output: &mut Vec<u8>, bytes: Vec<u8>, limit: usize) -> Result<(), ProcessError> {
    if bytes.len() > limit.saturating_sub(output.len()) {
        return Err(ProcessError::OutputTooLarge);
    }
    output.extend_from_slice(&bytes);
    Ok(())
}

fn stop_after_error(child: &ChildProcess, budget: StopBudget) {
    let cleaned = match child.stop_with(budget) {
        Ok(_) => true,
        Err(_) => child.kill_and_reap().is_ok(),
    };
    if !cleaned {
        eprintln!("mobe bootstrap child cleanup did not complete");
    }
}

pub struct BootstrapConfig {
    pub home: PathBuf,
    pub receipt_path: PathBuf,
    pub state_path: PathBuf,
    pub log_dir: PathBuf,
    pub tool_dir: PathBuf,
    pub launcher_override: Option<OsString>,
    pub uv_tool_dir: Option<PathBuf>,
    pub xdg_data_home: Option<PathBuf>,
    pub user_home: Option<PathBuf>,
    pub install_timeout: Duration,
    pub init_timeout: Duration,
}

#[derive(Debug)]
pub enum BootstrapError {
    RetryInstall,
    RetryInit,
    Repair(BootstrapRepair),
    State,
    Home,
    Lock,
}

impl Display for BootstrapError {
    fn fmt(&self, f: &mut Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::RetryInstall => {
                f.write_str("mobe installation did not complete; reopen the app to retry")
            }
            Self::RetryInit => {
                f.write_str("mobe service initialization did not complete; reopen the app to retry")
            }
            Self::Repair(error) => Display::fmt(error, f),
            Self::State => f.write_str("the shell bootstrap state could not be written safely"),
            Self::Home => f.write_str("the app home could not be created safely"),
            Self::Lock => {
                f.write_str("concurrent shell bootstrap attempts could not be serialized")
            }
        }
    }
}

impl std::error::Error for BootstrapError {}

pub fn prepare_gui(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
) -> Result<LaunchCommand, BootstrapError> {
    if let Some(program) = config
        .launcher_override
        .as_ref()
        .filter(|value| !value.is_empty())
    {
        return Ok(LaunchCommand::new(program));
    }
    let home_missing = match fs::symlink_metadata(&config.home) {
        Ok(_) => false,
        Err(error) => error.kind() == io::ErrorKind::NotFound,
    };
    if !has_explicit_home(config) {
        let changes = [EnvChange::Set(
            OsString::from("MOBE_HOME"),
            config.home.clone().into_os_string(),
        )];
        ensure_app_home(&changes).map_err(|_| BootstrapError::Home)?;
    }
    let _lock = BootstrapLock::acquire(&config.state_path)?;
    let mut record = read_state(&config.state_path).map_err(map_state_read)?;
    if let Some(record) = &record {
        if record.home != config.home {
            return Err(BootstrapError::Repair(BootstrapRepair::ConflictingState));
        }
    }
    let resolved = match resolve_install(
        &config.receipt_path,
        config.uv_tool_dir.as_deref(),
        config.xdg_data_home.as_deref(),
        config.user_home.as_deref(),
    ) {
        Ok(install) => Some(install),
        Err(ResolveError::Io(error)) if error.kind() == io::ErrorKind::NotFound => None,
        Err(ResolveError::InvalidInterpreter(_) | ResolveError::NoUsableInterpreter) => {
            return Err(BootstrapError::Repair(BootstrapRepair::MissingInterpreter));
        }
        Err(_) => return Err(BootstrapError::Repair(BootstrapRepair::InvalidInstall)),
    };
    if let Some(record) = &record {
        let expected_tool_dir = resolved
            .as_ref()
            .map(|install| &install.tool_dir)
            .unwrap_or(&config.tool_dir);
        if &record.tool_dir != expected_tool_dir {
            if record.state != BootstrapState::Installing || resolved.is_none() {
                return Err(BootstrapError::Repair(BootstrapRepair::ConflictingState));
            }
        }
    }
    if record
        .as_ref()
        .is_some_and(|record| record.state == BootstrapState::Installing)
    {
        if let Some(install) = resolved.as_ref() {
            record.as_mut().unwrap().tool_dir = install.tool_dir.clone();
        }
    }
    if home_missing
        && record
            .as_ref()
            .is_some_and(|record| record.state == BootstrapState::Ready)
    {
        let tool_dir = record.as_ref().unwrap().tool_dir.clone();
        write_record(config, BootstrapState::Installed, &tool_dir)?;
        record.as_mut().unwrap().state = BootstrapState::Installed;
    }
    let state = record
        .as_ref()
        .map(|record| record.state)
        .unwrap_or(BootstrapState::Missing);
    let tool_environment_exists = match resolved.as_ref() {
        Some(_) => false,
        None => tool_environment_exists(config).map_err(|_| BootstrapError::State)?,
    };
    let facts = BootstrapFacts {
        install: resolved.as_ref().map(|install| ExistingInstall {
            installed_version: install.installed_version.clone(),
            interpreter_exists: true,
        }),
        tool_environment_exists,
        state,
    };
    let decision = bootstrap_decision(&facts).map_err(BootstrapError::Repair)?;
    match decision {
        BootstrapDecision::Launch => Ok(installed_command(resolved.as_ref().unwrap())),
        BootstrapDecision::Initialize => {
            let install = resolved.as_ref().unwrap();
            write_record(config, BootstrapState::Installed, &install.tool_dir)?;
            initialize(config, runner, install)
        }
        BootstrapDecision::Install => {
            let install = install(config, runner)?;
            initialize(config, runner, &install)
        }
    }
}

fn installed_command(install: &ResolvedInstall) -> LaunchCommand {
    LaunchCommand::new(&install.interpreter).with_prefix(INSTALLED_PREFIX)
}

fn tool_environment_exists(config: &BootstrapConfig) -> io::Result<bool> {
    match fs::symlink_metadata(config.tool_dir.join("mobe")) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

fn write_record(
    config: &BootstrapConfig,
    state: BootstrapState,
    tool_dir: &Path,
) -> Result<(), BootstrapError> {
    write_state(
        &config.state_path,
        &BootstrapRecord {
            state,
            home: config.home.clone(),
            tool_dir: tool_dir.to_path_buf(),
        },
    )
    .map_err(|_| BootstrapError::State)
}

fn map_state_read(error: StateError) -> BootstrapError {
    match error {
        StateError::Malformed
        | StateError::TooLarge
        | StateError::InvalidPath(_)
        | StateError::NotPrivate => BootstrapError::Repair(BootstrapRepair::ConflictingState),
        _ => BootstrapError::State,
    }
}

fn install(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
) -> Result<ResolvedInstall, BootstrapError> {
    write_record(config, BootstrapState::Installing, &config.tool_dir)?;
    let invocation = installer_invocation();
    let request = ProcessRequest {
        command: with_home(config, invocation.command),
        args: Vec::new(),
        stdin: invocation.script.as_bytes().to_vec(),
        timeout: config.install_timeout,
        stop_budget: StopBudget::PLANNED,
        output_limit: OUTPUT_LIMIT,
    };
    match runner.run(&request) {
        Ok(output) if output.status == Some(0) => {}
        Ok(output) => {
            record_failure(config, "install", "NONZERO", output.status);
            return Err(BootstrapError::RetryInstall);
        }
        Err(error) => {
            record_failure(config, "install", process_error_code(&error), None);
            return Err(BootstrapError::RetryInstall);
        }
    }
    let install = resolve_install(
        &config.receipt_path,
        config.uv_tool_dir.as_deref(),
        config.xdg_data_home.as_deref(),
        config.user_home.as_deref(),
    )
    .map_err(|_| {
        record_failure(config, "install", "INVALID_RECEIPT", None);
        BootstrapError::RetryInstall
    })?;
    write_record(config, BootstrapState::Installed, &install.tool_dir)?;
    Ok(install)
}

fn initialize(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
    install: &ResolvedInstall,
) -> Result<LaunchCommand, BootstrapError> {
    let request = ProcessRequest {
        command: with_home(config, installed_command(install)),
        args: ["init", "--service", "--json"]
            .into_iter()
            .map(OsString::from)
            .collect(),
        stdin: Vec::new(),
        timeout: config.init_timeout,
        stop_budget: StopBudget::PLANNED,
        output_limit: OUTPUT_LIMIT,
    };
    match runner.run(&request) {
        Ok(output)
            if std::str::from_utf8(&output.stdout)
                .ok()
                .is_some_and(|text| init_service_ready(output.status, text)) =>
        {
            write_record(config, BootstrapState::Ready, &install.tool_dir)?;
            Ok(installed_command(install))
        }
        Ok(output) => {
            record_failure(config, "init", "NOT_READY", output.status);
            Err(BootstrapError::RetryInit)
        }
        Err(error) => {
            record_failure(config, "init", process_error_code(&error), None);
            Err(BootstrapError::RetryInit)
        }
    }
}

fn has_explicit_home(config: &BootstrapConfig) -> bool {
    std::env::var_os("MOBE_HOME")
        .is_some_and(|value| !value.is_empty() && PathBuf::from(value) == config.home)
}

fn with_home(config: &BootstrapConfig, command: LaunchCommand) -> LaunchCommand {
    let mut environment = command.environment().to_vec();
    environment.push(EnvChange::Set(
        OsString::from("MOBE_HOME"),
        config.home.clone().into_os_string(),
    ));
    if !has_explicit_home(config) {
        environment.push(EnvChange::Remove(OsString::from("HARNESS_STATE_DIR")));
    }
    command.with_environment(environment)
}

fn process_error_code(error: &ProcessError) -> &'static str {
    match error {
        ProcessError::Io => "PROCESS_IO",
        ProcessError::Timeout => "TIMEOUT",
        ProcessError::OutputTooLarge => "OUTPUT_TOO_LARGE",
    }
}

fn record_failure(config: &BootstrapConfig, stage: &str, code: &str, status: Option<i32>) {
    let status = status
        .map(|value| value.to_string())
        .unwrap_or_else(|| String::from("none"));
    let entry = format!("stage={stage} error={code} status={status}\n");
    let _ = append_log(&config.log_dir.join("bootstrap.log"), entry.as_bytes());
}

fn append_log(path: &Path, entry: &[u8]) -> io::Result<()> {
    let parent = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    fs::create_dir_all(parent)?;
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let file = options.open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        file.set_permissions(fs::Permissions::from_mode(0o600))?;
    }
    let mut existing = Vec::new();
    file.take((LOG_LIMIT + 1) as u64)
        .read_to_end(&mut existing)?;
    let keep = existing
        .len()
        .min(LOG_LIMIT.saturating_sub(entry.len().min(LOG_LIMIT)));
    let mut start = existing.len() - keep;
    if start > 0 {
        if let Some(newline) = existing[start..].iter().position(|byte| *byte == b'\n') {
            start += newline + 1;
        }
    }
    let mut bytes = existing[start..].to_vec();
    let entry_start = entry
        .len()
        .saturating_sub(LOG_LIMIT.saturating_sub(bytes.len()));
    bytes.extend_from_slice(&entry[entry_start..]);
    atomic_log_replace(path, parent, &bytes)
}

fn atomic_log_replace(path: &Path, parent: &Path, bytes: &[u8]) -> io::Result<()> {
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(io::ErrorKind::InvalidInput)?;
    for _ in 0..32 {
        let sequence = LOG_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let temporary = parent.join(format!(".{name}.{}.{}.tmp", std::process::id(), sequence));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.open(&temporary) {
            Ok(mut file) => {
                let result = (|| {
                    file.write_all(bytes)?;
                    file.sync_all()?;
                    drop(file);
                    fs::rename(&temporary, path)
                })();
                if result.is_err() {
                    let _ = fs::remove_file(&temporary);
                }
                return result;
            }
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error),
        }
    }
    Err(io::ErrorKind::AlreadyExists.into())
}

struct BootstrapLock {
    #[cfg(unix)]
    _file: File,
}

impl BootstrapLock {
    #[cfg(unix)]
    fn acquire(state_path: &Path) -> Result<Self, BootstrapError> {
        use std::os::fd::AsRawFd;
        use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};

        let parent = state_path.parent().ok_or(BootstrapError::Lock)?;
        fs::create_dir_all(parent).map_err(|_| BootstrapError::Lock)?;
        let path = parent.join("shell-bootstrap.lock");
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(path)
            .map_err(|_| BootstrapError::Lock)?;
        file.set_permissions(fs::Permissions::from_mode(0o600))
            .map_err(|_| BootstrapError::Lock)?;
        loop {
            if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) } == 0 {
                return Ok(Self { _file: file });
            }
            if io::Error::last_os_error().kind() != io::ErrorKind::Interrupted {
                return Err(BootstrapError::Lock);
            }
        }
    }

    #[cfg(not(unix))]
    fn acquire(_state_path: &Path) -> Result<Self, BootstrapError> {
        Ok(Self {})
    }
}
