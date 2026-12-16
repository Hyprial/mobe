//! Resumable bootstrap orchestration and bounded one-shot child execution.
//!
//! The user receipt selects installation or the installed CLI. The shell runs
//! init for the selected home before GUI launch and keeps no readiness record.
//! The advisory lock serializes shell invocations sharing a receipt.

use super::receipt::{resolve_install, ResolveError};
#[cfg(target_os = "macos")]
use super::{codesign_invocation, resolve_offline_seed};
use super::{init_ready, installer_invocation, BootstrapRepair};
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
#[cfg(target_os = "macos")]
const CODESIGN_TIMEOUT: Duration = Duration::from_secs(60);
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
    pub explicit_home: bool,
    pub log_dir: PathBuf,
    pub launcher_override: Option<OsString>,
    pub resource_dir: Option<PathBuf>,
    pub uv_tool_dir: Option<PathBuf>,
    pub xdg_data_home: Option<PathBuf>,
    pub user_home: Option<PathBuf>,
    pub install_service: bool,
    pub install_timeout: Duration,
    pub init_timeout: Duration,
}

#[derive(Debug)]
pub enum BootstrapError {
    RetryInstall,
    RetryInit,
    ServiceInstallFailed,
    Repair(BootstrapRepair),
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
            Self::ServiceInstallFailed => f.write_str("mobe could not register automatic startup"),
            Self::Repair(error) => Display::fmt(error, f),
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
    if !config.explicit_home {
        let changes = [EnvChange::Set(
            OsString::from("MOBE_HOME"),
            config.home.clone().into_os_string(),
        )];
        ensure_app_home(&changes).map_err(|_| BootstrapError::Home)?;
    }
    let interpreter = match installed_interpreter(config)? {
        Some(interpreter) => interpreter,
        None => {
            let _lock = BootstrapLock::acquire(&config.receipt_path, config.install_timeout)?;
            match installed_interpreter(config)? {
                Some(interpreter) => interpreter,
                None => install(config, runner)?,
            }
        }
    };
    let command = installed_command(&interpreter);
    initialize(config, runner, &command)?;
    Ok(command)
}

fn installed_interpreter(config: &BootstrapConfig) -> Result<Option<PathBuf>, BootstrapError> {
    match resolve(config) {
        Ok(interpreter) => Ok(Some(interpreter)),
        Err(ResolveError::Io(error)) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(ResolveError::InvalidInterpreter(_) | ResolveError::NoUsableInterpreter) => {
            Err(BootstrapError::Repair(BootstrapRepair::MissingInterpreter))
        }
        Err(_) => Err(BootstrapError::Repair(BootstrapRepair::InvalidInstall)),
    }
}

fn resolve(config: &BootstrapConfig) -> Result<PathBuf, ResolveError> {
    resolve_install(
        &config.receipt_path,
        config.uv_tool_dir.as_deref(),
        config.xdg_data_home.as_deref(),
        config.user_home.as_deref(),
    )
}

fn installed_command(interpreter: &Path) -> LaunchCommand {
    LaunchCommand::new(interpreter).with_prefix(INSTALLED_PREFIX)
}

#[cfg(target_os = "macos")]
fn install(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
) -> Result<PathBuf, BootstrapError> {
    let seed = resolve_offline_seed(config.resource_dir.as_deref()).map_err(|code| {
        record_failure(config, "install", code, None);
        BootstrapError::RetryInstall
    })?;
    let (codesign_command, codesign_args) = codesign_invocation(&seed.app_bundle);
    let codesign_request = ProcessRequest {
        command: codesign_command,
        args: codesign_args,
        stdin: Vec::new(),
        timeout: config.install_timeout.min(CODESIGN_TIMEOUT),
        stop_budget: StopBudget::BOOTSTRAP,
        output_limit: OUTPUT_LIMIT,
    };
    match runner.run(&codesign_request) {
        Ok(output) if output.status == Some(0) => {}
        Ok(output) => {
            record_failure(config, "install", "SIGNATURE_INVALID", output.status);
            return Err(BootstrapError::RetryInstall);
        }
        Err(error) => {
            record_failure(config, "install", process_error_code(&error), None);
            return Err(BootstrapError::RetryInstall);
        }
    }
    let invocation = installer_invocation(&seed.seed_dir);
    run_installer(config, runner, invocation)
}

#[cfg(not(target_os = "macos"))]
fn install(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
) -> Result<PathBuf, BootstrapError> {
    run_installer(config, runner, installer_invocation())
}

fn run_installer(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
    invocation: super::InstallerInvocation,
) -> Result<PathBuf, BootstrapError> {
    let request = ProcessRequest {
        command: with_home(config, invocation.command),
        args: invocation.args,
        stdin: invocation.script.as_bytes().to_vec(),
        timeout: config.install_timeout,
        stop_budget: StopBudget::BOOTSTRAP,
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
    resolve(config).map_err(|_| {
        record_failure(config, "install", "INVALID_RECEIPT", None);
        BootstrapError::RetryInstall
    })
}

fn initialize(
    config: &BootstrapConfig,
    runner: &dyn ProcessRunner,
    command: &LaunchCommand,
) -> Result<(), BootstrapError> {
    let command = with_home(config, command.clone());
    run_init(command, config.install_service, config.init_timeout, runner).map_err(
        |(code, status)| {
            record_failure(config, "init", code, status);
            if code == "SERVICE_INSTALL_FAILED" {
                BootstrapError::ServiceInstallFailed
            } else {
                BootstrapError::RetryInit
            }
        },
    )
}

/// The bundled CLI owns identity creation. Never regenerate an existing identity.
pub fn initialize_bundled_home(
    home: &Path,
    command: &LaunchCommand,
    runner: &dyn ProcessRunner,
) -> Result<(), BootstrapError> {
    let identity = home.join("node-id");
    match fs::symlink_metadata(&identity) {
        Ok(meta) if meta.is_file() && meta.len() > 0 => return Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        _ => return Err(BootstrapError::Home),
    }
    run_init(command.clone(), false, crate::STARTUP_TIMEOUT, runner)
        .map_err(|_| BootstrapError::RetryInit)?;
    match fs::symlink_metadata(identity) {
        Ok(meta) if meta.is_file() && meta.len() > 0 => Ok(()),
        _ => Err(BootstrapError::RetryInit),
    }
}

fn run_init(
    command: LaunchCommand,
    service: bool,
    timeout: Duration,
    runner: &dyn ProcessRunner,
) -> Result<(), (&'static str, Option<i32>)> {
    let service_flag = if service { "--service" } else { "--no-service" };
    let request = ProcessRequest {
        command,
        args: ["init", service_flag, "--json"]
            .into_iter()
            .map(OsString::from)
            .collect(),
        stdin: Vec::new(),
        timeout,
        stop_budget: StopBudget::BOOTSTRAP,
        output_limit: OUTPUT_LIMIT,
    };
    match runner.run(&request) {
        Ok(output)
            if std::str::from_utf8(&output.stdout)
                .ok()
                .is_some_and(|text| init_ready(output.status, text, service)) =>
        {
            Ok(())
        }
        Ok(output)
            if service && output.status == Some(0) && service_install_failed(&output.stdout) =>
        {
            Err(("SERVICE_INSTALL_FAILED", output.status))
        }
        Ok(output) => Err(("NOT_READY", output.status)),
        Err(error) => Err((process_error_code(&error), None)),
    }
}

fn service_install_failed(stdout: &[u8]) -> bool {
    serde_json::from_slice::<serde_json::Value>(stdout).is_ok_and(|record| {
        record["ok"] == true
            && record["service"]["ok"] == false
            && record["service"]["reason"] == "service-install-failed"
    })
}

fn with_home(config: &BootstrapConfig, command: LaunchCommand) -> LaunchCommand {
    let mut environment = command.environment().to_vec();
    environment.push(EnvChange::Set(
        OsString::from("MOBE_HOME"),
        config.home.clone().into_os_string(),
    ));
    if !config.explicit_home {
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
    fn acquire(receipt_path: &Path, timeout: Duration) -> Result<Self, BootstrapError> {
        use std::os::fd::AsRawFd;
        use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};

        let parent = receipt_path.parent().ok_or(BootstrapError::Lock)?;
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
        let started = Instant::now();
        loop {
            if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
                return Ok(Self { _file: file });
            }
            if !matches!(
                io::Error::last_os_error().kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) {
                return Err(BootstrapError::Lock);
            }
            let remaining = timeout.saturating_sub(started.elapsed());
            if remaining.is_zero() {
                return Err(BootstrapError::Lock);
            }
            thread::sleep(remaining.min(Duration::from_millis(50)));
        }
    }

    #[cfg(not(unix))]
    fn acquire(_receipt_path: &Path, _timeout: Duration) -> Result<Self, BootstrapError> {
        Ok(Self {})
    }
}

#[cfg(test)]
mod desktop_first_run {
    use super::*;

    struct Init<'a>(&'a Path, bool);
    impl ProcessRunner for Init<'_> {
        fn run(&self, request: &ProcessRequest) -> Result<ProcessOutput, ProcessError> {
            assert_eq!(request.args, ["init", "--no-service", "--json"]);
            assert_eq!(request.command.program(), Path::new("runtime/python.exe"));
            assert_eq!(request.command.prefix(), INSTALLED_PREFIX);
            assert_eq!(
                request.command.environment(),
                &[EnvChange::Set("MOBE_HOME".into(), self.0.into())]
            );
            assert!(!self.0.join("node-id").exists());
            if self.1 {
                fs::write(self.0.join("node-id"), "test-identity").unwrap();
            }
            Ok(ProcessOutput {
                status: Some(0),
                stdout: br#"{"ok":true}"#.to_vec(),
                stderr: Vec::new(),
            })
        }
    }

    #[test]
    fn bundled_first_run_initializes_once_and_verifies_the_identity() {
        let dir = tempfile::tempdir().unwrap();
        let home = dir.path();
        let command = LaunchCommand::new("runtime/python.exe")
            .with_prefix(INSTALLED_PREFIX)
            .with_environment(vec![EnvChange::Set("MOBE_HOME".into(), home.into())]);
        assert!(matches!(
            initialize_bundled_home(home, &command, &Init(home, false)),
            Err(BootstrapError::RetryInit)
        ));
        initialize_bundled_home(home, &command, &Init(home, true)).unwrap();
        initialize_bundled_home(home, &command, &Init(home, false)).unwrap();
        assert_eq!(
            fs::read_to_string(home.join("node-id")).unwrap(),
            "test-identity"
        );
    }
}
