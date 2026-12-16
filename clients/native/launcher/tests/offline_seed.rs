#![cfg(target_os = "macos")]
//! Fail-first tests for macOS offline-seed bootstrap selection and signature checks.
//!
//! Covers missing-receipt signature verification via `/usr/bin/codesign`,
//! fixed `--local-seed` installer arguments, sanitized environment (no
//! `MOBE_DL_BASE` or ambient `PATH`), fail-closed seed path checks without
//! online fallback, and receipt-reuse / repair bypass of the seed.

mod offline_support;
use mobe_shell_launcher::{
    apply_environment, prepare_gui, BootstrapConfig, BootstrapError, BootstrapRepair,
    ChildProcessRunner, LaunchCommand, ProcessError, ProcessOutput, ProcessRequest, ProcessRunner,
    StopBudget,
};
use offline_support::{is_codesign, is_installer, populate_seed_markers};
use serde_json::json;
use std::ffi::OsString;
use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};
use std::time::Duration;
use tempfile::{tempdir, TempDir};

const EMBEDDED_INSTALL_SCRIPT: &[u8] = include_bytes!("../../../../install.sh");

struct SeedFixture {
    _dir: TempDir,
    app_bundle: PathBuf,
    resource_dir: PathBuf,
    seed_dir: PathBuf,
    home: PathBuf,
    receipt: PathBuf,
    log_dir: PathBuf,
    tool_dir: PathBuf,
    user_home: PathBuf,
}

impl SeedFixture {
    fn new() -> Self {
        let dir = tempdir().unwrap();
        let app_bundle = dir.path().join("mobe.app");
        let resource_dir = app_bundle.join("Contents/Resources");
        let seed_dir = resource_dir.join("offline-seed");
        populate_seed_markers(&seed_dir);
        let home = dir.path().join("home");
        fs::create_dir_all(&home).unwrap();
        Self {
            app_bundle,
            resource_dir,
            seed_dir,
            home,
            receipt: dir.path().join("config/mobe/install.json"),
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

    fn canonical_app(&self) -> PathBuf {
        fs::canonicalize(&self.app_bundle).unwrap()
    }

    fn canonical_seed(&self) -> PathBuf {
        fs::canonicalize(&self.seed_dir).unwrap()
    }
}

fn create_interpreter(tool_dir: &Path) -> PathBuf {
    let path = tool_dir.join("mobe/bin/python");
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
            "wheel_asset_name": format!("mobe-{version}-cp312-abi3-macosx_13_0_arm64.whl"),
            "wheel_sha256": "a".repeat(64),
            "tool_dir": tool_dir,
        }
    });
    fs::write(receipt, serde_json::to_vec(&record).unwrap()).unwrap();
}

struct RecordingRunner {
    calls: Mutex<Vec<ProcessRequest>>,
    handler: Box<dyn Fn(&ProcessRequest) -> Result<ProcessOutput, ProcessError> + Send + Sync>,
}

impl RecordingRunner {
    fn new(
        handler: impl Fn(&ProcessRequest) -> Result<ProcessOutput, ProcessError> + Send + Sync + 'static,
    ) -> Self {
        Self {
            calls: Mutex::new(Vec::new()),
            handler: Box::new(handler),
        }
    }

    fn calls(&self) -> Vec<ProcessRequest> {
        lock(&self.calls).clone()
    }
}

impl ProcessRunner for RecordingRunner {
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

fn full_args(request: &ProcessRequest) -> Vec<String> {
    request
        .command
        .prefix()
        .iter()
        .chain(request.args.iter())
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect()
}

#[test]
fn only_an_explicit_autostart_failure_allows_retry_without_registration() {
    let fixture = SeedFixture::new();
    write_receipt(&fixture.receipt, &fixture.tool_dir, "0.5.6.1");
    let mut config = fixture.config();
    let record = r#"{"ok":true,"service":{"ok":false,"reason":"service-install-failed"}}"#;
    let failed = RecordingRunner::new(move |request| {
        assert_eq!(request.args, ["init", "--service", "--json"]);
        Ok(output(0, record))
    });
    assert!(matches!(
        prepare_gui(&config, &failed),
        Err(BootstrapError::ServiceInstallFailed)
    ));
    assert_eq!(failed.calls().len(), 1);
    for failure in [
        output(1, record),
        output(
            0,
            r#"{"ok":false,"service":{"ok":false,"reason":"service-install-failed"}}"#,
        ),
        output(
            0,
            r#"{"ok":true,"service":{"ok":false,"reason":"unknown"}}"#,
        ),
    ] {
        let rejected = RecordingRunner::new(move |_| Ok(failure.clone()));
        assert!(matches!(
            prepare_gui(&config, &rejected),
            Err(BootstrapError::RetryInit)
        ));
    }
    config.install_service = false;
    let once = RecordingRunner::new(|request| {
        assert_eq!(request.args, ["init", "--no-service", "--json"]);
        Ok(output(0, r#"{"ok":true}"#))
    });
    prepare_gui(&config, &once).unwrap();
    assert_eq!(once.calls().len(), 1);
}

#[test]
fn isolated_bootstrap_initializes_the_home_without_registering_a_service() {
    let fixture = SeedFixture::new();
    write_receipt(&fixture.receipt, &fixture.tool_dir, "0.5.6");
    let mut config = fixture.config();
    config.install_service = false;
    let runner = RecordingRunner::new(|request| {
        assert_eq!(
            full_args(request),
            ["-I", "-m", "mobe.cli", "init", "--no-service", "--json"],
        );
        Ok(output(0, r#"{"ok":true}"#))
    });
    assert!(prepare_gui(&config, &runner).is_ok());
    assert_eq!(runner.calls().len(), 1);
}

#[test]
fn missing_receipt_verifies_outer_app_signature_then_invokes_local_seed_installer_with_sanitized_env(
) {
    let fixture = SeedFixture::new();
    let receipt = fixture.receipt.clone();
    let tool_dir = fixture.tool_dir.clone();
    let runner = RecordingRunner::new(move |request| {
        if is_codesign(request) {
            Ok(output(0, ""))
        } else if is_installer(request) {
            write_receipt(&receipt, &tool_dir, "0.5.6");
            Ok(output(0, ""))
        } else {
            Ok(output(0, r#"{"service":{"ok":true}}"#))
        }
    });

    let command = prepare_gui(&fixture.config(), &runner).unwrap();
    let calls = runner.calls();
    assert_eq!(calls.len(), 3);

    let codesign = &calls[0];
    assert!(is_codesign(codesign));
    assert_eq!(
        full_args(codesign),
        vec![
            String::from("--verify"),
            String::from("--deep"),
            String::from("--strict"),
            fixture.canonical_app().to_string_lossy().into_owned(),
        ]
    );
    assert!(codesign.stdin.is_empty());
    assert_eq!(codesign.stop_budget, StopBudget::BOOTSTRAP);

    let install = &calls[1];
    assert!(is_installer(install));
    assert_eq!(
        full_args(install),
        vec![
            String::from("-s"),
            String::from("--"),
            String::from("--local-seed"),
            fixture.canonical_seed().to_string_lossy().into_owned(),
        ]
    );
    assert_eq!(install.stdin, EMBEDDED_INSTALL_SCRIPT);
    assert_eq!(install.timeout, Duration::from_secs(17));
    assert_eq!(install.stop_budget, StopBudget::BOOTSTRAP);

    let polluted_base = vec![
        (
            OsString::from("MOBE_DL_BASE"),
            OsString::from("https://downloads.example.invalid"),
        ),
        (OsString::from("MOBE_TRACK"), OsString::from("nightly")),
        (OsString::from("PATH"), OsString::from("/opt/ambient/bin")),
        (
            OsString::from("UV_INDEX_URL"),
            OsString::from("https://index.example.invalid"),
        ),
        (OsString::from("PYTHONPATH"), OsString::from("/tmp/poison")),
        (
            OsString::from("DYLD_INSERT_LIBRARIES"),
            OsString::from("/tmp/poison.dylib"),
        ),
        (
            OsString::from("HTTPS_PROXY"),
            OsString::from("http://127.0.0.1:8888"),
        ),
    ];
    let applied = apply_environment(polluted_base, install.command.environment());
    assert!(applied.contains(&(OsString::from("MOBE_TRACK"), OsString::from("stable"))));
    assert!(applied.contains(&(OsString::from("PATH"), OsString::from("/usr/bin:/bin"))));
    for removed in [
        "MOBE_DL_BASE",
        "UV_INDEX_URL",
        "PYTHONPATH",
        "DYLD_INSERT_LIBRARIES",
        "HTTPS_PROXY",
    ] {
        assert!(
            !applied.iter().any(|(key, _)| key == removed),
            "{removed} leaked into installer env"
        );
    }

    assert_eq!(command.program(), fixture.tool_dir.join("mobe/bin/python"));
}

#[test]
fn failed_codesign_prevents_installer_execution_without_online_fallback() {
    let fixture = SeedFixture::new();
    let runner = RecordingRunner::new(|request| {
        assert!(is_codesign(request));
        Ok(output(1, ""))
    });
    let error = prepare_gui(&fixture.config(), &runner).unwrap_err();
    assert!(matches!(error, BootstrapError::RetryInstall));
    assert_eq!(runner.calls().len(), 1);
    assert!(is_codesign(&runner.calls()[0]));
    assert!(!fixture.receipt.exists());
    let log = fs::read_to_string(fixture.log_dir.join("bootstrap.log")).unwrap();
    assert!(log.contains("SIGNATURE_INVALID"));
}

#[test]
fn missing_or_escaping_seed_fails_closed_without_codesign_or_online_fallback() {
    let fixture = SeedFixture::new();
    let mut missing_res = fixture.config();
    missing_res.resource_dir = None;
    let runner = RecordingRunner::new(|_| panic!("missing resource_dir must not spawn"));
    assert!(matches!(
        prepare_gui(&missing_res, &runner),
        Err(BootstrapError::RetryInstall)
    ));

    let outside_dir = tempdir().unwrap();
    let outside_res = outside_dir.path().join("plain/Contents/Resources");
    populate_seed_markers(&outside_res.join("offline-seed"));
    let mut non_app = fixture.config();
    non_app.resource_dir = Some(outside_res);
    assert!(matches!(
        prepare_gui(&non_app, &runner),
        Err(BootstrapError::RetryInstall)
    ));

    let linked_fixture = SeedFixture::new();
    fs::remove_dir_all(&linked_fixture.seed_dir).unwrap();
    let elsewhere = linked_fixture._dir.path().join("elsewhere");
    populate_seed_markers(&elsewhere);
    symlink(&elsewhere, &linked_fixture.seed_dir).unwrap();
    assert!(matches!(
        prepare_gui(&linked_fixture.config(), &runner),
        Err(BootstrapError::RetryInstall)
    ));

    let incomplete = SeedFixture::new();
    fs::remove_file(incomplete.seed_dir.join("SHA256SUMS")).unwrap();
    assert!(matches!(
        prepare_gui(&incomplete.config(), &runner),
        Err(BootstrapError::RetryInstall)
    ));
}

#[test]
fn valid_receipt_and_repair_states_never_touch_seed_or_codesign() {
    let fixture = SeedFixture::new();
    write_receipt(&fixture.receipt, &fixture.tool_dir, "0.5.6");
    let mut config = fixture.config();
    config.resource_dir = None;
    let runner = RecordingRunner::new(|request| {
        assert!(!is_codesign(request) && !is_installer(request));
        Ok(output(0, r#"{"service":{"ok":true}}"#))
    });
    let command = prepare_gui(&config, &runner).unwrap();
    assert_eq!(command.program(), fixture.tool_dir.join("mobe/bin/python"));
    assert_eq!(runner.calls().len(), 1);

    fs::write(&fixture.receipt, "corrupt").unwrap();
    let repair_runner = RecordingRunner::new(|_| panic!("repair must not spawn"));
    assert!(matches!(
        prepare_gui(&config, &repair_runner),
        Err(BootstrapError::Repair(BootstrapRepair::InvalidInstall))
    ));
}

#[test]
fn real_codesign_accepts_signed_app_and_rejects_unsigned_or_tampered_app() {
    let fixture = SeedFixture::new();
    let macos_dir = fixture.app_bundle.join("Contents/MacOS");
    fs::create_dir_all(&macos_dir).unwrap();
    fs::copy("/bin/echo", macos_dir.join("mobe")).unwrap();
    fs::set_permissions(macos_dir.join("mobe"), fs::Permissions::from_mode(0o755)).unwrap();
    fs::write(
        fixture.app_bundle.join("Contents/Info.plist"),
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>org.example.mobe.test</string>
<key>CFBundleName</key><string>mobe</string>
<key>CFBundleExecutable</key><string>mobe</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>0.5.6</string>
</dict></plist>
"#,
    )
    .unwrap();

    let unsigned_error = prepare_gui(&fixture.config(), &ChildProcessRunner).unwrap_err();
    assert!(matches!(unsigned_error, BootstrapError::RetryInstall));
    let log = fs::read_to_string(fixture.log_dir.join("bootstrap.log")).unwrap();
    assert!(log.contains("SIGNATURE_INVALID"));

    let sign_status = std::process::Command::new("/usr/bin/codesign")
        .args(["--force", "--deep", "--sign", "-"])
        .arg(&fixture.app_bundle)
        .status()
        .unwrap();
    assert!(sign_status.success());

    let signed_error = prepare_gui(&fixture.config(), &ChildProcessRunner).unwrap_err();
    assert!(matches!(signed_error, BootstrapError::RetryInstall));
    let after_signed_log = fs::read_to_string(fixture.log_dir.join("bootstrap.log")).unwrap();
    let last_line = after_signed_log.lines().last().unwrap();
    assert!(
        last_line.contains("error=NONZERO"),
        "signed app must pass codesign and reach install.sh; got {last_line}"
    );

    let env_probe_runner = RecordingRunner::new(|request| {
        if is_codesign(request) {
            return Ok(output(0, ""));
        }
        let child = ChildProcessRunner.run(&ProcessRequest {
            command: LaunchCommand::new("/bin/sh")
                .with_prefix(["-c", "printf '%s' \"${MOBE_DL_BASE-UNSET}\""])
                .with_environment(request.command.environment().to_vec()),
            args: Vec::new(),
            stdin: Vec::new(),
            timeout: Duration::from_secs(5),
            stop_budget: StopBudget::BOOTSTRAP,
            output_limit: 1024,
        })?;
        assert_eq!(String::from_utf8_lossy(&child.stdout), "UNSET");
        Ok(output(1, ""))
    });
    std::env::set_var("MOBE_DL_BASE", "https://downloads.example.invalid");
    let _ = prepare_gui(&fixture.config(), &env_probe_runner);
    std::env::remove_var("MOBE_DL_BASE");
    assert_eq!(env_probe_runner.calls().len(), 2);

    fs::write(fixture.seed_dir.join("inputs.json"), "tampered").unwrap();
    let tampered_error = prepare_gui(&fixture.config(), &ChildProcessRunner).unwrap_err();
    assert!(matches!(tampered_error, BootstrapError::RetryInstall));
    let after_tamper_log = fs::read_to_string(fixture.log_dir.join("bootstrap.log")).unwrap();
    let tamper_line = after_tamper_log.lines().last().unwrap();
    assert!(
        tamper_line.contains("SIGNATURE_INVALID"),
        "tampered app must fail codesign before install.sh; got {tamper_line}"
    );
}
