#![cfg(unix)]
//! Test-first process orchestration for the shared installed desktop runtime.
//!
//! Decisions (desktop shared-install plan sections 4, 8.2, and 10.1):
//! - `prepare_gui` owns only bootstrap/install/init and returns the unchanged
//!   installed GUI command. A small runner seam makes every side effect visible;
//!   `ChildProcessRunner` must use the existing child/process-group implementation.
//! - The fake runner never replaces receipt, state, logging, or transition logic.
//!   Real temporary files and the real one-shot child runner cover those boundaries.
//! - Every test in this binary shares the process-environment lock; tests that
//!   change home/state variables restore their prior values on every exit path.
//! - Unix process behavior is measured here. Windows remains unmeasured.

use mobe_shell_launcher::{
    app_environment, apply_environment, ensure_app_home, prepare_gui, BootstrapChildSlot,
    BootstrapConfig, BootstrapError, BootstrapRepair, ChildProcessRunner, EnvChange, LaunchCommand,
    ProcessError, ProcessOutput, ProcessRequest, ProcessRunner, StopBudget,
    SupervisedChildProcessRunner, CLI_ARGS, INSTALLED_PREFIX,
};
use serde_json::{json, Value};
use std::ffi::OsString;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};
use tempfile::{tempdir, TempDir};

const EMBEDDED_INSTALL_SCRIPT: &[u8] = include_bytes!("../../../../install.sh");
const QUICK: StopBudget = StopBudget {
    stdin_grace: Duration::from_millis(100),
    term_grace: Duration::from_millis(100),
};
static PROCESS_ENV: Mutex<()> = Mutex::new(());

struct EnvironmentSnapshot {
    home: Option<OsString>,
    state: Option<OsString>,
}

impl EnvironmentSnapshot {
    fn new() -> Self {
        Self {
            home: std::env::var_os("MOBE_HOME"),
            state: std::env::var_os("HARNESS_STATE_DIR"),
        }
    }
}

impl Drop for EnvironmentSnapshot {
    fn drop(&mut self) {
        match &self.home {
            Some(value) => std::env::set_var("MOBE_HOME", value),
            None => std::env::remove_var("MOBE_HOME"),
        }
        match &self.state {
            Some(value) => std::env::set_var("HARNESS_STATE_DIR", value),
            None => std::env::remove_var("HARNESS_STATE_DIR"),
        }
    }
}

fn env_guard() -> MutexGuard<'static, ()> {
    lock(&PROCESS_ENV)
}

struct Fixture {
    _dir: TempDir,
    home: PathBuf,
    receipt: PathBuf,
    state: PathBuf,
    log_dir: PathBuf,
    tool_dir: PathBuf,
    user_home: PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let dir = tempdir().unwrap();
        let home = dir.path().join("home");
        fs::create_dir(&home).unwrap();
        Self {
            home,
            receipt: dir.path().join("config/mobe/install.json"),
            state: dir.path().join("config/mobe/shell-bootstrap.json"),
            log_dir: dir.path().join("logs"),
            tool_dir: dir.path().join("uv-tools"),
            user_home: dir.path().join("user-home"),
            _dir: dir,
        }
    }

    fn config(&self) -> BootstrapConfig {
        BootstrapConfig {
            home: self.home.clone(),
            receipt_path: self.receipt.clone(),
            state_path: self.state.clone(),
            log_dir: self.log_dir.clone(),
            tool_dir: self.tool_dir.clone(),
            launcher_override: None,
            uv_tool_dir: None,
            xdg_data_home: None,
            user_home: Some(self.user_home.clone()),
            install_timeout: Duration::from_secs(17),
            init_timeout: Duration::from_secs(5),
        }
    }

    fn install(&self, version: &str) -> PathBuf {
        write_receipt(&self.receipt, &self.tool_dir, version);
        interpreter(&self.tool_dir)
    }

    fn write_state(&self, state: &str) {
        write_state(&self.state, state, &self.home, &self.tool_dir);
    }

    fn assert_state(&self, expected: &str) {
        assert_state(&self.state, expected);
    }
}

struct FakeRunner {
    calls: Mutex<Vec<ProcessRequest>>,
    handler: Box<dyn Fn(&ProcessRequest) -> Result<ProcessOutput, ProcessError> + Send + Sync>,
}

impl FakeRunner {
    fn new(
        handler: impl Fn(&ProcessRequest) -> Result<ProcessOutput, ProcessError> + Send + Sync + 'static,
    ) -> Self {
        Self {
            calls: Mutex::new(Vec::new()),
            handler: Box::new(handler),
        }
    }

    fn succeeding(fixture: &Fixture) -> Self {
        let receipt = fixture.receipt.clone();
        let tool_dir = fixture.tool_dir.clone();
        let state = fixture.state.clone();
        Self::new(move |request| {
            if is_installer(request) {
                assert_state(&state, "installing");
                write_receipt(&receipt, &tool_dir, "0.5.6");
                Ok(output(0, ""))
            } else {
                assert_state(&state, "installed");
                Ok(output(0, r#"{"service":{"ok":true}}"#))
            }
        })
    }

    fn calls(&self) -> Vec<ProcessRequest> {
        lock(&self.calls).clone()
    }

    fn installer_calls(&self) -> usize {
        self.calls()
            .iter()
            .filter(|call| is_installer(call))
            .count()
    }

    fn init_calls(&self) -> usize {
        self.calls().iter().filter(|call| is_init(call)).count()
    }
}

impl ProcessRunner for FakeRunner {
    fn run(&self, request: &ProcessRequest) -> Result<ProcessOutput, ProcessError> {
        lock(&self.calls).push(request.clone());
        (self.handler)(request)
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn output(status: i32, stdout: &str) -> ProcessOutput {
    ProcessOutput {
        status: Some(status),
        stdout: stdout.as_bytes().to_vec(),
        stderr: Vec::new(),
    }
}

fn interpreter(tool_dir: &Path) -> PathBuf {
    tool_dir.join("mobe/bin/python")
}

fn create_interpreter(tool_dir: &Path) -> PathBuf {
    let path = interpreter(tool_dir);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, "").unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
    path
}

fn write_receipt(receipt: &Path, tool_dir: &Path, version: &str) {
    create_interpreter(tool_dir);
    fs::create_dir_all(receipt.parent().unwrap()).unwrap();
    let record = json!({
        "schema": 1,
        "install": {
            "method": "wheel",
            "track": "stable",
            "installed_version": version,
            "wheel_asset_name": format!("mobe-{version}-py3-none-any.whl"),
            "wheel_sha256": "a".repeat(64),
            "tool_dir": tool_dir,
        }
    });
    fs::write(receipt, serde_json::to_vec(&record).unwrap()).unwrap();
}

fn write_state(path: &Path, state: &str, home: &Path, tool_dir: &Path) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let record = json!({
        "schema": 1,
        "state": state,
        "home": home,
        "tool_dir": tool_dir,
    });
    fs::write(path, serde_json::to_vec(&record).unwrap()).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
}

fn state_value(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn assert_state(path: &Path, expected: &str) {
    assert_eq!(state_value(path)["state"], json!(expected));
}

fn arguments(request: &ProcessRequest) -> Vec<OsString> {
    request
        .command
        .prefix()
        .iter()
        .cloned()
        .chain(request.args.iter().cloned())
        .collect()
}

fn string_arguments(request: &ProcessRequest) -> Vec<String> {
    arguments(request)
        .iter()
        .map(|value| value.to_string_lossy().into_owned())
        .collect()
}

fn is_installer(request: &ProcessRequest) -> bool {
    request.command.program() == Path::new("/bin/sh")
}

fn is_init(request: &ProcessRequest) -> bool {
    string_arguments(request) == ["-I", "-m", "mobe.cli", "init", "--service", "--json"]
}

fn assert_no_force(runner: &FakeRunner) {
    for call in runner.calls() {
        assert!(!arguments(&call).iter().any(|arg| arg == "--force"));
    }
}

fn assert_private(path: &Path) {
    assert_eq!(
        fs::metadata(path).unwrap().permissions().mode() & 0o777,
        0o600
    );
}

#[test]
fn explicit_home_and_external_state_are_shared_by_init_service_and_gui() {
    let _env_guard = env_guard();
    let _environment = EnvironmentSnapshot::new();
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("installed");
    let state_dir = fixture.home.with_file_name("external-state");
    let base = vec![
        (
            OsString::from("MOBE_HOME"),
            fixture.home.clone().into_os_string(),
        ),
        (
            OsString::from("HARNESS_STATE_DIR"),
            state_dir.clone().into_os_string(),
        ),
    ];
    std::env::set_var("MOBE_HOME", &fixture.home);
    std::env::set_var("HARNESS_STATE_DIR", &state_dir);
    let changes =
        app_environment(Some(fixture.home.as_os_str()), Some(&fixture.user_home)).unwrap();
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    let gui = prepare_gui(&fixture.config(), &runner)
        .unwrap()
        .with_environment(changes);
    let calls = runner.calls();
    assert_eq!(calls.len(), 1);
    let mut init_environment = apply_environment(base.clone(), calls[0].command.environment());
    let mut gui_environment = apply_environment(base.clone(), gui.environment());
    init_environment.sort();
    gui_environment.sort();
    std::env::remove_var("MOBE_HOME");
    std::env::remove_var("HARNESS_STATE_DIR");
    assert_eq!(init_environment, gui_environment);
    assert_eq!(
        init_environment,
        vec![
            (
                OsString::from("HARNESS_STATE_DIR"),
                state_dir.into_os_string()
            ),
            (OsString::from("MOBE_HOME"), fixture.home.into_os_string()),
        ]
    );
}

#[test]
fn default_home_removes_unrelated_state_for_init_service_and_gui() {
    let _env_guard = env_guard();
    let _environment = EnvironmentSnapshot::new();
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    let home = fixture.user_home.join(".mobe");
    fs::create_dir_all(&home).unwrap();
    write_state(&fixture.state, "installed", &home, &fixture.tool_dir);
    let mut config = fixture.config();
    config.home = home.clone();
    let inherited_state = fixture.home.with_file_name("unrelated-state");
    std::env::remove_var("MOBE_HOME");
    std::env::set_var("HARNESS_STATE_DIR", &inherited_state);
    let changes = app_environment(None, Some(&fixture.user_home)).unwrap();
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    let gui = prepare_gui(&config, &runner)
        .unwrap()
        .with_environment(changes);
    let calls = runner.calls();
    assert_eq!(calls.len(), 1);
    let base = vec![(
        OsString::from("HARNESS_STATE_DIR"),
        inherited_state.into_os_string(),
    )];
    let init_environment = apply_environment(base.clone(), calls[0].command.environment());
    let gui_environment = apply_environment(base, gui.environment());
    std::env::remove_var("HARNESS_STATE_DIR");
    assert_eq!(init_environment, gui_environment);
    assert_eq!(
        init_environment,
        vec![(OsString::from("MOBE_HOME"), home.into_os_string())]
    );
}

#[test]
fn fresh_install_runs_exact_processes_and_writes_ready_last() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let runner = FakeRunner::succeeding(&fixture);
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    let calls = runner.calls();
    assert_eq!(calls.len(), 2);

    let install = &calls[0];
    assert!(is_installer(install));
    assert_eq!(string_arguments(install), ["-s"]);
    assert_eq!(install.stdin, EMBEDDED_INSTALL_SCRIPT);
    assert_eq!(install.timeout, Duration::from_secs(17));
    assert_eq!(install.stop_budget, StopBudget::PLANNED);
    assert!(install.output_limit > 0 && install.output_limit <= 64 * 1024);
    assert!(install.command.environment().contains(&EnvChange::Set(
        OsString::from("MOBE_TRACK"),
        OsString::from("stable")
    )));

    let init = &calls[1];
    assert_eq!(init.command.program(), interpreter(&fixture.tool_dir));
    assert!(init.command.program().is_absolute());
    assert!(is_init(init));
    assert_eq!(init.timeout, Duration::from_secs(5));
    assert_eq!(init.stop_budget, StopBudget::PLANNED);
    assert!(init.stdin.is_empty());

    assert_eq!(command.program(), interpreter(&fixture.tool_dir));
    assert_eq!(command.prefix(), INSTALLED_PREFIX);
    assert_eq!(
        CLI_ARGS,
        ["gui", "--no-open", "--json", "--port", "0", "--stdin-stop"]
    );
    fixture.assert_state("ready");
    assert_no_force(&runner);
}

#[test]
fn app_owned_installing_resumes_even_with_an_unreceipted_partial_tool_environment() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    fixture.write_state("installing");
    create_interpreter(&fixture.tool_dir);
    let runner = FakeRunner::succeeding(&fixture);
    prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(runner.installer_calls(), 1);
    assert_eq!(runner.init_calls(), 1);
    fixture.assert_state("ready");
    assert_no_force(&runner);
}

#[test]
fn installing_adopts_authoritative_receipt_root_and_only_initializes() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let predicted = fixture.tool_dir.clone();
    let authoritative = fixture.tool_dir.with_file_name("configured-uv-tools");
    let installed = create_interpreter(&authoritative);
    write_receipt(&fixture.receipt, &authoritative, "0.5.6");
    write_state(&fixture.state, "installing", &fixture.home, &predicted);
    let state = fixture.state.clone();
    let expected_tool_dir = authoritative.clone();
    let runner = FakeRunner::new(move |request| {
        assert!(is_init(request));
        assert_state(&state, "installed");
        assert_eq!(state_value(&state)["tool_dir"], json!(expected_tool_dir));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    let command = prepare_gui(&fixture.config(), &runner).unwrap();

    assert_eq!(command.program(), installed);
    assert_eq!(runner.installer_calls(), 0);
    assert_eq!(runner.init_calls(), 1);
    fixture.assert_state("ready");
    assert_eq!(
        state_value(&fixture.state)["tool_dir"],
        json!(authoritative)
    );
}

#[test]
fn non_installing_receipt_root_mismatches_remain_fail_closed() {
    let _env_guard = env_guard();
    for state in ["installed", "ready"] {
        let fixture = Fixture::new();
        let authoritative = fixture.tool_dir.with_file_name("configured-uv-tools");
        write_receipt(&fixture.receipt, &authoritative, "0.5.6");
        fixture.write_state(state);
        let runner = FakeRunner::new(|_| panic!("conflicting state must not run"));
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(
            error,
            BootstrapError::Repair(BootstrapRepair::ConflictingState)
        ));
        assert!(runner.calls().is_empty());
        fixture.assert_state(state);
    }
}

#[test]
fn installed_retries_only_init() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    fixture.write_state("installed");
    let runner = FakeRunner::new(|_| Ok(output(0, r#"{"service":{"ok":true}}"#)));
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(runner.installer_calls(), 0);
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(command.program(), installed);
    fixture.assert_state("ready");
}

#[test]
fn deleted_ready_home_is_reinitialized_without_reinstall_before_ensure_app_home() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    let home = fixture.user_home.join(".mobe");
    fs::create_dir_all(&home).unwrap();
    write_state(&fixture.state, "ready", &home, &fixture.tool_dir);
    let mut config = fixture.config();
    config.home = home.clone();
    let changes = app_environment(None, Some(&fixture.user_home)).unwrap();
    fs::remove_dir(&home).unwrap();

    let state = fixture.state.clone();
    let expected_home = home.clone();
    let runner = FakeRunner::new(move |request| {
        assert!(is_init(request));
        assert!(expected_home.is_dir());
        assert_state(&state, "installed");
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let command = prepare_gui(&config, &runner).unwrap();
    ensure_app_home(&changes).unwrap();

    assert_eq!(command.program(), installed);
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(runner.installer_calls(), 0);
    fixture.assert_state("ready");
}

#[test]
fn deleted_explicit_ready_home_is_not_recreated_by_the_shell() {
    let _env_guard = env_guard();
    let _environment = EnvironmentSnapshot::new();
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    fs::remove_dir(&fixture.home).unwrap();
    std::env::set_var("MOBE_HOME", &fixture.home);
    let changes =
        app_environment(Some(fixture.home.as_os_str()), Some(&fixture.user_home)).unwrap();
    let home = fixture.home.clone();
    let state = fixture.state.clone();
    let runner = FakeRunner::new(move |request| {
        assert!(is_init(request));
        assert!(!home.exists());
        assert_state(&state, "installed");
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    prepare_gui(&fixture.config(), &runner).unwrap();
    ensure_app_home(&changes).unwrap();

    assert!(!fixture.home.exists());
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(runner.installer_calls(), 0);
    fixture.assert_state("ready");
}

#[test]
fn invalid_default_home_fails_before_any_bootstrap_process() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    fs::remove_dir(&fixture.home).unwrap();
    fs::write(&fixture.home, "not a directory").unwrap();
    let runner = FakeRunner::new(|_| panic!("invalid home must not run bootstrap"));

    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();

    assert!(matches!(error, BootstrapError::Home));
    assert!(runner.calls().is_empty());
    assert!(!fixture.state.exists());
}

#[test]
fn ready_with_matching_home_and_receipt_launches_without_bootstrap_processes() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    fixture.write_state("ready");
    let runner = FakeRunner::new(|_| panic!("ready launch must not run installer or init"));
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(command.program(), installed);
    assert!(runner.calls().is_empty());
    fixture.assert_state("ready");
}

#[test]
fn valid_older_and_newer_installs_never_reinstall() {
    let _env_guard = env_guard();
    for version in ["0.0.1", "999.99.99"] {
        let fixture = Fixture::new();
        let installed = fixture.install(version);
        fixture.write_state("ready");
        let runner = FakeRunner::new(|_| panic!("valid install must not be replaced"));
        let command = prepare_gui(&fixture.config(), &runner).unwrap();
        assert_eq!(command.program(), installed);
        assert!(runner.calls().is_empty(), "version {version}");
    }
}

#[test]
fn unreceipted_tool_environment_fails_closed_without_install_or_force() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    create_interpreter(&fixture.tool_dir);
    let runner = FakeRunner::new(|_| panic!("repair must not spawn a process"));
    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
    assert!(matches!(
        error,
        BootstrapError::Repair(BootstrapRepair::UnreceiptedToolEnvironment)
    ));
    assert!(runner.calls().is_empty());
    assert!(!fixture.state.exists());
    assert_no_force(&runner);
}

#[test]
fn tool_directory_permission_error_fails_closed_before_installing_or_running() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    create_interpreter(&fixture.tool_dir);
    let runner = FakeRunner::new(|_| Err(ProcessError::Io));
    fs::set_permissions(&fixture.tool_dir, fs::Permissions::from_mode(0o000)).unwrap();
    let result = prepare_gui(&fixture.config(), &runner);
    fs::set_permissions(&fixture.tool_dir, fs::Permissions::from_mode(0o700)).unwrap();

    let error = result.unwrap_err();
    assert!(matches!(
        error,
        BootstrapError::State | BootstrapError::Repair(_)
    ));
    assert!(runner.calls().is_empty());
    assert!(!fixture.state.exists());
}

#[test]
fn valid_receipt_with_missing_interpreter_fails_closed_without_install_or_force() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fs::remove_file(interpreter(&fixture.tool_dir)).unwrap();
    fixture.write_state("ready");
    let runner = FakeRunner::new(|_| panic!("repair must not spawn a process"));
    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
    assert!(matches!(
        error,
        BootstrapError::Repair(BootstrapRepair::MissingInterpreter)
    ));
    assert!(runner.calls().is_empty());
    fixture.assert_state("ready");
    assert_no_force(&runner);
}

#[test]
fn malformed_or_conflicting_state_never_turns_into_a_fresh_install() {
    let _env_guard = env_guard();
    let malformed = Fixture::new();
    fs::create_dir_all(malformed.state.parent().unwrap()).unwrap();
    fs::write(&malformed.state, "{not JSON").unwrap();
    fs::set_permissions(&malformed.state, fs::Permissions::from_mode(0o600)).unwrap();
    let runner = FakeRunner::new(|_| panic!("malformed state must fail closed"));
    assert!(prepare_gui(&malformed.config(), &runner).is_err());
    assert!(runner.calls().is_empty());

    for state in ["installed", "ready"] {
        let fixture = Fixture::new();
        fixture.write_state(state);
        let runner = FakeRunner::new(|_| panic!("conflicting state must fail closed"));
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(
            error,
            BootstrapError::Repair(BootstrapRepair::ConflictingState)
        ));
        assert!(runner.calls().is_empty());
        assert_no_force(&runner);
    }
}

#[test]
fn every_init_failure_preserves_installed_and_retries_init_without_reinstall() {
    let _env_guard = env_guard();
    for (label, failure) in [
        ("nonzero", output(9, r#"{"service":{"ok":true}}"#)),
        ("malformed", output(0, "not JSON")),
        ("service false", output(0, r#"{"service":{"ok":false}}"#)),
    ] {
        let fixture = Fixture::new();
        fixture.install("0.5.6");
        fixture.write_state("installed");
        let runner = FakeRunner::new(move |_| Ok(failure.clone()));
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(error, BootstrapError::RetryInit), "{label}");
        assert_eq!(runner.installer_calls(), 0, "{label}");
        assert_eq!(runner.init_calls(), 1, "{label}");
        fixture.assert_state("installed");

        let retry = FakeRunner::new(|_| Ok(output(0, r#"{"service":{"ok":true}}"#)));
        prepare_gui(&fixture.config(), &retry).unwrap();
        assert_eq!(retry.installer_calls(), 0, "{label}");
        assert_eq!(retry.init_calls(), 1, "{label}");
        fixture.assert_state("ready");
    }
}

#[test]
fn install_failure_leaves_resumable_installing_and_never_false_ready() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let runner = FakeRunner::new(|_| Ok(output(1, "download failed")));
    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInstall));
    assert_eq!(runner.installer_calls(), 1);
    assert_eq!(runner.init_calls(), 0);
    fixture.assert_state("installing");

    let retry = FakeRunner::succeeding(&fixture);
    prepare_gui(&fixture.config(), &retry).unwrap();
    assert_eq!(retry.installer_calls(), 1);
    assert_eq!(retry.init_calls(), 1);
    fixture.assert_state("ready");
}

#[test]
fn install_and_init_have_independent_finite_timeouts() {
    let _env_guard = env_guard();
    let installing = Fixture::new();
    let install_runner = FakeRunner::new(|_| Err(ProcessError::Timeout));
    let error = prepare_gui(&installing.config(), &install_runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInstall));
    let install = install_runner.calls().remove(0);
    assert_eq!(install.timeout, Duration::from_secs(17));

    let installed = Fixture::new();
    installed.install("0.5.6");
    installed.write_state("installed");
    let init_runner = FakeRunner::new(|_| Err(ProcessError::Timeout));
    let error = prepare_gui(&installed.config(), &init_runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInit));
    let init = init_runner.calls().remove(0);
    assert_eq!(init.timeout, Duration::from_secs(5));
    assert_ne!(install.timeout, init.timeout);
    assert_eq!(init_runner.installer_calls(), 0);
    installed.assert_state("installed");
}

#[test]
fn near_simultaneous_bootstrap_runs_at_most_one_installer_and_one_home() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let config = fixture.config();
    let receipt = fixture.receipt.clone();
    let tool_dir = fixture.tool_dir.clone();
    let state = fixture.state.clone();
    let installs = Arc::new(AtomicUsize::new(0));
    let (entered_sender, entered_receiver) = mpsc::channel();
    let (release_sender, release_receiver) = mpsc::channel();
    let release_receiver = Mutex::new(release_receiver);
    let runner = Arc::new(FakeRunner::new(move |request| {
        if is_installer(request) {
            let attempt = installs.fetch_add(1, Ordering::SeqCst) + 1;
            if attempt == 1 {
                entered_sender.send(()).unwrap();
                release_receiver.lock().unwrap().recv().unwrap();
            }
            write_receipt(&receipt, &tool_dir, "0.5.6");
            Ok(output(0, ""))
        } else {
            assert_eq!(state_value(&state)["home"], json!(config.home));
            Ok(output(0, r#"{"service":{"ok":true}}"#))
        }
    }));

    let first_runner = Arc::clone(&runner);
    let first_config = fixture.config();
    let first = std::thread::spawn(move || prepare_gui(&first_config, first_runner.as_ref()));
    entered_receiver
        .recv_timeout(Duration::from_secs(5))
        .expect("first installer did not arrive");
    let second_runner = Arc::clone(&runner);
    let second_config = fixture.config();
    let second = std::thread::spawn(move || prepare_gui(&second_config, second_runner.as_ref()));
    release_sender.send(()).unwrap();

    let first_command = first.join().unwrap().unwrap();
    let second_command = second.join().unwrap().unwrap();
    assert_eq!(first_command, second_command);
    assert_eq!(runner.installer_calls(), 1);
    assert!(runner.init_calls() >= 1);
    fixture.assert_state("ready");
    assert_eq!(state_value(&fixture.state)["home"], json!(fixture.home));
    assert!(!fixture.user_home.join(".mobe").exists());
    assert_no_force(&runner);
}

#[test]
fn bootstrap_logs_are_private_bounded_and_stage_errors_hide_process_output() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    let secret = "CREDENTIAL-MUST-NOT-REACH-THE-WEBVIEW";
    let runner = FakeRunner::new(move |_| {
        let mut result = output(1, "installer failed");
        result.stderr = format!("{secret}\n{}", "x".repeat(48 * 1024)).into_bytes();
        Ok(result)
    });
    for _ in 0..3 {
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(error, BootstrapError::RetryInstall));
        assert!(!format!("{error} {error:?}").contains(secret));
        fixture.assert_state("installing");
    }
    let log = fixture.log_dir.join("bootstrap.log");
    let metadata = fs::metadata(&log).unwrap();
    assert!(
        metadata.len() <= 64 * 1024,
        "log grew to {}",
        metadata.len()
    );
    assert_private(&log);
    assert_private(&fixture.state);
}

#[test]
fn launcher_override_bypasses_every_bootstrap_state_and_process_step() {
    let _env_guard = env_guard();
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    let before_receipt = fs::read(&fixture.receipt).unwrap();
    let before_state = fs::read(&fixture.state).unwrap();
    let mut config = fixture.config();
    config.launcher_override = Some(OsString::from("/opt/fake-mobe"));
    config.receipt_path = fixture.receipt.with_file_name("missing.json");
    config.state_path = fixture.state.with_file_name("missing-state.json");
    let runner = FakeRunner::new(|_| panic!("override must not spawn bootstrap processes"));
    let command = prepare_gui(&config, &runner).unwrap();
    assert_eq!(command.program(), Path::new("/opt/fake-mobe"));
    assert!(command.prefix().is_empty());
    assert!(runner.calls().is_empty());
    assert!(!config.state_path.exists());
    assert!(!fixture.log_dir.exists());
    assert_eq!(fs::read(&fixture.receipt).unwrap(), before_receipt);
    assert_eq!(fs::read(&fixture.state).unwrap(), before_state);
}

#[test]
fn real_runner_passes_fixed_args_and_stdin_then_closes_stdin() {
    let _env_guard = env_guard();
    let mut request = supervised_request("printf '%s\\n' \"$0\" \"$@\"\ncat\n");
    request.args = vec!["argv0".into(), "fixed-one".into(), "fixed two".into()];
    request.stdin = b"first\nsecond\n".to_vec();
    let result = ChildProcessRunner.run(&request).unwrap();
    assert_eq!(result.status, Some(0));
    assert_eq!(
        String::from_utf8(result.stdout).unwrap(),
        "argv0\nfixed-one\nfixed two\nfirst\nsecond\n"
    );
}

#[test]
fn real_runner_propagates_exit_status() {
    let _env_guard = env_guard();
    let request = supervised_request("exit 7");
    assert_eq!(ChildProcessRunner.run(&request).unwrap().status, Some(7));
}

#[test]
fn real_runner_bounds_output_before_an_unbounded_line_is_buffered() {
    let _env_guard = env_guard();
    let body =
        "i=0\nwhile [ $i -lt 128 ]; do printf xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; i=$((i+1)); done\n";
    let mut request = supervised_request(body);
    request.output_limit = 64;
    assert!(matches!(
        ChildProcessRunner.run(&request),
        Err(ProcessError::OutputTooLarge)
    ));
}

#[test]
fn real_runner_timeout_stops_and_reaps_the_existing_process_group() {
    let _env_guard = env_guard();
    let dir = tempdir().unwrap();
    let leader_file = dir.path().join("leader.pid");
    let grandchild_file = dir.path().join("grandchild.pid");
    let body = format!(
        "trap '' TERM\necho $$ > '{}'\nsleep 300 &\necho $! > '{}'\nexec 0</dev/null\nwhile :; do sleep 1; done\n",
        leader_file.display(),
        grandchild_file.display()
    );
    let mut request = supervised_request(&body);
    request.timeout = Duration::from_millis(300);
    let started = Instant::now();
    assert!(matches!(
        ChildProcessRunner.run(&request),
        Err(ProcessError::Timeout)
    ));
    assert!(started.elapsed() < Duration::from_secs(5));
    let leader = read_pid(&leader_file);
    let grandchild = read_pid(&grandchild_file);
    assert_gone(leader);
    assert_gone(grandchild);
}

fn supervised_request(body: &str) -> ProcessRequest {
    ProcessRequest {
        command: LaunchCommand::new("/bin/sh").with_prefix(["-c", body]),
        args: Vec::new(),
        stdin: Vec::new(),
        timeout: Duration::from_secs(5),
        stop_budget: QUICK,
        output_limit: 1024,
    }
}

fn wait_for_pid(path: &Path) -> i32 {
    for _ in 0..250 {
        if let Ok(text) = fs::read_to_string(path) {
            if let Ok(pid) = text.trim().parse() {
                return pid;
            }
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    panic!("child did not write {}", path.display());
}

fn exercise_external_quit(stage: &str) {
    let dir = tempdir().unwrap();
    let leader_file = dir.path().join("leader.pid");
    let grandchild_file = dir.path().join("grandchild.pid");
    let body = format!(
        "trap '' TERM\necho $$ > '{}'\n( trap '' TERM; exec 0</dev/null 1>&- 2>&-; while :; do sleep 1; done ) &\necho $! > '{}'\nexec 0</dev/null 1>&- 2>&-\nwhile :; do sleep 1; done\n",
        leader_file.display(),
        grandchild_file.display()
    );
    let slot = BootstrapChildSlot::default();
    let runner = SupervisedChildProcessRunner::new(slot.clone());
    let worker = std::thread::spawn(move || runner.run(&supervised_request(&body)));
    let leader = wait_for_pid(&leader_file);
    let grandchild = wait_for_pid(&grandchild_file);
    assert!(slot.is_registered(), "{stage} child was not registered");
    let started = Instant::now();
    slot.stop_with(QUICK).unwrap();
    let _ = worker.join().unwrap();
    assert!(started.elapsed() < Duration::from_secs(2));
    assert!(!slot.is_registered(), "{stage} slot was not cleared");
    assert_gone(leader);
    assert_gone(grandchild);

    let reopened_slot = BootstrapChildSlot::default();
    let reopened = SupervisedChildProcessRunner::new(reopened_slot.clone());
    assert_eq!(
        reopened.run(&supervised_request("exit 0")).unwrap().status,
        Some(0)
    );
    assert!(!reopened_slot.is_registered());
    assert!(
        !alive(leader) && !alive(grandchild),
        "old {stage} coexisted"
    );
}

#[test]
fn external_quit_stops_install_and_init_groups_before_new_attempts() {
    for stage in ["install", "init"] {
        exercise_external_quit(stage);
    }
}

#[test]
fn pre_stopped_supervised_runner_never_spawns_a_bootstrap_child() {
    let dir = tempdir().unwrap();
    let marker = dir.path().join("must-not-spawn");
    let slot = BootstrapChildSlot::default();
    slot.stop_with(QUICK).unwrap();
    let runner = SupervisedChildProcessRunner::new(slot.clone());
    let body = format!("printf escaped > '{}'", marker.display());
    assert!(matches!(
        runner.run(&supervised_request(&body)),
        Err(ProcessError::Io)
    ));
    assert!(!marker.exists() && !slot.is_registered());
}

fn read_pid(path: &Path) -> i32 {
    fs::read_to_string(path).unwrap().trim().parse().unwrap()
}

fn alive(pid: i32) -> bool {
    let signalled = unsafe { libc::kill(pid, 0) == 0 };
    signalled && !exited_unreaped(pid)
}

fn exited_unreaped(pid: i32) -> bool {
    fs::read_to_string(format!("/proc/{pid}/stat"))
        .ok()
        .and_then(|stat| {
            stat.rsplit_once(')')
                .map(|(_, rest)| rest.trim_start().starts_with('Z'))
        })
        .unwrap_or(false)
}

fn assert_gone(pid: i32) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while alive(pid) && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(20));
    }
    let survived = alive(pid);
    if survived {
        unsafe { libc::kill(pid, libc::SIGKILL) };
    }
    assert!(!survived, "process {pid} survived");
}
