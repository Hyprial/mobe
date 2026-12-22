//! macOS swaps a verified update only at shell launch. No pending file means no
//! subprocess, receipt read, lock, or write. The old bundle remains available
//! until the replacement loads the real GUI page. This module never prepares
//! updates, writes installation receipts, or controls a daemon.

mod lock;
#[cfg(test)]
mod lock_tests;
mod state;
mod system;
#[cfg(test)]
mod runner_probe;
#[cfg(test)]
mod tests;

use lock::Lock;
use serde::{Deserialize, Serialize};
use state::{FileId, Pending, SwapNote};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::{Duration, Instant, SystemTime};
use system::System;

const CHILD_BUDGET: Duration = Duration::from_secs(60);
const MIN_OPEN_BUDGET: Duration = Duration::from_secs(15);
const DESKTOP_CONFIG: &str = include_str!("../../../src-tauri/tauri.conf.json");

fn bundle_identifier() -> Option<&'static str> {
    static IDENTIFIER: OnceLock<Option<String>> = OnceLock::new();
    IDENTIFIER
        .get_or_init(|| parse_bundle_identifier(DESKTOP_CONFIG))
        .as_deref()
}

fn parse_bundle_identifier(config: &str) -> Option<String> {
    #[derive(Deserialize)]
    struct DesktopConfig {
        identifier: String,
    }
    let DesktopConfig { identifier } = serde_json::from_str(config).ok()?;
    (!identifier.trim().is_empty()).then_some(identifier)
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Build {
    version: String,
    source_commit: String,
    track: String,
}

impl Build {
    fn valid(&self) -> bool {
        if !state::lowercase_hex(&self.source_commit, 40) || self.version.len() > 128 {
            return false;
        }
        let base = match self.track.as_str() {
            "stable" => self.version.as_str(),
            "internal" | "nightly" => {
                let Some(base) = self
                    .version
                    .strip_suffix(&format!("+g{}", &self.source_commit[..7]))
                else {
                    return false;
                };
                base
            }
            _ => return false,
        };
        base.contains('.')
            && base
                .split('.')
                .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit()))
    }
}

#[derive(Clone)]
struct Paths {
    staging: PathBuf,
    target: PathBuf,
    receipt: PathBuf,
    log: PathBuf,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Reason {
    Staging,
    Pending,
    Lock,
    Copy,
    Signature,
    Team,
    Gatekeeper,
    Plist,
    Mismatch,
    Processes,
    Busy,
    Changed,
    Swap,
    Open,
    Timeout,
    Rollback,
    Note,
}

impl Reason {
    fn code(self) -> &'static str {
        match self {
            Self::Staging => "APP_UPDATE_STAGING_INVALID",
            Self::Pending => "APP_UPDATE_PENDING_INVALID",
            Self::Lock => "APP_UPDATE_LOCK_FAILED",
            Self::Copy => "APP_UPDATE_COPY_FAILED",
            Self::Signature => "APP_UPDATE_SIGNATURE_INVALID",
            Self::Team => "APP_UPDATE_TEAM_INVALID",
            Self::Gatekeeper => "APP_UPDATE_GATEKEEPER_REFUSED",
            Self::Plist => "APP_UPDATE_PLIST_INVALID",
            Self::Mismatch => "APP_UPDATE_PLIST_MISMATCH",
            Self::Processes => "APP_UPDATE_PROCESS_CHECK_FAILED",
            Self::Busy => "APP_UPDATE_APP_RUNNING",
            Self::Changed => "APP_UPDATE_INPUT_CHANGED",
            Self::Swap => "APP_UPDATE_SWAP_FAILED",
            Self::Open => "APP_UPDATE_OPEN_FAILED",
            Self::Timeout => "APP_UPDATE_TIMEOUT",
            Self::Rollback => "APP_UPDATE_ROLLBACK_FAILED",
            Self::Note => "APP_UPDATE_CLEANUP_RECORD_FAILED",
        }
    }

    fn invalid_copy(self) -> bool {
        matches!(
            self,
            Self::Signature | Self::Team | Self::Gatekeeper | Self::Plist | Self::Mismatch
        )
    }
}

trait Operations {
    fn now(&self) -> Instant {
        Instant::now()
    }

    /// The wall-clock time the lock is judged by. Tests pass their own.
    fn wall_clock(&self) -> SystemTime {
        SystemTime::now()
    }

    /// `Some(true)`: the process is running and started at `start`. `Some(false)`:
    /// it is gone, or the number belongs to a process started at another time.
    /// `None`: the process table could not be read. Tests pass their own.
    fn process_holds(&self, pid: u32, start: &str) -> Option<bool> {
        lock::process_holds(pid, start)
    }

    fn metadata(&self, app: &Path, deadline: Instant) -> Result<Build, Reason>;
    fn other_running(&self, target: &Path, deadline: Instant) -> Result<bool, Reason>;
    fn copy(&self, source: &Path, dest: &Path, deadline: Instant) -> Result<(), Reason>;
    fn verified_build(&self, copy: &Path, deadline: Instant) -> Result<Build, Reason>;
    fn exchange(&self, a: &Path, b: &Path) -> io::Result<bool>;
    fn move_to(&self, from: &Path, to: &Path) -> io::Result<()>;
    fn open(&self, target: &Path, deadline: Instant) -> Result<(), Reason>;
}

pub enum Outcome {
    Continue(Option<Box<AppUpdateCleanup>>),
    Relaunched,
}

const NO_UPDATE: Outcome = Outcome::Continue(None);

pub struct AppUpdateCleanup {
    paths: Paths,
    record: (SwapNote, FileId),
}

impl AppUpdateCleanup {
    pub fn after_gui_loaded(self) {
        let Self { paths, record } = self;
        let (note, note_id) = &record;
        if !state::real_ancestors(&paths.target) {
            return;
        }
        let Ok(Some(_lock)) = Lock::take(&paths.target, &System) else {
            return;
        };
        if !state::private_stage(&paths.staging)
            || SwapNote::read(&paths).as_ref() != Some(&record)
            || Pending::read(&paths.staging.join("pending.json"))
                .is_none_or(|pending| pending.build() != note.build)
            || !note.valid_for(&paths, &note.build)
        {
            return;
        }
        if note.previous.remove_dir(&note.old_path(&paths)).is_ok() {
            let _ = note.stage.remove_dir(&paths.staging);
            SwapNote::remove(&paths, *note_id);
        }
    }
}

pub fn try_app_update() -> Outcome {
    try_app_update_with_env(|key| std::env::var_os(key), std::env::current_exe)
}

fn try_app_update_with_env(
    var: impl Fn(&str) -> Option<std::ffi::OsString>,
    current_exe: impl FnOnce() -> io::Result<PathBuf>,
) -> Outcome {
    if var("MOBE_HOME").is_some() || var("MOBE_SHELL_LAUNCHER").is_some() {
        return NO_UPDATE;
    }
    let Some(home) = var("HOME")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
    else {
        return NO_UPDATE;
    };
    let Some(bundle_id) = bundle_identifier() else {
        return NO_UPDATE;
    };
    let staging = home
        .join("Library/Application Support")
        .join(bundle_id)
        .join("app-update");
    if !pending_exists(&staging) {
        return NO_UPDATE;
    }
    let Ok(executable) = current_exe() else {
        return NO_UPDATE;
    };
    let Some(target) = supported_target(&executable, &home) else {
        return NO_UPDATE;
    };
    let config = var("XDG_CONFIG_HOME")
        .filter(|path| !path.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".config"));
    apply_present(
        &Paths {
            staging,
            target,
            receipt: config.join("mobe/install.json"),
            log: home
                .join("Library/Logs")
                .join(bundle_id)
                .join("launcher.log"),
        },
        &System,
    )
}

fn pending_exists(staging: &Path) -> bool {
    !matches!(
        fs::symlink_metadata(staging.join("pending.json")),
        Err(error) if error.kind() == io::ErrorKind::NotFound
    )
}

fn supported_target(executable: &Path, home: &Path) -> Option<PathBuf> {
    let macos = executable.parent()?;
    let contents = macos.parent()?;
    let target = contents.parent()?;
    if macos.file_name()? != "MacOS" || contents.file_name()? != "Contents" {
        return None;
    }
    (target == Path::new("/Applications/mobe.app") || target == home.join("Applications/mobe.app"))
        .then(|| target.to_path_buf())
}

#[cfg(test)]
fn apply(paths: &Paths, ops: &impl Operations) -> Outcome {
    if !pending_exists(&paths.staging) {
        return NO_UPDATE;
    }
    apply_present(paths, ops)
}

fn apply_present(paths: &Paths, ops: &impl Operations) -> Outcome {
    match update(paths, ops) {
        Ok(outcome) => outcome,
        Err(reason) => {
            state::write_failure(paths, reason);
            NO_UPDATE
        }
    }
}

fn update(paths: &Paths, ops: &impl Operations) -> Result<Outcome, Reason> {
    let deadline = ops.now() + CHILD_BUDGET;
    if !state::real_ancestors(&paths.target) {
        return Ok(NO_UPDATE);
    }
    if !state::private_stage(&paths.staging) {
        return Err(Reason::Staging);
    }
    let pending_path = paths.staging.join("pending.json");
    let stage_id = FileId::dir(&paths.staging).ok_or(Reason::Staging)?;
    let pending_id = FileId::file(&pending_path).ok_or(Reason::Pending)?;
    let build = Pending::read(&pending_path).ok_or(Reason::Pending)?.build();
    let own = match ops.metadata(&paths.target, deadline) {
        Ok(own) if own.valid() => own,
        Err(Reason::Timeout) => return Err(Reason::Timeout),
        _ => return Ok(NO_UPDATE),
    };
    if own.version == build.version && own.source_commit == build.source_commit {
        return Ok(Outcome::Continue(
            SwapNote::read(paths)
                .filter(|(note, _)| note.valid_for(paths, &own))
                .map(|record| {
                    Box::new(AppUpdateCleanup {
                        paths: paths.clone(),
                        record,
                    })
                }),
        ));
    }
    if !state::receipt_matches(&paths.receipt, &build)
        || ops.other_running(&paths.target, deadline)?
    {
        return Ok(NO_UPDATE);
    }
    let Some(lock) = Lock::take(&paths.target, ops).map_err(|_| Reason::Lock)? else {
        return Ok(NO_UPDATE);
    };
    lock.remove_leftover_copies();

    let previous = FileId::dir(&paths.target).ok_or(Reason::Changed)?;
    let staged = paths.staging.join("mobe.app");
    let staged_id = FileId::dir(&staged).ok_or(Reason::Staging)?;
    if !state::real_bundle(&staged) {
        return Err(Reason::Staging);
    }
    let parent = paths.target.parent().ok_or(Reason::Copy)?;
    let (copy, token) = state::make_copy(parent).map_err(|_| Reason::Copy)?;
    let installed = FileId::dir(&copy).ok_or(Reason::Copy)?;
    let note = SwapNote {
        token,
        previous,
        installed,
        stage: stage_id,
        pending: pending_id,
        build,
    };
    let result = publish_copy(paths, ops, &staged, &copy, &note, deadline);
    if let Err(reason) = result {
        let _ = installed.remove_dir(&copy);
        if reason.invalid_copy()
            && FileId::dir(&paths.staging) == Some(stage_id)
            && FileId::file(&pending_path) == Some(pending_id)
        {
            let _ = staged_id.remove_dir(&staged);
            let _ = pending_id.remove_file(&pending_path);
        }
    }
    result.map(|()| Outcome::Relaunched)
}

fn publish_copy(
    paths: &Paths,
    ops: &impl Operations,
    staged: &Path,
    copy: &Path,
    note: &SwapNote,
    deadline: Instant,
) -> Result<(), Reason> {
    ops.copy(staged, copy, deadline)?;
    if !state::real_bundle(copy) || ops.verified_build(copy, deadline)? != note.build {
        return Err(Reason::Mismatch);
    }
    if ops.other_running(&paths.target, deadline)? {
        return Err(Reason::Busy);
    }
    validate_inputs(paths, copy, note)?;
    require_launch_budget(ops, deadline)?;
    if SwapNote::settle(paths, ops).map_err(|_| Reason::Note)? {
        if ops.other_running(&paths.target, deadline)? {
            return Err(Reason::Busy);
        }
        validate_inputs(paths, copy, note)?;
        require_launch_budget(ops, deadline)?;
    }
    let note_id = note.store(paths).map_err(|_| Reason::Note)?;
    let old = note.old_path(paths);
    let target = &paths.target;
    let result = require_launch_budget(ops, deadline)
        .and_then(|()| swap(ops, copy, target, &old))
        .and_then(|()| {
            if let Err(reason) = ops.open(target, deadline) {
                rollback(ops, target, &old, copy)?;
                return Err(reason);
            }
            Ok(())
        });
    if result.is_err()
        && !(result == Err(Reason::Rollback) && FileId::dir(&old) == Some(note.previous))
    {
        SwapNote::remove(paths, note_id);
    }
    result
}

fn require_launch_budget(ops: &impl Operations, deadline: Instant) -> Result<(), Reason> {
    if deadline.saturating_duration_since(ops.now()) < MIN_OPEN_BUDGET {
        return Err(Reason::Timeout);
    }
    Ok(())
}

fn validate_inputs(paths: &Paths, copy: &Path, note: &SwapNote) -> Result<(), Reason> {
    if !state::private_stage(&paths.staging)
        || FileId::dir(&paths.staging) != Some(note.stage)
        || FileId::file(&paths.staging.join("pending.json")) != Some(note.pending)
        || Pending::read(&paths.staging.join("pending.json"))
            .is_none_or(|pending| pending.build() != note.build)
        || !state::receipt_matches(&paths.receipt, &note.build)
        || FileId::dir(&paths.target) != Some(note.previous)
        || FileId::dir(copy) != Some(note.installed)
    {
        return Err(Reason::Changed);
    }
    Ok(())
}

fn swap(ops: &impl Operations, copy: &Path, target: &Path, old: &Path) -> Result<(), Reason> {
    if ops.exchange(copy, target).map_err(|_| Reason::Swap)? {
        if ops.move_to(copy, old).is_err() {
            return match ops.exchange(copy, target) {
                Ok(true) => Err(Reason::Swap),
                _ => Err(Reason::Rollback),
            };
        }
    } else {
        ops.move_to(target, old).map_err(|_| Reason::Swap)?;
        if ops.move_to(copy, target).is_err() {
            ops.move_to(old, target).map_err(|_| Reason::Rollback)?;
            return Err(Reason::Swap);
        }
    }
    Ok(())
}

fn rollback(ops: &impl Operations, target: &Path, old: &Path, copy: &Path) -> Result<(), Reason> {
    if ops.exchange(old, target).map_err(|_| Reason::Rollback)? {
        ops.move_to(old, copy).map_err(|_| Reason::Rollback)?;
    } else {
        ops.move_to(target, copy).map_err(|_| Reason::Rollback)?;
        if ops.move_to(old, target).is_err() {
            let _ = ops.move_to(copy, target);
            return Err(Reason::Rollback);
        }
    }
    Ok(())
}
