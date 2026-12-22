//! The install lock: one updater at a time beside the application.
//!
//! Decisions:
//! - The lock is a directory, because `install.sh` also takes it with `mkdir`
//!   and never takes it over. Only a holder of the kernel lock on the parent
//!   may take over. That lock spans `Lock::take`, not the update. It serializes
//!   launcher takers; a bare installer `mkdir` can still win a vacant name.
//!   Unlock explicitly before closing: a temporary duplicate of the open
//!   descriptor can otherwise keep the lock alive beyond `Lock::take`.
//!   Its holder writes `owner` inside: the holder's process number and that
//!   process's start time on one line, `<pid> <start>`, taken from
//!   `/bin/ps -o lstart= -p <pid>` under `LC_ALL=C TZ=UTC` with the whitespace
//!   squeezed, so a shell script can write the same line. A holder that cannot
//!   read its own start time does not take the lock: it would leave a lock
//!   that nobody could take over for three hours.
//! - A lock whose holder is still running is held. A lock whose holder is gone
//!   (it died, or the number now belongs to a process started at another time)
//!   is stale and is taken over at once. When the process table cannot be read
//!   the lock counts as held: the safe answer when nothing is known.
//! - A lock without a readable `owner` may belong to a holder that has not
//!   written it yet, or to an older installer. It is held unless its directory
//!   is more than three hours old.
//! - After judging the owner gone, look again. The dead holder cannot release
//!   that directory, the gate excludes launchers, and the installer only
//!   removes its own lock. This does not cover aged locks with no valid owner.
//! - Take-over renames the stale lock to a fresh private name beside it and
//!   looks at what moved: it must show the same directory and the same `owner`
//!   as the lock that was judged stale. If it does not, it goes back only
//!   while the lock name is free and nothing is taken. A directory that cannot
//!   go back stays where it was put, because it is not ours to remove. Only a
//!   moved directory holding nothing but `owner` is removed.
//! - While the lock is held, leftover copies of killed updates
//!   (`.mobe.app.new.<token>`) are removed before a new copy is made. No other
//!   updater can be writing one. `.mobe.app.old.*` belongs to the swap record
//!   and is never touched here.
//! - The clock and the process table come from `Operations`, so tests pass
//!   both in and never wait for a lock to age.

use super::state::{self, FileId};
use super::Operations;
use crate::{ChildProcessRunner, LaunchCommand, ProcessRequest, ProcessRunner, StopBudget};
use std::ffi::OsString;
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

const LOCK: &str = ".mobe.app.install-lock";
const OWNER: &str = "owner";
const STALE: &str = ".mobe.app.stale-lock.";
const COPY: &str = ".mobe.app.new.";
const OWNER_LIMIT: u64 = 256;
const PS_BUDGET: Duration = Duration::from_secs(5);

/// How old a lock without a readable `owner` must be before it is taken over.
const ORPHAN_AFTER: Duration = Duration::from_secs(3 * 3600);

#[derive(Debug, PartialEq, Eq)]
enum ProcessStart {
    Present(String),
    Gone,
}

/// Read `ps -o lstart=` under `LC_ALL=C TZ=UTC` and normalize its whitespace.
/// An empty exit-1 result is ambiguous until the kernel confirms ESRCH.
fn process_start(pid: u32) -> Option<ProcessStart> {
    let native_pid = libc::pid_t::try_from(pid).ok().filter(|pid| *pid > 0)?;
    let request = ProcessRequest {
        command: LaunchCommand::new("/usr/bin/env")
            .with_prefix(["-i", "LC_ALL=C", "TZ=UTC", "/bin/ps", "-o", "lstart=", "-p"]),
        args: vec![OsString::from(pid.to_string())],
        stdin: Vec::new(),
        timeout: PS_BUDGET,
        stop_budget: StopBudget {
            stdin_grace: Duration::ZERO,
            term_grace: Duration::ZERO,
        },
        output_limit: 4096,
    };
    let output = ChildProcessRunner.run(&request).ok()?;
    let text = std::str::from_utf8(&output.stdout).ok()?;
    let line = text.split_whitespace().collect::<Vec<_>>().join(" ");
    match output.status {
        Some(0) if canonical_start(&line) => Some(ProcessStart::Present(line)),
        Some(1) if line.is_empty() && output.stderr.is_empty() => {
            if unsafe { libc::kill(native_pid, 0) } == -1
                && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
            {
                return Some(ProcessStart::Gone);
            }
            None
        }
        _ => None,
    }
}

pub(super) fn start_time(pid: u32) -> Option<String> {
    match process_start(pid)? {
        ProcessStart::Present(start) => Some(start),
        ProcessStart::Gone => None,
    }
}

/// `Some(true)`: the process is running and started at `start`. `Some(false)`:
/// it is gone, or the number belongs to a process started at another time.
/// `None`: the process table could not be read.
pub(super) fn process_holds(pid: u32, start: &str) -> Option<bool> {
    Some(match process_start(pid)? {
        ProcessStart::Present(actual) => actual == start,
        ProcessStart::Gone => false,
    })
}

pub(super) struct Lock {
    path: PathBuf,
    dir: FileId,
    owner: FileId,
}

impl Lock {
    /// `Ok(None)`: the parent gate is unavailable, another holder keeps the
    /// lock, or a competing creator won. `Err`: the lock could not be read
    /// or created, or this process cannot read its own start time.
    pub(super) fn take(target: &Path, ops: &impl Operations) -> io::Result<Option<Self>> {
        let Some(_gate) = target.parent().and_then(parent_gate) else {
            return Ok(None);
        };
        let path = target.with_file_name(LOCK);
        let pid = std::process::id();
        let start = start_time(pid).ok_or_else(|| io::Error::other("start time unknown"))?;
        let line = format!("{pid} {start}\n");
        if let Some(lock) = Self::create(&path, &line)? {
            return Ok(Some(lock));
        }
        let Some(seen) = look(&path)? else {
            return Ok(None);
        };
        if !abandoned(&seen, &path, ops)
            || look(&path)?.as_ref() != Some(&seen)
            || !take_over(&path, &seen)?
        {
            return Ok(None);
        }
        Self::create(&path, &line)
    }

    /// Remove what killed updates left: every direct child of the
    /// application's folder named `.mobe.app.new.` and a valid token that is a
    /// real directory of this user. A failure to remove one is ignored.
    pub(super) fn remove_leftover_copies(&self) {
        let Some(parent) = self.path.parent() else {
            return;
        };
        let Ok(entries) = fs::read_dir(parent) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if leftover_copy(&path) {
                let _ = fs::remove_dir_all(&path);
            }
        }
    }

    /// Create the lock at `path` and write `line` into `owner`. A directory
    /// this function created is removed again when `owner` cannot be written:
    /// a lock without an `owner` would block every later update for hours.
    fn create(path: &Path, line: &str) -> io::Result<Option<Self>> {
        match DirBuilder::new().mode(0o700).create(path) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => return Ok(None),
            Err(error) => return Err(error),
        }
        let dir = FileId::dir(path).ok_or_else(|| io::Error::other("lock changed"))?;
        Self::write_owner(path, dir, line).map(Some)
    }

    pub(super) fn write_owner(path: &Path, dir: FileId, line: &str) -> io::Result<Self> {
        if FileId::dir(path) != Some(dir) {
            return Err(io::Error::other("lock changed"));
        }
        let owner = path.join(OWNER);
        let mut file = match OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW_ANY)
            .open(&owner)
        {
            Ok(file) => file,
            Err(error) => {
                let _ = remove_empty_dir(path, dir);
                return Err(error);
            }
        };
        let id = FileId::of(&file.metadata()?);
        let lock = Self {
            path: path.to_path_buf(),
            dir,
            owner: id,
        };
        file.write_all(line.as_bytes())?;
        file.sync_all()?;
        if FileId::dir(path) != Some(dir) || FileId::file(&owner) != Some(id) {
            return Err(io::Error::other("lock or owner changed"));
        }
        Ok(lock)
    }

    /// Remove `owner` and then the directory, only while both are still ours.
    fn remove(&self) -> io::Result<()> {
        let owner = self.path.join(OWNER);
        if FileId::dir(&self.path) != Some(self.dir) || FileId::file(&owner) != Some(self.owner) {
            return Ok(());
        }
        self.owner.remove_file(&owner)?;
        remove_empty_dir(&self.path, self.dir)
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        let _ = self.remove();
    }
}

pub(super) struct ParentGate(File);

impl Drop for ParentGate {
    fn drop(&mut self) {
        let _ = unsafe { libc::flock(self.0.as_raw_fd(), libc::LOCK_UN) };
    }
}

#[cfg(test)]
impl ParentGate {
    pub(super) fn duplicate_descriptor(&self) -> io::Result<File> {
        self.0.try_clone()
    }
}

pub(super) fn parent_gate(parent: &Path) -> Option<ParentGate> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_CLOEXEC | libc::O_NOFOLLOW_ANY)
        .open(parent)
        .ok()?;
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return None;
    }
    Some(ParentGate(file))
}

fn remove_empty_dir(path: &Path, dir: FileId) -> io::Result<()> {
    if FileId::dir(path) != Some(dir) {
        return Err(io::Error::other("directory changed"));
    }
    fs::remove_dir(path)
}

/// One look at a lock: which directory holds the name, and what its `owner`
/// file says, as written. Two looks are equal when they show the same
/// directory and the same `owner`, which is what take-over relies on.
#[derive(Eq, PartialEq)]
struct Look {
    dir: FileId,
    owner: Option<String>,
}

/// `Ok(None)`: nothing holds the name, or something that is not a directory
/// does (a file or a symbolic link is never followed).
fn look(path: &Path) -> io::Result<Option<Look>> {
    let Some(dir) = FileId::dir(path) else {
        return Ok(None);
    };
    let owner = read_owner(&path.join(OWNER));
    if FileId::dir(path) != Some(dir) {
        return Err(io::Error::other("lock changed"));
    }
    Ok(Some(Look { dir, owner }))
}

/// An `owner` line without its newline: a process number, one space, and a
/// start time made of exactly the five fields `ps -o lstart=` prints under
/// `LC_ALL=C` (`Tue Dec 22 10:09:17 2026`).
fn parse_owner(line: &str) -> Option<(u32, &str)> {
    let (number, start) = line.split_once(' ')?;
    if number.starts_with('0') || !number.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    let pid = number.parse::<i32>().ok().filter(|pid| *pid > 0)? as u32;
    canonical_start(start).then_some((pid, start))
}

fn canonical_start(start: &str) -> bool {
    let mut fields = start.split(' ');
    (0..5).all(|_| {
        fields
            .next()
            .is_some_and(|field| !field.is_empty() && field.bytes().all(|b| b.is_ascii_graphic()))
    }) && fields.next().is_none()
}

/// The text of an `owner` file. Anything else (missing, a directory, a link,
/// longer than `OWNER_LIMIT`, another shape) reads as `None`, the same as no
/// file.
fn read_owner(path: &Path) -> Option<String> {
    let bytes = state::read_bounded(path, OWNER_LIMIT)?;
    let text = std::str::from_utf8(&bytes).ok()?;
    let line = text.strip_suffix('\n')?;
    parse_owner(line).map(|_| line.to_owned())
}

/// Whether a lock that was seen has no holder that can still be running.
/// `process_holds` is the last thing asked before the lock is moved, so a lock
/// that changes after this answer is caught by the second look.
fn abandoned(seen: &Look, path: &Path, ops: &impl Operations) -> bool {
    let Some(line) = &seen.owner else {
        let now = ops.wall_clock();
        return modified(path).is_some_and(|modified| {
            now.duration_since(modified)
                .is_ok_and(|age| age > ORPHAN_AFTER)
        });
    };
    parse_owner(line).is_some_and(|(pid, start)| ops.process_holds(pid, start) == Some(false))
}

fn modified(path: &Path) -> Option<SystemTime> {
    fs::symlink_metadata(path).ok()?.modified().ok()
}

/// Move the lock that was seen out of the way. `Ok(true)`: the lock is gone
/// from the lock name, and removed when it held nothing but `owner`.
/// `Ok(false)`: the lock changed since it was judged (released, replaced, or
/// the move failed), so nothing is taken. What was moved is put back only
/// while the lock name is free; otherwise it stays beside the lock, because
/// it is not ours to remove.
fn take_over(path: &Path, seen: &Look) -> io::Result<bool> {
    let parent = path
        .parent()
        .ok_or_else(|| io::Error::other("lock has no parent"))?;
    let aside = fresh_name(parent)?;
    if state::move_exclusive(path, &aside).is_err() {
        return Ok(false);
    }
    match look(&aside) {
        Ok(moved) if moved.as_ref() == Some(seen) => {
            remove_if_only_owner(&aside, seen);
            Ok(true)
        }
        _ => {
            let _ = state::move_exclusive(&aside, path);
            Ok(false)
        }
    }
}

/// Remove a moved lock when it holds nothing but its `owner` file. Anything
/// else inside, an `owner` that is not a file, or a directory that is no
/// longer the one that was moved: it is kept, because it is not ours to
/// judge. A failure to remove leaves the directory where it is.
fn remove_if_only_owner(aside: &Path, seen: &Look) {
    let Ok(entries) = fs::read_dir(aside) else {
        return;
    };
    let mut names: Vec<_> = entries.flatten().map(|entry| entry.file_name()).collect();
    names.sort();
    let empty = names.is_empty();
    let only_file = names.len() == 1
        && names[0] == OWNER
        && fs::symlink_metadata(aside.join(OWNER)).is_ok_and(|metadata| metadata.is_file());
    if !(empty || only_file) || FileId::dir(aside) != Some(seen.dir) {
        return;
    }
    if !empty {
        let _ = fs::remove_file(aside.join(OWNER));
    }
    let _ = remove_empty_dir(aside, seen.dir);
}

/// A name nobody has used beside the lock: `mkdtemp` makes it, so it is
/// fresh and private, and it is given up again right away.
fn fresh_name(parent: &Path) -> io::Result<PathBuf> {
    let path = state::make_private_dir(parent, STALE)?;
    fs::remove_dir(&path)?;
    Ok(path)
}

/// Whether `path` is a leftover copy of an update: a real directory of this
/// user named `.mobe.app.new.` and a valid token of eight letters or digits.
/// A symbolic link is not a directory here, so it is never followed.
fn leftover_copy(path: &Path) -> bool {
    let valid = path
        .file_name()
        .and_then(|name| name.to_str())
        .and_then(|name| {
            name.strip_prefix(COPY).filter(|token| {
                token.len() == 8 && token.bytes().all(|ch| ch.is_ascii_alphanumeric())
            })
        });
    valid.is_some()
        && fs::symlink_metadata(path).is_ok_and(|metadata| {
            metadata.file_type().is_dir() && metadata.uid() == unsafe { libc::geteuid() }
        })
}
