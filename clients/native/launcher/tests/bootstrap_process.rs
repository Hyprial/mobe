#![cfg(unix)]
//! Test-first process orchestration for the shared installed desktop runtime.
//!
//! Fake process results exercise real receipt resolution and logging. Real
//! process tests exercise the same child runner used by the desktop shell.

mod offline_support;
use mobe_shell_launcher::{
    app_environment, apply_environment, ensure_app_home, prepare_gui, BootstrapChildSlot,
    BootstrapConfig, BootstrapError, BootstrapRepair, ChildProcessRunner, EnvChange, LaunchCommand,
    ProcessError, ProcessOutput, ProcessRequest, ProcessRunner, StopBudget,
    SupervisedChildProcessRunner, CLI_ARGS, INSTALLED_PREFIX,
};
use offline_support::{is_codesign, is_installer, populate_seed_markers};
use serde_json::json;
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
struct Fixture {
    _dir: TempDir,
    app_bundle: PathBuf,
    resource_dir: PathBuf,
    seed_dir: PathBuf,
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
        let app_bundle = dir.path().join("mobe.app");
        let resource_dir = app_bundle.join("Contents/Resources");
        let seed_dir = resource_dir.join("offline-seed");
        populate_seed_markers(&seed_dir);
        let home = dir.path().join("home");
        fs::create_dir(&home).unwrap();
        Self {
            app_bundle,
            resource_dir,
            seed_dir,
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
            explicit_home: false,
            log_dir: self.log_dir.clone(),
            launcher_override: None,
            resource_dir: Some(self.resource_dir.clone()),
            uv_tool_dir: None,
            xdg_data_home: None,
            user_home: Some(self.user_home.clone()),
            install_service: true,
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
        Self::new(move |request| {
            if is_codesign(request) {
                Ok(output(0, ""))
            } else if is_installer(request) {
                write_receipt(&receipt, &tool_dir, "0.5.6");
                Ok(output(0, ""))
            } else {
                Ok(output(0, r#"{"service":{"ok":true}}"#))
            }
        })
    }

    fn calls(&self) -> Vec<ProcessRequest> {
        lock(&self.calls).clone()
    }

    fn codesign_calls(&self) -> usize {
        self.calls().iter().filter(|call| is_codesign(call)).count()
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
    let fixture = Fixture::new();
    fixture.install("0.5.6");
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
    let changes =
        app_environment(Some(fixture.home.as_os_str()), Some(&fixture.user_home)).unwrap();
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    let mut config = fixture.config();
    config.explicit_home = true;
    let gui = prepare_gui(&config, &runner)
        .unwrap()
        .with_environment(changes);
    let calls = runner.calls();
    assert_eq!(calls.len(), 1);
    let mut init_environment = apply_environment(base.clone(), calls[0].command.environment());
    let mut gui_environment = apply_environment(base.clone(), gui.environment());
    init_environment.sort();
    gui_environment.sort();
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
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    let home = fixture.user_home.join(".mobe");
    fs::create_dir_all(&home).unwrap();
    let mut config = fixture.config();
    config.home = home.clone();
    let inherited_state = fixture.home.with_file_name("unrelated-state");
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
    assert_eq!(init_environment, gui_environment);
    assert_eq!(
        init_environment,
        vec![(OsString::from("MOBE_HOME"), home.into_os_string())]
    );
}

#[test]
fn fresh_install_runs_exact_processes_without_writing_shell_state() {
    let fixture = Fixture::new();
    let runner = FakeRunner::succeeding(&fixture);
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    let calls = runner.calls();
    let is_macos = cfg!(target_os = "macos");
    assert_eq!(calls.len(), if is_macos { 3 } else { 2 });
    let install = if is_macos {
        let codesign = &calls[0];
        assert!(is_codesign(codesign));
        let expected_app = fs::canonicalize(&fixture.app_bundle)
            .unwrap()
            .to_string_lossy()
            .into_owned();
        assert_eq!(
            string_arguments(codesign),
            ["--verify", "--deep", "--strict", &expected_app]
        );
        &calls[1]
    } else {
        &calls[0]
    };
    assert!(is_installer(install));
    if is_macos {
        let expected_seed = fs::canonicalize(&fixture.seed_dir)
            .unwrap()
            .to_string_lossy()
            .into_owned();
        assert_eq!(
            string_arguments(install),
            ["-s", "--", "--local-seed", &expected_seed]
        );
    } else {
        assert_eq!(string_arguments(install), ["-s"]);
    }
    assert_eq!(install.stdin, EMBEDDED_INSTALL_SCRIPT);
    assert_eq!(install.timeout, Duration::from_secs(17));
    assert_eq!(install.stop_budget, StopBudget::BOOTSTRAP);
    assert!(install.output_limit > 0 && install.output_limit <= 64 * 1024);
    let download_override = (
        OsString::from("MOBE_DL_BASE"),
        OsString::from("https://downloads.example.invalid"),
    );
    let environment = apply_environment(
        vec![
            download_override.clone(),
            ("MOBE_TRACK".into(), "nightly".into()),
        ],
        install.command.environment(),
    );
    assert_eq!(environment.contains(&download_override), !is_macos);
    assert!(environment.contains(&("MOBE_TRACK".into(), "stable".into())));
    assert!(!environment.contains(&("MOBE_TRACK".into(), "nightly".into())));

    let init = calls.last().unwrap();
    assert_eq!(init.command.program(), interpreter(&fixture.tool_dir));
    assert!(init.command.program().is_absolute());
    assert!(is_init(init));
    assert_eq!(init.timeout, Duration::from_secs(5));
    assert_eq!(init.stop_budget, StopBudget::BOOTSTRAP);
    assert!(init.stdin.is_empty());

    assert_eq!(command.program(), interpreter(&fixture.tool_dir));
    assert_eq!(command.prefix(), INSTALLED_PREFIX);
    assert_eq!(
        CLI_ARGS,
        ["gui", "--no-open", "--json", "--port", "0", "--stdin-stop"]
    );
    assert!(!fixture.state.exists());
    assert_no_force(&runner);
}

#[test]
fn deleted_receipt_triggers_install_even_after_legacy_ready() {
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    fs::remove_file(&fixture.receipt).unwrap();
    let runner = FakeRunner::new({
        let receipt = fixture.receipt.clone();
        let tool_dir = fixture.tool_dir.clone();
        move |request| {
            if is_codesign(request) {
                Ok(output(0, ""))
            } else if is_installer(request) {
                write_receipt(&receipt, &tool_dir, "0.5.6");
                Ok(output(0, ""))
            } else {
                assert!(is_init(request));
                Ok(output(0, r#"{"service":{"ok":true}}"#))
            }
        }
    });
    prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(runner.installer_calls(), 1);
    assert_eq!(runner.init_calls(), 1);
    assert_no_force(&runner);
}

#[test]
fn changed_receipt_tool_dir_is_adopted_after_legacy_ready() {
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    let tool_dir = fixture.tool_dir.with_file_name("new-tools");
    write_receipt(&fixture.receipt, &tool_dir, "0.5.7");
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let old_state = fs::read(&fixture.state).unwrap();
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(fs::read(&fixture.state).unwrap(), old_state);
    assert_eq!(command.program(), interpreter(&tool_dir));
    assert_eq!(runner.calls()[0].command.program(), command.program());
    assert_eq!(runner.installer_calls(), 0);
}

#[test]
fn explicit_home_does_not_change_default_home_with_shared_config() {
    let fixture = Fixture::new();
    let default_home = fixture.user_home.join(".mobe");
    fs::create_dir_all(&default_home).unwrap();
    let sentinel = default_home.join("sentinel");
    fs::write(&sentinel, "default home").unwrap();
    let installed = fixture.install("0.5.6");
    let receipt_before = fs::read(&fixture.receipt).unwrap();
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let mut explicit_config = fixture.config();
    explicit_config.explicit_home = true;
    assert_eq!(
        prepare_gui(&explicit_config, &runner).unwrap().program(),
        installed
    );
    let mut default_config = fixture.config();
    default_config.home = default_home.clone();
    assert_eq!(
        prepare_gui(&default_config, &runner).unwrap().program(),
        installed
    );
    let calls = runner.calls();
    for (call, home) in calls.iter().zip([&fixture.home, &default_home]) {
        assert!(call.command.environment().contains(&EnvChange::Set(
            OsString::from("MOBE_HOME"),
            home.clone().into_os_string(),
        )));
    }
    assert_eq!(runner.init_calls(), 2);
    assert_eq!(fs::read(&fixture.receipt).unwrap(), receipt_before);
    assert_eq!(fs::read_to_string(&sentinel).unwrap(), "default home");
    assert_eq!(fs::read_dir(default_home).unwrap().count(), 1);
    assert!(!fixture.state.exists());
}

#[test]
fn installed_retries_only_init() {
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    let runner = FakeRunner::new(|_| Ok(output(0, r#"{"service":{"ok":true}}"#)));
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(runner.installer_calls(), 0);
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(command.program(), installed);
}

#[test]
fn deleted_ready_home_is_reinitialized_without_reinstall_before_ensure_app_home() {
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    let home = fixture.user_home.join(".mobe");
    fs::create_dir_all(&home).unwrap();
    write_state(&fixture.state, "ready", &home, &fixture.tool_dir);
    let mut config = fixture.config();
    config.home = home.clone();
    let changes = app_environment(None, Some(&fixture.user_home)).unwrap();
    fs::remove_dir(&home).unwrap();

    let expected_home = home.clone();
    let runner = FakeRunner::new(move |request| {
        assert!(is_init(request));
        assert!(expected_home.is_dir());
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let command = prepare_gui(&config, &runner).unwrap();
    ensure_app_home(&changes).unwrap();

    assert_eq!(command.program(), installed);
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(runner.installer_calls(), 0);
}

#[test]
fn deleted_explicit_ready_home_is_not_recreated_by_the_shell() {
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    fs::remove_dir(&fixture.home).unwrap();
    let changes =
        app_environment(Some(fixture.home.as_os_str()), Some(&fixture.user_home)).unwrap();
    let home = fixture.home.clone();
    let runner = FakeRunner::new(move |request| {
        assert!(is_init(request));
        assert!(!home.exists());
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });

    let mut config = fixture.config();
    config.explicit_home = true;
    prepare_gui(&config, &runner).unwrap();
    ensure_app_home(&changes).unwrap();

    assert!(!fixture.home.exists());
    assert_eq!(runner.init_calls(), 1);
    assert_eq!(runner.installer_calls(), 0);
}

#[test]
fn invalid_default_home_fails_before_any_bootstrap_process() {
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
fn ready_is_rechecked_on_reopen_without_reinstall() {
    let fixture = Fixture::new();
    let installed = fixture.install("0.5.6");
    fixture.write_state("ready");
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    for _ in 0..2 {
        let command = prepare_gui(&fixture.config(), &runner).unwrap();
        assert_eq!(command.program(), installed);
    }
    assert_eq!(runner.init_calls(), 2);
    assert_eq!(runner.installer_calls(), 0);
}

#[test]
fn valid_older_and_newer_installs_never_reinstall() {
    for version in ["0.0.1", "999.99.99"] {
        let fixture = Fixture::new();
        let installed = fixture.install(version);
        fixture.write_state("ready");
        let runner = FakeRunner::new(|request| {
            assert!(is_init(request));
            Ok(output(0, r#"{"service":{"ok":true}}"#))
        });
        let command = prepare_gui(&fixture.config(), &runner).unwrap();
        assert_eq!(command.program(), installed);
        assert_eq!(runner.installer_calls(), 0, "version {version}");
    }
}

#[test]
fn valid_receipt_with_missing_interpreter_fails_closed_without_install_or_force() {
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
    assert_no_force(&runner);
}

#[test]
fn invalid_receipt_requests_repair_without_spawning_a_child() {
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fs::write(&fixture.receipt, "not JSON").unwrap();
    let runner = FakeRunner::new(|_| panic!("invalid receipt must not spawn"));
    assert!(matches!(
        prepare_gui(&fixture.config(), &runner),
        Err(BootstrapError::Repair(BootstrapRepair::InvalidInstall))
    ));
}

#[test]
fn valid_receipt_does_not_depend_on_the_install_lock() {
    let fixture = Fixture::new();
    let interpreter = fixture.install("0.5.6");
    let lock_path = fixture.receipt.with_file_name("shell-bootstrap.lock");
    fs::create_dir(&lock_path).unwrap();
    let runner = FakeRunner::new(|request| {
        assert!(is_init(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    assert_eq!(command.program(), interpreter);
    assert_eq!(runner.init_calls(), 1);
    assert!(lock_path.is_dir());
}

#[test]
fn held_install_lock_times_out_without_spawning_a_second_installer() {
    let fixture = Fixture::new();
    let mut waiting_config = fixture.config();
    waiting_config.install_timeout = Duration::from_millis(25);
    let runner = FakeRunner::new(move |request| {
        if is_codesign(request) {
            return Ok(output(0, ""));
        }
        assert!(is_installer(request));
        let waiting = FakeRunner::new(|_| panic!("lock waiter must not spawn"));
        assert!(matches!(
            prepare_gui(&waiting_config, &waiting),
            Err(BootstrapError::Lock)
        ));
        Ok(output(1, "installer failed"))
    });
    assert!(matches!(
        prepare_gui(&fixture.config(), &runner),
        Err(BootstrapError::RetryInstall)
    ));
    let lock = fixture.receipt.with_file_name("shell-bootstrap.lock");
    assert_private(&lock);
    assert_eq!(fs::metadata(lock).unwrap().len(), 0);
}

#[test]
fn only_a_confirmed_service_install_failure_allows_a_one_time_no_service_retry() {
    let fixture = Fixture::new();
    fixture.install("0.5.6.1");
    let record = r#"{"ok":true,"service":{"ok":false,"reason":"service-install-failed"}}"#;
    let failed = FakeRunner::new(move |_| Ok(output(0, record)));
    let mut config = fixture.config();
    let error = prepare_gui(&config, &failed).unwrap_err();
    assert!(matches!(error, BootstrapError::ServiceInstallFailed));
    assert_eq!(failed.init_calls(), 1);
    assert_eq!(failed.installer_calls(), 0);
    let nonzero = FakeRunner::new(move |_| Ok(output(1, record)));
    assert!(matches!(
        prepare_gui(&config, &nonzero),
        Err(BootstrapError::RetryInit)
    ));
    config.install_service = false;
    let once = FakeRunner::new(|request| {
        assert_eq!(request.args[1], "--no-service");
        Ok(output(0, r#"{"ok":true}"#))
    });
    prepare_gui(&config, &once).unwrap();
    assert_eq!(once.calls().len(), 1);
    assert_eq!(once.installer_calls(), 0);
}

#[test]
fn every_init_failure_preserves_installed_and_retries_init_without_reinstall() {
    for (label, failure) in [
        ("nonzero", output(9, r#"{"service":{"ok":true}}"#)),
        ("malformed", output(0, "not JSON")),
        ("service false", output(0, r#"{"service":{"ok":false}}"#)),
    ] {
        let fixture = Fixture::new();
        fixture.install("0.5.6");
        let runner = FakeRunner::new(move |_| Ok(failure.clone()));
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(error, BootstrapError::RetryInit), "{label}");
        assert_eq!(runner.installer_calls(), 0, "{label}");
        assert_eq!(runner.init_calls(), 1, "{label}");

        let retry = FakeRunner::new(|_| Ok(output(0, r#"{"service":{"ok":true}}"#)));
        prepare_gui(&fixture.config(), &retry).unwrap();
        assert_eq!(retry.installer_calls(), 0, "{label}");
        assert_eq!(retry.init_calls(), 1, "{label}");
    }
}

#[test]
fn install_failure_leaves_no_receipt_and_can_retry() {
    let fixture = Fixture::new();
    let runner = FakeRunner::new(|request| {
        if is_codesign(request) {
            Ok(output(0, ""))
        } else {
            Ok(output(1, "offline seed install failed"))
        }
    });
    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInstall));
    let expected_codesign = usize::from(cfg!(target_os = "macos"));
    assert_eq!(runner.codesign_calls(), expected_codesign);
    assert_eq!(runner.installer_calls(), 1);
    assert_eq!(runner.init_calls(), 0);
    assert!(!fixture.receipt.exists());
    assert!(!fixture.state.exists());

    let retry = FakeRunner::succeeding(&fixture);
    prepare_gui(&fixture.config(), &retry).unwrap();
    assert_eq!(retry.codesign_calls(), expected_codesign);
    assert_eq!(retry.installer_calls(), 1);
    assert_eq!(retry.init_calls(), 1);
}

#[test]
fn install_and_init_have_independent_finite_timeouts() {
    let installing = Fixture::new();
    let install_runner = FakeRunner::new(|request| {
        if is_codesign(request) {
            Ok(output(0, ""))
        } else {
            Err(ProcessError::Timeout)
        }
    });
    let error = prepare_gui(&installing.config(), &install_runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInstall));
    let install = install_runner.calls().pop().unwrap();
    assert_eq!(install.timeout, Duration::from_secs(17));

    let installed = Fixture::new();
    installed.install("0.5.6");
    let init_runner = FakeRunner::new(|_| Err(ProcessError::Timeout));
    let error = prepare_gui(&installed.config(), &init_runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInit));
    let init = init_runner.calls().remove(0);
    assert_eq!(init.timeout, Duration::from_secs(5));
    assert_ne!(install.timeout, init.timeout);
    assert_eq!(init_runner.installer_calls(), 0);
}

#[test]
fn near_simultaneous_bootstrap_runs_at_most_one_installer_and_one_home() {
    let fixture = Fixture::new();
    let receipt = fixture.receipt.clone();
    let tool_dir = fixture.tool_dir.clone();
    let installs = Arc::new(AtomicUsize::new(0));
    let (entered_sender, entered_receiver) = mpsc::channel();
    let (release_sender, release_receiver) = mpsc::channel();
    let release_receiver = Mutex::new(release_receiver);
    let runner = Arc::new(FakeRunner::new(move |request| {
        if is_codesign(request) {
            Ok(output(0, ""))
        } else if is_installer(request) {
            let attempt = installs.fetch_add(1, Ordering::SeqCst) + 1;
            if attempt == 1 {
                entered_sender.send(()).unwrap();
                release_receiver.lock().unwrap().recv().unwrap();
            }
            write_receipt(&receipt, &tool_dir, "0.5.6");
            Ok(output(0, ""))
        } else {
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
    assert_eq!(
        runner.codesign_calls(),
        usize::from(cfg!(target_os = "macos"))
    );
    assert_eq!(runner.installer_calls(), 1);
    assert_eq!(runner.init_calls(), 2);
    assert!(!fixture.user_home.join(".mobe").exists());
    assert_no_force(&runner);
}

#[test]
fn bootstrap_logs_are_private_bounded_and_stage_errors_hide_process_output() {
    let fixture = Fixture::new();
    let secret = "CREDENTIAL-MUST-NOT-REACH-THE-WEBVIEW";
    let runner = FakeRunner::new(move |request| {
        if is_codesign(request) {
            return Ok(output(0, ""));
        }
        let mut result = output(1, "installer failed");
        result.stderr = format!("{secret}\n{}", "x".repeat(48 * 1024)).into_bytes();
        Ok(result)
    });
    for _ in 0..3 {
        let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
        assert!(matches!(error, BootstrapError::RetryInstall));
        assert!(!format!("{error} {error:?}").contains(secret));
    }
    let log = fixture.log_dir.join("bootstrap.log");
    let metadata = fs::metadata(&log).unwrap();
    assert!(
        metadata.len() <= 64 * 1024,
        "log grew to {}",
        metadata.len()
    );
    assert_private(&log);
}

#[test]
fn launcher_override_bypasses_every_bootstrap_state_and_process_step() {
    let fixture = Fixture::new();
    fixture.install("0.5.6");
    fixture.write_state("ready");
    let before_receipt = fs::read(&fixture.receipt).unwrap();
    let before_state = fs::read(&fixture.state).unwrap();
    let mut config = fixture.config();
    config.launcher_override = Some(OsString::from("/opt/fake-mobe"));
    config.receipt_path = fixture.receipt.with_file_name("missing.json");
    let runner = FakeRunner::new(|_| panic!("override must not spawn bootstrap processes"));
    let command = prepare_gui(&config, &runner).unwrap();
    assert_eq!(command.program(), Path::new("/opt/fake-mobe"));
    assert!(command.prefix().is_empty());
    assert!(runner.calls().is_empty());
    assert!(!fixture.log_dir.exists());
    assert_eq!(fs::read(&fixture.receipt).unwrap(), before_receipt);
    assert_eq!(fs::read(&fixture.state).unwrap(), before_state);
}

#[test]
fn real_runner_passes_fixed_args_and_stdin_then_closes_stdin() {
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
    let request = supervised_request("exit 7");
    assert_eq!(ChildProcessRunner.run(&request).unwrap().status, Some(7));
}

#[test]
fn real_runner_bounds_output_before_an_unbounded_line_is_buffered() {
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
