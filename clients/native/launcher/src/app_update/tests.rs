use super::*;
use std::cell::{Cell, RefCell};
use tempfile::TempDir;

const OLD_COMMIT: &str = "1111111111111111111111111111111111111111";
const NEW_COMMIT: &str = "2222222222222222222222222222222222222222";

struct Fixture {
    root: TempDir,
    paths: Paths,
    fake: Fake,
}

impl Fixture {
    fn new() -> Self {
        let root = tempfile::tempdir().unwrap();
        let root_path = root.path().canonicalize().unwrap();
        let applications = root_path.join("Applications");
        let target = applications.join("mobe.app");
        let paths = Paths {
            staging: root_path.join("app-update"),
            target,
            receipt: root_path.join("install.json"),
            log: root_path.join("launcher.log"),
        };
        fs::create_dir_all(&paths.target).unwrap();
        fs::write(paths.target.join("bytes"), b"original app").unwrap();
        Self {
            root,
            paths,
            fake: Fake::default(),
        }
    }

    fn stage(&self) {
        let staged = self.paths.staging.join("mobe.app");
        use std::os::unix::fs::PermissionsExt;
        fs::create_dir_all(&staged).unwrap();
        fs::set_permissions(&self.paths.staging, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(staged.join("bytes"), b"replacement app").unwrap();
        fs::write(self.paths.staging.join("pending.json"), pending_json()).unwrap();
        fs::write(
            &self.paths.receipt,
            br#"{"schema":1,"install":{"installed_version":"2.0","track":"stable"}}"#,
        )
        .unwrap();
    }

    fn run(&self) -> Outcome {
        apply(&self.paths, &self.fake)
    }

    fn assert_original(&self) {
        assert_eq!(
            fs::read(self.paths.target.join("bytes")).unwrap(),
            b"original app"
        );
    }
}

fn pending_json() -> Vec<u8> {
    serde_json::to_vec(&serde_json::json!({
        "schema": 1, "version": "2.0", "sourceCommit": NEW_COMMIT,
        "track": "stable", "dmgSha256": "a".repeat(64),
    }))
    .unwrap()
}

#[derive(Default)]
struct Fake {
    calls: RefCell<Vec<&'static str>>,
    fault: Cell<Option<Reason>>,
    running: Cell<usize>,
    check_count: Cell<usize>,
    current: Cell<bool>,
    no_metadata: Cell<bool>,
    no_swap: Cell<bool>,
    bad_second_rename: Cell<bool>,
    open_timeout: Cell<bool>,
    rollback_failure: Cell<bool>,
    remaining_before_swap: Cell<Option<Duration>>,
    clock: Cell<Option<Instant>>,
}

impl Fake {
    fn step(&self, call: &'static str, reason: Reason) -> Result<(), Reason> {
        self.calls.borrow_mut().push(call);
        if self.fault.get() == Some(Reason::Timeout) && call == "copy" {
            return Err(Reason::Timeout);
        }
        if self.fault.get() == Some(reason) {
            return Err(reason);
        }
        Ok(())
    }
}

impl Operations for Fake {
    fn now(&self) -> Instant {
        self.clock.get().unwrap_or_else(Instant::now)
    }

    fn metadata(&self, _: &Path, _: Instant) -> Result<Build, Reason> {
        self.calls.borrow_mut().push("running-metadata");
        if self.no_metadata.get() {
            return Err(Reason::Plist);
        }
        Ok(if self.current.get() {
            build("2.0", NEW_COMMIT)
        } else {
            build("1.0", OLD_COMMIT)
        })
    }

    fn other_running(&self, _: &Path, _: Instant) -> Result<bool, Reason> {
        self.step("processes", Reason::Processes)?;
        let now = self.check_count.get() + 1;
        self.check_count.set(now);
        Ok(self.running.get() == now)
    }

    fn copy(&self, source: &Path, dest: &Path, _: Instant) -> Result<(), Reason> {
        fs::copy(source.join("bytes"), dest.join("bytes")).unwrap();
        self.step("copy", Reason::Copy)
    }

    fn verified_build(&self, copy: &Path, deadline: Instant) -> Result<Build, Reason> {
        if let Some(remaining) = self.remaining_before_swap.get() {
            self.clock.set(Some(deadline - remaining));
        }
        assert!(copy
            .file_name()
            .unwrap()
            .to_str()
            .unwrap()
            .starts_with(".mobe.app.new."));
        self.step("signature", Reason::Signature)?;
        self.step("team", Reason::Team)?;
        self.step("gatekeeper", Reason::Gatekeeper)?;
        self.step("copy-metadata", Reason::Plist)?;
        Ok(build(
            "2.0",
            if self.fault.get() == Some(Reason::Mismatch) {
                OLD_COMMIT
            } else {
                NEW_COMMIT
            },
        ))
    }

    fn exchange(&self, a: &Path, b: &Path) -> io::Result<bool> {
        if self.rollback_failure.get()
            && a.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with(".mobe.app.old.")
        {
            return Err(io::Error::other("injected failed rollback"));
        }
        if self.no_swap.get() {
            Ok(false)
        } else {
            System.exchange(a, b)
        }
    }

    fn move_to(&self, from: &Path, to: &Path) -> io::Result<()> {
        if self.bad_second_rename.get()
            && from
                .file_name()
                .unwrap()
                .to_str()
                .unwrap()
                .starts_with(".mobe.app.new.")
        {
            return Err(io::Error::other("injected failed move"));
        }
        System.move_to(from, to)
    }

    fn open(&self, _: &Path, _: Instant) -> Result<(), Reason> {
        self.step("open", Reason::Open)?;
        if self.open_timeout.get() {
            return Err(Reason::Timeout);
        }
        Ok(())
    }
}

#[test]
fn absent_pending_has_no_side_effects_even_with_an_unreadable_receipt() {
    let fixture = Fixture::new();
    fs::create_dir(&fixture.paths.receipt).unwrap();
    assert!(matches!(fixture.run(), Outcome::Continue(None)));
    assert!(fixture.fake.calls.borrow().is_empty());
    assert!(!fixture.paths.staging.exists());
    assert!(!fixture.paths.log.exists());
    assert_eq!(
        fs::read_dir(fixture.paths.target.parent().unwrap())
            .unwrap()
            .count(),
        1
    );
    assert_original_and_temp_kept(&fixture);
}

fn assert_original_and_temp_kept(fixture: &Fixture) {
    fixture.assert_original();
    assert!(fixture.root.path().exists());
}

fn build(version: &str, commit: &str) -> Build {
    Build {
        version: version.into(),
        source_commit: commit.into(),
        track: "stable".into(),
    }
}

fn assert_failure(fixture: &Fixture, reason: Reason) {
    assert!(matches!(fixture.run(), Outcome::Continue(None)));
    assert_original_and_temp_kept(fixture);
    let parent = fixture.paths.target.parent().unwrap();
    assert_eq!(fs::read_dir(parent).unwrap().count(), 1);
    let last = fs::read_to_string(fixture.paths.staging.join("last-result.json")).unwrap();
    assert!(last.contains(reason.code()), "{last}");
    assert!(fs::read_to_string(&fixture.paths.log)
        .unwrap()
        .contains(reason.code()));
}

#[test]
fn preflight_skips_without_copy_or_lock() {
    for scenario in ["same", "metadata-missing", "stale", "running", "locked"] {
        let fixture = Fixture::new();
        fixture.stage();
        match scenario {
            "same" => fixture.fake.current.set(true),
            "metadata-missing" => fixture.fake.no_metadata.set(true),
            "stale" => fs::write(
                &fixture.paths.receipt,
                br#"{"schema":1,"install":{"installed_version":"3.0","track":"stable"}}"#,
            )
            .unwrap(),
            "running" => fixture.fake.running.set(1),
            "locked" => {
                let lock = fixture
                    .paths
                    .target
                    .with_file_name(".mobe.app.install-lock");
                fs::create_dir(&lock).unwrap();
                fs::write(lock.join("held"), b"installer lock").unwrap();
            }
            _ => unreachable!(),
        }
        assert!(
            matches!(fixture.run(), Outcome::Continue(None)),
            "{scenario}"
        );
        assert!(!fixture.fake.calls.borrow().contains(&"copy"));
        assert!(!fixture.paths.log.exists());
        assert!(fixture.paths.staging.join("pending.json").is_file());
        assert_original_and_temp_kept(&fixture);
        let lock = fixture
            .paths
            .target
            .with_file_name(".mobe.app.install-lock");
        assert_eq!(lock.exists(), scenario == "locked");
        if scenario == "locked" {
            assert_eq!(fs::read(lock.join("held")).unwrap(), b"installer lock");
        }
    }
}

#[test]
fn launch_without_pending_stops_before_executable_or_receipt_lookup() {
    let home = tempfile::tempdir().unwrap();
    let outcome = try_app_update_with_env(
        |name| match name {
            "MOBE_HOME" | "MOBE_SHELL_LAUNCHER" => None,
            "HOME" => Some(home.path().as_os_str().to_owned()),
            _ => panic!("looked up {name} with no pending update"),
        },
        || panic!("looked up the executable with no pending update"),
    );
    assert!(matches!(outcome, Outcome::Continue(None)));
    assert_eq!(fs::read_dir(home.path()).unwrap().count(), 0);
}

#[test]
fn bundle_identifier_comes_from_the_embedded_desktop_config() {
    let config: serde_json::Value = serde_json::from_str(DESKTOP_CONFIG).unwrap();
    let id = bundle_identifier().expect("desktop configuration must specify a bundle identifier");
    assert!(!id.is_empty());
    assert_eq!(Some(id), config["identifier"].as_str());
    for invalid in ["{", "{}", r#"{"identifier": 1}"#, r#"{"identifier": " "}"#] {
        assert!(parse_bundle_identifier(invalid).is_none());
    }
}

#[test]
fn development_overrides_skip_before_looking_up_home() {
    for override_name in ["MOBE_HOME", "MOBE_SHELL_LAUNCHER"] {
        let outcome = try_app_update_with_env(
            |name| match name {
                "MOBE_HOME" | "MOBE_SHELL_LAUNCHER" => {
                    (name == override_name).then(Default::default)
                }
                _ => panic!("looked up {name} with {override_name} set"),
            },
            || panic!("looked up the executable with {override_name} set"),
        );
        assert!(matches!(outcome, Outcome::Continue(None)));
    }
}

#[test]
fn only_the_two_installed_bundle_paths_are_eligible() {
    let home = Path::new("/Users/test-fixture");
    for (executable, supported) in [
        ("/Applications/mobe.app/Contents/MacOS/mobe", true),
        (
            "/Users/test-fixture/Applications/mobe.app/Contents/MacOS/mobe",
            true,
        ),
        ("/Downloads/mobe.app/Contents/MacOS/mobe", false),
        (
            "/private/var/AppTranslocation/id/d/mobe.app/Contents/MacOS/mobe",
            false,
        ),
        ("/Applications/mobe.app/Contents/Resources/mobe", false),
    ] {
        assert_eq!(
            supported_target(Path::new(executable), home).is_some(),
            supported
        );
    }
    assert!(
        !system::process_pattern(Path::new("/Applications/mobe.app"))
            .unwrap()
            .contains("mobe.app")
    );
}

#[test]
fn failed_copy_or_verification_never_changes_the_installed_bundle() {
    for reason in [
        Reason::Copy,
        Reason::Timeout,
        Reason::Signature,
        Reason::Team,
        Reason::Gatekeeper,
        Reason::Plist,
        Reason::Mismatch,
    ] {
        let fixture = Fixture::new();
        fixture.stage();
        fixture.fake.fault.set(Some(reason));
        assert_failure(&fixture, reason);
        assert_eq!(
            fixture.paths.staging.join("pending.json").exists(),
            !reason.invalid_copy()
        );
        assert_eq!(
            fixture.paths.staging.join("mobe.app").exists(),
            !reason.invalid_copy()
        );
        assert!(!fixture.fake.calls.borrow().contains(&"open"));
    }
}

#[test]
fn appearance_of_another_process_between_verification_and_swap_preserves_the_update() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.fake.running.set(2);
    assert_failure(&fixture, Reason::Busy);
    assert!(fixture.paths.staging.join("pending.json").exists());
}

#[test]
fn fallback_second_rename_failure_restores_old_app() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.fake.no_swap.set(true);
    fixture.fake.bad_second_rename.set(true);
    assert_failure(&fixture, Reason::Swap);
    assert!(fixture.paths.staging.join("pending.json").exists());
}

#[test]
fn open_failure_rolls_back_on_both_atomic_and_fallback_filesystems() {
    for (fallback, reason) in [false, true]
        .into_iter()
        .flat_map(|fallback| [Reason::Open, Reason::Timeout].map(|reason| (fallback, reason)))
    {
        let fixture = Fixture::new();
        fixture.stage();
        fixture.fake.no_swap.set(fallback);
        if reason == Reason::Open {
            fixture.fake.fault.set(Some(reason));
        } else {
            fixture.fake.open_timeout.set(true);
        }
        assert_failure(&fixture, reason);
        assert!(fixture.fake.calls.borrow().contains(&"open"));
        assert!(fixture.paths.staging.join("pending.json").exists());
        assert!(!SwapNote::path(&fixture.paths).exists());
    }
}

#[test]
fn only_a_loaded_replacement_cleans_the_recorded_backup_and_stage() {
    let fixture = Fixture::new();
    fixture.stage();
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    assert_eq!(
        fs::read(fixture.paths.target.join("bytes")).unwrap(),
        b"replacement app"
    );
    let (note, _) = SwapNote::read(&fixture.paths).unwrap();
    let backup = note.old_path(&fixture.paths);
    let unrelated = fixture
        .paths
        .target
        .with_file_name(".mobe.app.old.unrelate");
    fs::create_dir(&unrelated).unwrap();
    assert_eq!(fs::read(backup.join("bytes")).unwrap(), b"original app");
    fixture.fake.current.set(true);
    let Outcome::Continue(Some(cleanup)) = fixture.run() else {
        panic!("expected deferred cleanup");
    };
    assert!(backup.exists());
    assert!(fixture.paths.staging.exists());
    cleanup.after_gui_loaded();
    assert!(!backup.exists());
    assert!(!fixture.paths.staging.exists());
    assert!(!SwapNote::path(&fixture.paths).exists());
    assert!(unrelated.exists());
}

fn reinstall(fixture: &Fixture) -> SwapNote {
    fixture.stage();
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    let (note, _) = SwapNote::read(&fixture.paths).unwrap();
    fs::rename(
        &fixture.paths.target,
        fixture.root.path().join("replaced-by-installer"),
    )
    .unwrap();
    fs::create_dir(&fixture.paths.target).unwrap();
    fs::write(fixture.paths.target.join("bytes"), b"reinstalled app").unwrap();
    fixture.fake.calls.borrow_mut().clear();
    note
}

fn aside_path(paths: &Paths) -> PathBuf {
    SwapNote::path(paths).with_file_name(".mobe.app.swapped.previous.json")
}

#[test]
fn review_reinstall_allows_another_update_after_gui_never_loaded() {
    for backup_missing in [false, true] {
        let fixture = Fixture::new();
        let note = reinstall(&fixture);
        let old = note.old_path(&fixture.paths);
        if backup_missing {
            fs::remove_dir_all(&old).unwrap();
        }
        assert!(matches!(fixture.run(), Outcome::Relaunched));
        assert!(!old.exists());
        assert!(!aside_path(&fixture.paths).exists());
        let (new_note, _) = SwapNote::read(&fixture.paths).unwrap();
        assert_eq!(
            fs::read(new_note.old_path(&fixture.paths).join("bytes")).unwrap(),
            b"reinstalled app"
        );
        assert_eq!(
            fs::read_dir(fixture.paths.target.parent().unwrap())
                .unwrap()
                .count(),
            3
        );
    }
}

#[test]
fn review_ambiguous_backup_is_preserved_and_its_record_is_moved_aside() {
    let fixture = Fixture::new();
    let note = reinstall(&fixture);
    let old = note.old_path(&fixture.paths);
    fs::rename(&old, fixture.root.path().join("original-backup")).unwrap();
    fs::create_dir(&old).unwrap();
    fs::write(old.join("bytes"), b"unrelated bundle").unwrap();
    let record = fs::read(SwapNote::path(&fixture.paths)).unwrap();
    let aside = aside_path(&fixture.paths);
    fs::copy(SwapNote::path(&fixture.paths), &aside).unwrap();
    fs::write(&aside, b"previous record").unwrap();
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    assert_eq!(fs::read(old.join("bytes")).unwrap(), b"unrelated bundle");
    assert_eq!(fs::read(&aside).unwrap(), record);
}

#[test]
fn review_unreadable_and_nonprivate_records_are_moved_without_following_them() {
    use std::os::unix::fs::{symlink, PermissionsExt};

    for kind in ["malformed", "nonprivate", "symlink", "directory"] {
        let fixture = Fixture::new();
        fixture.stage();
        let path = SwapNote::path(&fixture.paths);
        let aside = aside_path(&fixture.paths);
        let outside = fixture.root.path().join("untouched");
        fs::write(&outside, b"untouched").unwrap();
        match kind {
            "symlink" => symlink(&outside, &path).unwrap(),
            "directory" => {
                fs::create_dir(&path).unwrap();
                fs::write(path.join("bytes"), b"keep folder").unwrap();
            }
            _ => {
                fs::write(&path, b"broken record").unwrap();
                fs::set_permissions(
                    &path,
                    fs::Permissions::from_mode(if kind == "nonprivate" { 0o644 } else { 0o600 }),
                )
                .unwrap();
            }
        }
        assert!(matches!(fixture.run(), Outcome::Relaunched), "{kind}");
        assert!(SwapNote::read(&fixture.paths).is_some());
        assert_eq!(fs::read(&outside).unwrap(), b"untouched");
        match kind {
            "symlink" => assert_eq!(fs::read_link(&aside).unwrap(), outside),
            "directory" => assert_eq!(fs::read(aside.join("bytes")).unwrap(), b"keep folder"),
            _ => assert_eq!(fs::read(&aside).unwrap(), b"broken record"),
        }
    }
}

#[test]
fn review_unowned_aside_blocks_recovery_and_both_entries_are_preserved() {
    use std::os::unix::fs::symlink;

    let fixture = Fixture::new();
    fixture.stage();
    let path = SwapNote::path(&fixture.paths);
    let aside = aside_path(&fixture.paths);
    let outside = fixture.root.path().join("untouched");
    fs::write(&path, b"broken record").unwrap();
    fs::write(&outside, b"untouched").unwrap();
    symlink(&outside, &aside).unwrap();
    assert!(matches!(fixture.run(), Outcome::Continue(None)));
    fixture.assert_original();
    assert!(!fixture.fake.calls.borrow().contains(&"open"));
    assert_eq!(fs::read(path).unwrap(), b"broken record");
    assert_eq!(fs::read_link(&aside).unwrap(), outside);
    assert_eq!(fs::read(&outside).unwrap(), b"untouched");
}

#[test]
fn review_failed_rollback_retains_the_record_for_the_exact_old_bundle() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.fake.fault.set(Some(Reason::Open));
    fixture.fake.rollback_failure.set(true);
    assert!(matches!(fixture.run(), Outcome::Continue(None)));
    let (note, _) = SwapNote::read(&fixture.paths).expect("rollback discarded the cleanup record");
    let old = note.old_path(&fixture.paths);
    assert_eq!(FileId::dir(&old), Some(note.previous));
    assert_eq!(fs::read(old.join("bytes")).unwrap(), b"original app");
    assert!(fs::read_to_string(&fixture.paths.log)
        .unwrap()
        .contains(Reason::Rollback.code()));
}

#[test]
fn review_launch_requires_fifteen_seconds_before_the_exchange() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture
        .fake
        .remaining_before_swap
        .set(Some(Duration::from_secs(14)));
    assert_failure(&fixture, Reason::Timeout);
    assert!(!fixture.fake.calls.borrow().contains(&"open"));
    assert!(!SwapNote::path(&fixture.paths).exists());

    fixture
        .fake
        .remaining_before_swap
        .set(Some(Duration::from_secs(16)));
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    assert!(fixture.fake.calls.borrow().contains(&"open"));
}

#[test]
fn staging_cannot_supply_a_cleanup_record() {
    let fixture = Fixture::new();
    fixture.stage();
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    let (note, _) = SwapNote::read(&fixture.paths).unwrap();
    let backup = note.old_path(&fixture.paths);
    fs::rename(
        SwapNote::path(&fixture.paths),
        fixture.paths.staging.join("swapped.json"),
    )
    .unwrap();
    fixture.fake.current.set(true);
    assert!(matches!(fixture.run(), Outcome::Continue(None)));
    assert_eq!(fs::read(backup.join("bytes")).unwrap(), b"original app");
}

#[test]
fn changed_backup_is_not_deleted_even_after_gui_loaded() {
    let fixture = Fixture::new();
    fixture.stage();
    assert!(matches!(fixture.run(), Outcome::Relaunched));
    fixture.fake.current.set(true);
    let Outcome::Continue(Some(cleanup)) = fixture.run() else {
        panic!("expected deferred cleanup");
    };
    let (note, _) = SwapNote::read(&fixture.paths).unwrap();
    let backup = note.old_path(&fixture.paths);
    let original_backup = backup.with_file_name("keep-this-backup");
    fs::rename(&backup, &original_backup).unwrap();
    fs::create_dir(&backup).unwrap();
    cleanup.after_gui_loaded();
    assert!(backup.exists());
    assert!(original_backup.exists());
    assert!(fixture.paths.staging.exists());
}

#[test]
fn bounded_and_strict_pending_refuses_long_unknown_or_bad_json_and_symlinks() {
    use std::os::unix::fs::symlink;
    for data in [vec![b'x'; 4097], b"not a json".to_vec(), {
        let mut extra: serde_json::Value = serde_json::from_slice(&pending_json()).unwrap();
        extra["extra"] = true.into();
        serde_json::to_vec(&extra).unwrap()
    }] {
        let fixture = Fixture::new();
        fixture.stage();
        fs::write(fixture.paths.staging.join("pending.json"), data).unwrap();
        assert_failure(&fixture, Reason::Pending);
    }
    let fixture = Fixture::new();
    fixture.stage();
    let pending = fixture.paths.staging.join("pending.json");
    let outside = fixture.paths.staging.with_file_name("other.json");
    fs::rename(&pending, &outside).unwrap();
    symlink(&outside, &pending).unwrap();
    assert_failure(&fixture, Reason::Pending);
    assert!(outside.is_file());
    fs::remove_file(&pending).unwrap();
    fs::write(&pending, pending_json()).unwrap();
    symlink(&outside, fixture.paths.staging.join("mobe.app/link")).unwrap();
    assert_failure(&fixture, Reason::Staging);
    assert!(outside.is_file());
}

#[test]
fn expected_signing_identity_matches_the_desktop_release_policy() {
    let release = include_str!("../../../../../scripts/ci/desktop_release.py");
    let expected = release
        .lines()
        .find_map(|line| line.strip_prefix("EXPECTED_TEAM_ID = "))
        .unwrap();
    assert_eq!(expected.trim_matches('"'), system::TEAM_ID);
    let bundle_id = bundle_identifier().unwrap();
    let display = format!(
        "Identifier={bundle_id}\nTeamIdentifier={}\n",
        system::TEAM_ID
    );
    assert!(system::signed_identity(&display));
    assert!(!system::signed_identity(
        &display.replace("TeamIdentifier=", "Other=")
    ));
    assert!(!system::signed_identity(
        &display.replace(bundle_id, "com.example.other")
    ));
    assert!(!system::signed_identity(
        &(display + "TeamIdentifier=other\n")
    ));
}
