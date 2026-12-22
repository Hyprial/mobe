//! Tests of the install lock. A holder that is still alive keeps the lock, a
//! holder that died loses it, and an update that takes the lock removes what
//! a killed update left beside the application. The clock and the process
//! table are passed in through `Operations`, so no test sleeps to make a lock
//! old. `killed_holder_releases_the_lock_for_the_next_update` uses a real
//! child process (a second run of this test binary), the real process table
//! and a real SIGKILL.

use super::lock::{self, Lock};
use super::{apply, Build, Operations, Outcome, Paths, Reason, SwapNote};
use crate::child::{spawn_captured, CaptureEvent};
use crate::home::EnvChange;
use crate::{ChildProcess, LaunchCommand};
use std::cell::{Cell, OnceCell};
use std::fs::{self, File};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::{Duration, Instant, SystemTime};

const LOCK: &str = ".mobe.app.install-lock";
const CHILD_ENV: &str = "MOBE_SHELL_LOCK_TEST_TARGET";
const CHILD: &str = "app_update::lock_tests::lock_child_holds_the_lock";
const HOUR: Duration = Duration::from_secs(3600);
const START: &str = "Tue Dec 22 10:09:17 2026";
const OTHER_START: &str = "Tue Dec 22 10:09:18 2026";
const OLD_COMMIT: &str = "1111111111111111111111111111111111111111";
const NEW_COMMIT: &str = "2222222222222222222222222222222222222222";

fn build(version: &str, commit: &str) -> Build {
    Build {
        version: version.into(),
        source_commit: commit.into(),
        track: "stable".into(),
    }
}

struct Table {
    now: Cell<SystemTime>,
    alive: Cell<(u32, Option<&'static str>)>,
    unreadable: Cell<bool>,
    real_process_table: bool,
    asked: Cell<Vec<(u32, String)>>,
    during_check: Cell<Option<Box<dyn Fn()>>>,
}

impl Table {
    fn new() -> Self {
        Self {
            now: Cell::new(SystemTime::UNIX_EPOCH + 100 * 24 * HOUR),
            alive: Cell::new((0, None)),
            unreadable: Cell::new(false),
            real_process_table: false,
            asked: Cell::new(Vec::new()),
            during_check: Cell::new(None),
        }
    }

    fn holds(&self, pid: u32, start: &'static str) {
        self.alive.set((pid, Some(start)));
    }

    fn between_check_and_rename(&self, action: impl Fn() + 'static) {
        self.during_check.set(Some(Box::new(action)));
    }
}

impl Operations for Table {
    fn now(&self) -> Instant {
        Instant::now()
    }

    fn wall_clock(&self) -> SystemTime {
        self.now.get()
    }

    fn process_holds(&self, pid: u32, start: &str) -> Option<bool> {
        let mut asked = self.asked.take();
        asked.push((pid, start.to_owned()));
        self.asked.set(asked);
        let held = self.alive.get() == (pid, Some(start));
        if let Some(action) = self.during_check.take() {
            action();
        }
        if self.unreadable.get() {
            return None;
        }
        if self.real_process_table {
            return lock::process_holds(pid, start);
        }
        Some(held)
    }

    fn metadata(&self, _: &Path, _: Instant) -> Result<Build, Reason> {
        Ok(build("1.0", OLD_COMMIT))
    }

    fn other_running(&self, _: &Path, _: Instant) -> Result<bool, Reason> {
        Ok(false)
    }

    fn copy(&self, source: &Path, dest: &Path, _: Instant) -> Result<(), Reason> {
        fs::copy(source.join("bytes"), dest.join("bytes")).unwrap();
        Ok(())
    }

    fn verified_build(&self, _: &Path, _: Instant) -> Result<Build, Reason> {
        Ok(build("2.0", NEW_COMMIT))
    }

    fn exchange(&self, _: &Path, _: &Path) -> std::io::Result<bool> {
        Ok(false)
    }

    fn move_to(&self, from: &Path, to: &Path) -> std::io::Result<()> {
        fs::rename(from, to)
    }

    fn open(&self, _: &Path, _: Instant) -> Result<(), Reason> {
        Ok(())
    }
}

fn pending_json() -> Vec<u8> {
    serde_json::to_vec(&serde_json::json!({
        "schema": 1, "version": "2.0", "sourceCommit": NEW_COMMIT,
        "track": "stable", "dmgSha256": "a".repeat(64),
    }))
    .unwrap()
}

struct Fixture {
    root: tempfile::TempDir,
    paths: Paths,
    table: Table,
}

impl Fixture {
    fn new() -> Self {
        let root = tempfile::tempdir().unwrap();
        let home = root.path().canonicalize().unwrap();
        let paths = Paths {
            staging: home.join("app-update"),
            target: home.join("Applications/mobe.app"),
            receipt: home.join("install.json"),
            log: home.join("launcher.log"),
        };
        fs::create_dir_all(&paths.target).unwrap();
        fs::write(paths.target.join("bytes"), b"original app").unwrap();
        Self {
            root,
            paths,
            table: Table::new(),
        }
    }

    fn lock(&self) -> PathBuf {
        self.paths.target.with_file_name(LOCK)
    }

    fn parent(&self) -> &Path {
        self.paths.target.parent().unwrap()
    }

    fn stage(&self) {
        use std::os::unix::fs::PermissionsExt;
        let staged = self.paths.staging.join("mobe.app");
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
        apply(&self.paths, &self.table)
    }

    fn assert_relaunched(&self) {
        let Outcome::Relaunched = self.run() else {
            panic!("the update must run and replace the application");
        };
        assert_eq!(
            fs::read(self.paths.target.join("bytes")).unwrap(),
            b"replacement app"
        );
        let (note, _) = SwapNote::read(&self.paths).expect("the update left its record");
        let backup = note.old_path(&self.paths);
        assert_eq!(
            fs::read(backup.join("bytes")).unwrap(),
            b"original app",
            "the replaced bundle is kept under its recorded name"
        );
        assert!(!self.lock().exists(), "our own lock is released at the end");
    }

    fn held(&self, pid: u32, start: &'static str) {
        fs::create_dir(self.lock()).unwrap();
        fs::write(self.lock().join("owner"), format!("{pid} {start}\n")).unwrap();
        self.table.holds(pid, start);
    }

    fn owner(&self) -> Option<String> {
        fs::read_to_string(self.lock().join("owner")).ok()
    }

    fn entries(&self) -> Vec<String> {
        let mut names: Vec<String> = fs::read_dir(self.parent())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    fn stamp(&self, path: &Path, age: Duration, future: bool) {
        let stamp = if future {
            self.table.now.get() + age
        } else {
            self.table.now.get() - age
        };
        let seconds = stamp
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_secs() as libc::time_t;
        let time = libc::timespec {
            tv_sec: seconds,
            tv_nsec: 0,
        };
        let times = [time; 2];
        let name = std::ffi::CString::new(path.as_os_str().as_bytes()).unwrap();
        assert_eq!(
            unsafe {
                libc::utimensat(
                    libc::AT_FDCWD,
                    name.as_ptr(),
                    times.as_ptr(),
                    libc::AT_SYMLINK_NOFOLLOW,
                )
            },
            0,
            "could not set the modification time"
        );
        assert_eq!(
            fs::symlink_metadata(path)
                .unwrap()
                .modified()
                .unwrap()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_secs(),
            seconds as u64,
            "the modification time was not written"
        );
    }

    fn snapshot(&self) -> Vec<String> {
        fn walk(path: &Path, prefix: &str, out: &mut Vec<String>) {
            let metadata = fs::symlink_metadata(path).unwrap();
            let kind = if metadata.file_type().is_symlink() {
                let link = fs::read_link(path).unwrap();
                out.push(format!("{prefix} -> {link:?}"));
                return;
            } else if metadata.is_dir() {
                "dir"
            } else {
                "file"
            };
            out.push(format!("{prefix} {kind} {}", metadata.len()));
            if metadata.is_dir() {
                let mut children: Vec<PathBuf> = fs::read_dir(path)
                    .unwrap()
                    .map(|entry| entry.unwrap().path())
                    .collect();
                children.sort();
                for child in children {
                    walk(
                        &child,
                        &format!("{prefix}/{}", child.file_name().unwrap().to_string_lossy()),
                        out,
                    );
                }
            }
        }
        let mut out = Vec::new();
        walk(self.parent(), "Applications", &mut out);
        if fs::symlink_metadata(&self.paths.staging).is_ok() {
            walk(&self.paths.staging, "app-update", &mut out);
        }
        for (name, path) in [
            ("install.json", &self.paths.receipt),
            ("launcher.log", &self.paths.log),
        ] {
            match fs::symlink_metadata(path) {
                Ok(_) => walk(path, name, &mut out),
                Err(error) => assert_eq!(error.kind(), std::io::ErrorKind::NotFound, "{name}"),
            }
        }
        out
    }
}

#[test]
fn lock_child_holds_the_lock() {
    let Ok(target) = std::env::var(CHILD_ENV) else {
        return;
    };
    let holder = Lock::take(Path::new(&target), &super::system::System).unwrap();
    assert!(holder.is_some(), "the child could not take the lock");
    println!("lock held");
    loop {
        std::thread::sleep(Duration::from_secs(3600));
    }
}

struct KillOnDrop(Option<ChildProcess>);

impl Drop for KillOnDrop {
    fn drop(&mut self) {
        if let Some(child) = &self.0 {
            let _ = child.kill_and_reap();
        }
    }
}

fn start_holder(target: &Path) -> (KillOnDrop, u32) {
    let command = LaunchCommand::new(std::env::current_exe().unwrap())
        .with_prefix(["--exact", CHILD, "--nocapture", "--test-threads=1"])
        .with_environment(vec![EnvChange::Set(CHILD_ENV.into(), target.into())]);
    let (child, events) = spawn_captured(&command, &[]).unwrap();
    let pid = child.pid();
    let guard = KillOnDrop(Some(child));
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut stdout = Vec::new();
    loop {
        match events
            .receiver()
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
        {
            Ok(CaptureEvent::Stdout(bytes)) => {
                stdout.extend(bytes);
                if stdout.ends_with(b"lock held\n") {
                    return (guard, pid);
                }
            }
            Ok(CaptureEvent::Stderr(_) | CaptureEvent::StderrClosed) => {}
            _ => panic!("the child did not announce that it held the lock"),
        }
    }
}

#[test]
fn killed_holder_releases_the_lock_for_the_next_update() {
    let mut fixture = Fixture::new();
    fixture.table.real_process_table = true;
    fixture.stage();
    let (mut child, pid) = start_holder(&fixture.paths.target);
    let owner = fixture
        .owner()
        .expect("the holder did not write its owner file");
    let (number, start) = owner.trim_end().split_once(' ').unwrap();
    assert_eq!(number, pid.to_string());
    assert_eq!(lock::process_holds(pid, start), Some(true));
    let status = child
        .0
        .as_ref()
        .unwrap()
        .kill_and_reap()
        .expect("the test child must be killed and reaped");
    child.0 = None;
    assert_eq!(
        status.signal(),
        Some(libc::SIGKILL),
        "the holder must die from SIGKILL, with no chance to release the lock"
    );
    drop(child);
    assert!(
        fixture.lock().is_dir(),
        "SIGKILL must leave the lock behind, or this test proves nothing"
    );
    assert_eq!(lock::process_holds(pid, start), Some(false));
    assert_eq!(fixture.owner(), Some(owner));
    fixture.assert_relaunched();
}

const PID: u32 = 4242;

#[test]
fn two_takers_cannot_judge_the_same_stale_lock_at_once() {
    let fixture = Fixture::new();
    fixture.held(PID, START);
    fixture.table.holds(PID, OTHER_START);
    let target = &fixture.paths.target;
    let stale = super::FileId::dir(&fixture.lock());
    std::thread::scope(|scope| {
        let (judging, paused) = std::sync::mpsc::channel();
        let (resume, moving) = std::sync::mpsc::channel();
        let taker = scope.spawn(move || {
            let table = Table::new();
            table.between_check_and_rename(move || {
                judging.send(()).unwrap();
                moving.recv_timeout(Duration::from_secs(10)).unwrap();
            });
            Lock::take(target, &table).unwrap()
        });
        paused.recv_timeout(Duration::from_secs(10)).unwrap();
        let competing = Lock::take(target, &fixture.table);
        let still_stale = super::FileId::dir(&fixture.lock()) == stale;
        let bare_mkdir = fs::create_dir(fixture.lock());
        resume.send(()).unwrap();
        let holder = taker.join().unwrap();
        assert!(competing.unwrap().is_none(), "a busy taker did not refuse");
        assert!(still_stale, "another taker moved the lock during judgment");
        assert_eq!(
            bare_mkdir.unwrap_err().kind(),
            std::io::ErrorKind::AlreadyExists
        );
        assert!(holder.is_some(), "one taker must acquire the stale lock");
        drop(holder);
        assert!(!fixture.lock().exists());
    });
}

#[test]
fn parent_gate_releases_its_lock_even_if_a_duplicate_descriptor_is_open() {
    let fixture = Fixture::new();
    let gate = lock::parent_gate(fixture.parent()).unwrap();
    let duplicate = gate.duplicate_descriptor().unwrap();
    assert!(lock::parent_gate(fixture.parent()).is_none());
    drop(gate);
    assert!(
        lock::parent_gate(fixture.parent()).is_some(),
        "a temporary duplicate must not keep the gate locked after the taker exits"
    );
    drop(duplicate);
}

#[test]
fn failed_owner_creation_preserves_an_existing_owner() {
    for replaced in [false, true] {
        let fixture = Fixture::new();
        let path = fixture.lock();
        fs::create_dir(&path).unwrap();
        let dir = super::FileId::dir(&path).unwrap();
        if replaced {
            fs::rename(&path, fixture.root.path().join("original-lock")).unwrap();
            fs::create_dir(&path).unwrap();
        }
        let owner = path.join("owner");
        let content = format!("{PID} {START}\n");
        fs::write(&owner, &content).unwrap();
        let other_dir = super::FileId::dir(&path);
        let other_owner = super::FileId::file(&owner).unwrap();
        assert!(Lock::write_owner(&path, dir, "different\n").is_err());
        assert_eq!(super::FileId::dir(&path), other_dir, "replaced={replaced}");
        assert_eq!(
            super::FileId::file(&owner),
            Some(other_owner),
            "replaced={replaced}"
        );
        assert_eq!(fixture.owner(), Some(content), "replaced={replaced}");
    }
}

#[test]
fn dropping_a_lock_leaves_unexpected_contents_in_place() {
    let fixture = Fixture::new();
    let holder = Lock::take(&fixture.paths.target, &fixture.table)
        .unwrap()
        .unwrap();
    let extra = fixture.lock().join("unexpected");
    fs::create_dir(&extra).unwrap();
    fs::write(extra.join("proof"), b"keep").unwrap();
    drop(holder);
    assert!(!fixture.lock().join("owner").exists());
    assert_eq!(fs::read(extra.join("proof")).unwrap(), b"keep");
}

fn malformed_owner_uses_age(owner: &str) {
    let fixture = Fixture::new();
    fixture.stage();
    let path = fixture.lock();
    fs::create_dir(&path).unwrap();
    fs::write(path.join("owner"), owner).unwrap();
    fixture.stamp(&path, Duration::ZERO, false);
    refused(&fixture, "fresh malformed owner");
    assert!(
        fixture.table.asked.take().is_empty(),
        "invalid owner consulted ps: {owner:?}"
    );
    fixture.stamp(&path, 3 * HOUR + Duration::from_secs(1), false);
    fixture.assert_relaunched();
    assert!(fixture.table.asked.take().is_empty());
}

#[test]
fn zero_and_out_of_range_pids_count_as_no_owner() {
    for pid in [0, i32::MAX as u32 + 1, u32::MAX] {
        malformed_owner_uses_age(&format!("{pid} {START}\n"));
    }
}

#[test]
fn noncanonical_owner_text_counts_as_no_owner() {
    for owner in [
        format!("{PID} Tue Dec  2 10:09:17 2026\n"),
        format!("{PID} Tue\tDec 2 10:09:17  2026\n"),
        format!("{PID} Tue Dec 2 10:09:17\t 2026\n"),
        format!("0{PID} {START}\n"),
        format!("+{PID} {START}\n"),
    ] {
        malformed_owner_uses_age(&owner);
    }
}

fn refused(fixture: &Fixture, kind: &str) {
    fixture.stage();
    let before = fixture.snapshot();
    assert!(
        matches!(fixture.run(), Outcome::Continue(None)),
        "{kind}: the update must not run"
    );
    assert_eq!(fixture.snapshot(), before, "{kind}: something changed");
}

#[test]
fn a_live_holder_keeps_the_lock() {
    let fixture = Fixture::new();
    fixture.held(PID, START);
    refused(&fixture, "live holder");
    assert_eq!(fixture.table.asked.take(), [(PID, START.to_owned())]);
}

#[test]
fn a_failed_process_table_keeps_the_lock() {
    let fixture = Fixture::new();
    fixture.held(PID, START);
    fixture.table.holds(PID, OTHER_START);
    fixture.table.unreadable.set(true);
    refused(&fixture, "ps failed");
    assert_eq!(fixture.table.asked.take(), [(PID, START.to_owned())]);
}

#[test]
fn the_same_number_with_another_start_time_is_taken_over() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.held(PID, START);
    fixture.table.holds(PID, OTHER_START);
    fixture.assert_relaunched();
    assert_eq!(
        fixture.table.asked.take(),
        [(PID, START.to_owned())],
        "the lock names the process and start time that must be checked"
    );
}

fn lock_without_owner() -> Fixture {
    let fixture = Fixture::new();
    fixture.stage();
    fs::create_dir(fixture.lock()).unwrap();
    fixture.stamp(&fixture.lock(), Duration::ZERO, false);
    fixture
}

#[test]
fn a_fresh_lock_without_an_owner_is_kept() {
    let fixture = lock_without_owner();
    refused(&fixture, "no owner, fresh");
    assert!(
        fixture.table.asked.take().is_empty(),
        "there is no process to ask about"
    );
}

#[test]
fn a_lock_without_an_owner_from_the_future_is_kept() {
    let fixture = lock_without_owner();
    fixture.stamp(&fixture.lock(), HOUR, true);
    refused(&fixture, "no owner, future");
}

#[test]
fn a_lock_without_an_owner_older_than_three_hours_is_taken_over() {
    let fixture = lock_without_owner();
    fixture.stamp(&fixture.lock(), 3 * HOUR + Duration::from_secs(1), false);
    fixture.assert_relaunched();
}

#[test]
fn a_lock_without_an_owner_exactly_three_hours_old_is_still_kept() {
    let fixture = lock_without_owner();
    fixture.stamp(&fixture.lock(), 3 * HOUR, false);
    refused(&fixture, "no owner, exactly three hours");
}

#[test]
fn a_symlink_or_a_file_in_place_of_the_lock_is_left_alone() {
    for kind in ["symlink", "file"] {
        let fixture = Fixture::new();
        fixture.stage();
        let outside = fixture.root.path().join("outside");
        fs::create_dir(&outside).unwrap();
        fs::write(outside.join("bytes"), b"outside the lock").unwrap();
        let lock = fixture.lock();
        if kind == "symlink" {
            std::os::unix::fs::symlink(&outside, &lock).unwrap();
        } else {
            fs::write(&lock, b"not a lock").unwrap();
        }
        refused(&fixture, kind);
        assert_eq!(
            fs::read(outside.join("bytes")).unwrap(),
            b"outside the lock"
        );
        let metadata = fs::symlink_metadata(&lock).unwrap();
        assert_eq!(
            metadata.file_type().is_symlink(),
            kind == "symlink",
            "{kind}"
        );
        if kind == "file" {
            assert_eq!(fs::read(&lock).unwrap(), b"not a lock");
        }
    }
}

#[test]
fn an_owner_that_cannot_be_read_counts_as_no_owner() {
    let contents = [
        (None, "a directory named owner"),
        (Some(b"".as_slice()), "empty"),
        (Some(b"4242\n".as_slice()), "only a process number"),
        (Some(b"four two\n".as_slice()), "not a number"),
        (
            Some(b"4242 Tue Dec 22 10:09:17 2026 extra\n".as_slice()),
            "more than a number and a start time",
        ),
    ];
    for (content, kind) in contents {
        let fixture = Fixture::new();
        fixture.stage();
        let lock = fixture.lock();
        fs::create_dir(&lock).unwrap();
        match content {
            None => fs::create_dir(lock.join("owner")).unwrap(),
            Some(bytes) => fs::write(lock.join("owner"), bytes).unwrap(),
        }
        fixture.table.holds(PID, START);
        refused(&fixture, kind);
        assert!(
            fixture.table.asked.take().is_empty(),
            "{kind}: an unreadable owner names no process"
        );
    }
}

#[test]
fn an_unreadable_owner_is_taken_over_once_the_lock_is_old() {
    let fixture = Fixture::new();
    fixture.stage();
    fs::create_dir(fixture.lock()).unwrap();
    fs::write(
        fixture.lock().join("owner"),
        b"left by an older installer\n",
    )
    .unwrap();
    fixture.stamp(&fixture.lock(), 48 * HOUR, false);
    fixture.assert_relaunched();
}

#[test]
fn without_a_staged_update_nothing_is_taken_or_removed() {
    for kind in [
        "live holder",
        "dead holder",
        "no owner, old",
        "leftover copy",
    ] {
        let fixture = Fixture::new();
        match kind {
            "live holder" => fixture.held(PID, START),
            "dead holder" => {
                fixture.held(PID, START);
                fixture.table.holds(PID, OTHER_START);
            }
            "no owner, old" => {
                fs::create_dir(fixture.lock()).unwrap();
                fixture.stamp(&fixture.lock(), 48 * HOUR, false);
            }
            _ => {
                let leftover = fixture.parent().join(".mobe.app.new.Ab12Cd34");
                fs::create_dir(&leftover).unwrap();
                fs::write(leftover.join("bytes"), b"half a copy").unwrap();
            }
        }
        let before = fixture.snapshot();
        assert!(
            matches!(fixture.run(), Outcome::Continue(None)),
            "{kind}: there is nothing to update"
        );
        assert_eq!(fixture.snapshot(), before, "{kind}: something changed");
        assert!(!fixture.paths.log.exists(), "{kind}");
    }
}

fn leftover(fixture: &Fixture, name: &str, content: &[u8]) -> PathBuf {
    let path = fixture.parent().join(name);
    fs::create_dir(&path).unwrap();
    fs::write(path.join("bytes"), content).unwrap();
    path
}

#[test]
fn a_leftover_copy_of_a_killed_update_is_removed_by_the_next_update() {
    for content in [None, Some(b"half a copy".as_slice())] {
        let fixture = Fixture::new();
        fixture.stage();
        let copy = fixture.parent().join(".mobe.app.new.Ab12Cd34");
        if let Some(bytes) = content {
            leftover(&fixture, ".mobe.app.new.Ab12Cd34", bytes);
        } else {
            fs::create_dir(&copy).unwrap();
        }
        fixture.assert_relaunched();
        assert!(!copy.exists(), "{content:?}: the leftover copy is gone");
    }
}

#[test]
fn entries_that_only_look_like_a_leftover_copy_are_kept() {
    for name in [
        ".mobe.app.new.abc",
        ".mobe.app.new.ABCDEFGHI",
        ".mobe.app.new.Ab12Cd3",
        ".mobe.app.new.Ab12Cd34.extra",
        ".mobe.app.new",
        ".mobe.app.new.",
        ".mobe.app.old.Ab12Cd34",
        ".mobe.app.news.Ab12Cd34",
        "mobe.app.new.Ab12Cd34",
    ] {
        let fixture = Fixture::new();
        fixture.stage();
        leftover(&fixture, name, b"not ours to remove");
        fixture.assert_relaunched();
        assert_eq!(
            fs::read(fixture.parent().join(name).join("bytes")).unwrap(),
            b"not ours to remove",
            "{name}"
        );
    }
}

#[test]
fn a_leftover_copy_that_is_a_symlink_is_not_followed() {
    let fixture = Fixture::new();
    fixture.stage();
    let outside = fixture.root.path().join("outside");
    fs::create_dir(&outside).unwrap();
    fs::write(outside.join("bytes"), b"outside").unwrap();
    std::os::unix::fs::symlink(&outside, fixture.parent().join(".mobe.app.new.Ab12Cd34")).unwrap();
    fixture.assert_relaunched();
    assert_eq!(fs::read(outside.join("bytes")).unwrap(), b"outside");
    assert!(
        fs::symlink_metadata(fixture.parent().join(".mobe.app.new.Ab12Cd34"))
            .unwrap()
            .file_type()
            .is_symlink()
    );
}

#[test]
fn a_lock_replaced_between_the_check_and_the_rename_is_not_taken() {
    for kind in ["another holder", "released", "a file"] {
        let fixture = Fixture::new();
        fixture.stage();
        fixture.held(PID, START);
        fixture.table.holds(PID, OTHER_START);
        let lock = fixture.lock();
        let away = fixture.root.path().join("moved-aside");
        fixture.table.between_check_and_rename(move || match kind {
            "another holder" => {
                fs::rename(&lock, &away).unwrap();
                fs::create_dir(&lock).unwrap();
                fs::write(lock.join("owner"), format!("{PID} {START}\n")).unwrap();
            }
            "released" => {
                fs::remove_file(lock.join("owner")).unwrap();
                fs::remove_dir(&lock).unwrap();
            }
            _ => {
                fs::rename(&lock, &away).unwrap();
                fs::write(&lock, b"a file now").unwrap();
            }
        });
        let Outcome::Continue(None) = fixture.run() else {
            panic!("{kind}: the lock changed hands and must not be taken");
        };
        assert!(!fixture.paths.log.exists(), "{kind}");
        let lock = fixture.lock();
        match kind {
            "another holder" => {
                assert_eq!(fixture.owner(), Some(format!("{PID} {START}\n")), "{kind}");
            }
            "released" => assert!(!lock.exists(), "{kind}: nothing is put back"),
            _ => assert_eq!(fs::read(&lock).unwrap(), b"a file now", "{kind}"),
        }
        assert!(
            fs::symlink_metadata(&fixture.paths.target)
                .unwrap()
                .is_dir()
                && fs::read(fixture.paths.target.join("bytes")).unwrap() == b"original app",
            "{kind}: the application is not replaced"
        );
    }
}

#[test]
fn a_new_installer_lock_is_never_renamed_after_the_old_owner_exits() {
    let fixture = Fixture::new();
    fixture.held(PID, START);
    fixture.table.holds(PID, OTHER_START);
    let path = fixture.lock();
    let old = File::open(&path).unwrap();
    let queue = unsafe { libc::kqueue() };
    assert!(queue >= 0, "could not observe installer lock renames");
    let queue = unsafe { OwnedFd::from_raw_fd(queue) };
    let replacement = Rc::new(OnceCell::new());
    let opened = Rc::clone(&replacement);
    let replacing = path.clone();
    let queue_fd = queue.as_raw_fd();
    fixture.table.between_check_and_rename(move || {
        fs::remove_file(replacing.join("owner")).unwrap();
        fs::remove_dir(&replacing).unwrap();
        fs::create_dir(&replacing).unwrap();
        let dir = File::open(&replacing).unwrap();
        let watch = libc::kevent {
            ident: dir.as_raw_fd() as libc::uintptr_t,
            filter: libc::EVFILT_VNODE,
            flags: libc::EV_ADD | libc::EV_CLEAR,
            fflags: libc::NOTE_RENAME,
            data: 0,
            udata: std::ptr::null_mut(),
        };
        assert_eq!(
            unsafe {
                libc::kevent(
                    queue_fd,
                    &watch,
                    1,
                    std::ptr::null_mut(),
                    0,
                    std::ptr::null(),
                )
            },
            0
        );
        opened.set(dir).unwrap();
    });
    assert!(Lock::take(&fixture.paths.target, &fixture.table)
        .unwrap()
        .is_none());
    let id = super::FileId::of(&replacement.get().unwrap().metadata().unwrap());
    assert_ne!(id, super::FileId::of(&old.metadata().unwrap()));
    assert_eq!(super::FileId::dir(&path), Some(id));
    assert!(!path.join("owner").exists());
    assert_eq!(fixture.entries(), [LOCK, "mobe.app"]);

    let timeout = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let mut event = std::mem::MaybeUninit::uninit();
    assert_eq!(
        unsafe {
            libc::kevent(
                queue_fd,
                std::ptr::null(),
                0,
                event.as_mut_ptr(),
                1,
                &timeout,
            )
        },
        0,
        "the replacement lock was renamed even though it ended up back in place"
    );
}

#[test]
fn a_taken_over_lock_holding_more_than_its_owner_is_not_deleted() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.held(PID, START);
    fs::write(fixture.lock().join("held"), b"installer lock").unwrap();
    let id = super::FileId::dir(&fixture.lock());
    fixture.table.holds(PID, OTHER_START);
    let Outcome::Relaunched = fixture.run() else {
        panic!("the holder is gone and the lock is taken over");
    };
    assert!(
        !fixture.lock().exists(),
        "our own lock is released at the end"
    );
    let kept = fixture.entries().into_iter().find(|name| {
        super::FileId::dir(&fixture.parent().join(name)) == id && name.as_str() != LOCK
    });
    let kept = kept.unwrap_or_else(|| {
        panic!(
            "the taken-over lock had more than its owner and must stay, got {:?}",
            fixture.entries()
        )
    });
    let mut inside: Vec<String> = fs::read_dir(fixture.parent().join(&kept))
        .unwrap()
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    inside.sort();
    assert_eq!(inside, ["held", "owner"]);
    assert_eq!(
        fs::read(fixture.parent().join(kept).join("held")).unwrap(),
        b"installer lock"
    );
    assert_eq!(
        fs::read(fixture.paths.target.join("bytes")).unwrap(),
        b"replacement app"
    );
    assert_eq!(
        fixture.entries().len(),
        4,
        "the application, its record, its backup and the kept directory"
    );
}

#[test]
fn a_taken_over_lock_holding_only_its_owner_is_deleted() {
    let fixture = Fixture::new();
    fixture.stage();
    fixture.held(PID, START);
    fixture.table.holds(PID, OTHER_START);
    fixture.assert_relaunched();
    assert_eq!(fixture.entries().len(), 3);
}

#[test]
fn dropping_our_lock_removes_owner_then_directory_only_while_both_are_ours() {
    for kind in ["ours", "lock replaced", "owner replaced", "owner gone"] {
        let fixture = Fixture::new();
        let lock = Lock::take(&fixture.paths.target, &fixture.table)
            .unwrap()
            .expect("a free lock is taken");
        let own_pid = std::process::id();
        assert_eq!(
            fs::read_to_string(fixture.lock().join("owner")).unwrap(),
            format!("{own_pid} {}\n", lock::start_time(own_pid).unwrap()),
            "{kind}: a taken lock names its holder the way ps does"
        );
        let away = fixture.root.path().join("moved-aside");
        let owner = fixture.lock().join("owner");
        match kind {
            "lock replaced" => {
                fs::rename(fixture.lock(), &away).unwrap();
                fs::create_dir(fixture.lock()).unwrap();
            }
            "owner replaced" => {
                fs::rename(&owner, &away).unwrap();
                fs::write(&owner, b"someone else\n").unwrap();
            }
            "owner gone" => fs::remove_file(&owner).unwrap(),
            _ => {}
        }
        drop(lock);
        match kind {
            "ours" => assert!(!fixture.lock().exists(), "{kind}"),
            "lock replaced" => {
                assert_eq!(
                    fixture.entries(),
                    [LOCK, "mobe.app"],
                    "{kind}: the new lock stays and the directory we lost is not removed"
                );
                assert!(away.is_dir(), "{kind}");
            }
            "owner replaced" => {
                assert!(fixture.lock().is_dir(), "{kind}: the directory stays too");
                assert_eq!(
                    fs::read_to_string(&owner).unwrap(),
                    "someone else\n",
                    "{kind}: an owner file that is not ours stays"
                );
            }
            _ => assert!(
                fixture.lock().is_dir(),
                "{kind}: a directory without our owner file is not ours to remove"
            ),
        }
    }
}
