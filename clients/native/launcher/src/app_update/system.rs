//! macOS operations used by the launch-time update. Commands use absolute paths,
//! an empty inherited environment, bounded output, and a shared deadline.

use super::{bundle_identifier, Build, Operations, Reason};
use crate::{
    ChildProcessRunner, LaunchCommand, ProcessError, ProcessOutput, ProcessRequest, ProcessRunner,
    StopBudget,
};
use std::ffi::{CString, OsStr, OsString};
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::time::{Duration, Instant};

pub(super) const TEAM_ID: &str = "X477ZWLC8H";
const TRANSLOCATED: &str =
    "(/[^/[:space:]]+)*/AppTranslocation/[^/[:space:]]+/d/mobe[.]app/Contents/MacOS/";

pub(super) struct System;

fn run(
    tool: &str,
    args: &[&OsStr],
    deadline: Instant,
    failure: Reason,
) -> Result<ProcessOutput, Reason> {
    let timeout = deadline
        .checked_duration_since(Instant::now())
        .ok_or(Reason::Timeout)?;
    let request = ProcessRequest {
        command: LaunchCommand::new("/usr/bin/env").with_prefix(["-i", "LC_ALL=C", tool]),
        args: args.iter().map(OsString::from).collect(),
        stdin: Vec::new(),
        timeout,
        stop_budget: StopBudget {
            stdin_grace: Duration::ZERO,
            term_grace: Duration::ZERO,
        },
        output_limit: 16 * 1024,
    };
    let output = ChildProcessRunner
        .run(&request)
        .map_err(|error| match error {
            ProcessError::Timeout => Reason::Timeout,
            _ => failure,
        })?;
    if Instant::now() >= deadline {
        return Err(Reason::Timeout);
    }
    Ok(output)
}

fn checked(
    tool: &str,
    args: &[&OsStr],
    deadline: Instant,
    failure: Reason,
) -> Result<ProcessOutput, Reason> {
    let output = run(tool, args, deadline, failure)?;
    if output.status != Some(0) {
        return Err(failure);
    }
    Ok(output)
}

fn arg(value: &str) -> &OsStr {
    OsStr::new(value)
}

fn plist_key(plist: &Path, key: &str, deadline: Instant) -> Result<String, Reason> {
    let result = checked(
        "/usr/bin/plutil",
        &[
            arg("-extract"),
            arg(key),
            arg("raw"),
            arg("-expect"),
            arg("string"),
            arg("-n"),
            arg("--"),
            plist.as_os_str(),
        ],
        deadline,
        Reason::Plist,
    )?;
    String::from_utf8(result.stdout).map_err(|_| Reason::Plist)
}

pub(super) fn process_pattern(target: &Path) -> Result<String, Reason> {
    let target = target.to_str().ok_or(Reason::Processes)?;
    let mut escaped = String::new();
    for ch in target.chars() {
        if "[]\\.^$*+?(){}|".contains(ch) {
            escaped.push('\\');
        }
        escaped.push(ch);
    }
    Ok(format!("^({escaped}/Contents/MacOS/|{TRANSLOCATED})"))
}

fn rename_with(from: &Path, to: &Path, flags: libc::c_uint) -> io::Result<()> {
    let from = CString::new(from.as_os_str().as_bytes())?;
    let to = CString::new(to.as_os_str().as_bytes())?;
    if unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), flags) } == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

impl Operations for System {
    fn metadata(&self, app: &Path, deadline: Instant) -> Result<Build, Reason> {
        let contents = app.join("Contents");
        let plist = contents.join("Info.plist");
        if !super::state::is_dir(&contents) || !super::state::is_bounded_file(&plist, 64 * 1024) {
            return Err(Reason::Plist);
        }
        Ok(Build {
            version: plist_key(&plist, "MobeReleaseVersion", deadline)?,
            source_commit: plist_key(&plist, "MobeSourceCommit", deadline)?,
            track: plist_key(&plist, "MobeTrack", deadline)?,
        })
    }

    fn other_running(&self, target: &Path, deadline: Instant) -> Result<bool, Reason> {
        let pattern = process_pattern(target)?;
        let output = run(
            "/usr/bin/pgrep",
            &[arg("-f"), arg(&pattern)],
            deadline,
            Reason::Processes,
        )?;
        match output.status {
            Some(1) if output.stdout.is_empty() => Ok(false),
            Some(0) => {
                let pids = std::str::from_utf8(&output.stdout).map_err(|_| Reason::Processes)?;
                if pids.is_empty() {
                    return Err(Reason::Processes);
                }
                let mut other = false;
                for pid in pids.lines() {
                    let pid = pid.parse::<u32>().map_err(|_| Reason::Processes)?;
                    other |= pid != std::process::id();
                }
                Ok(other)
            }
            _ => Err(Reason::Processes),
        }
    }

    fn copy(&self, source: &Path, copy: &Path, deadline: Instant) -> Result<(), Reason> {
        checked(
            "/usr/bin/ditto",
            &[source.as_os_str(), copy.as_os_str()],
            deadline,
            Reason::Copy,
        )?;
        Ok(())
    }

    fn verified_build(&self, copy: &Path, deadline: Instant) -> Result<Build, Reason> {
        self.signature_valid(copy, deadline)?;
        self.identity_accepted(copy, deadline)?;
        self.metadata(copy, deadline)
    }

    fn exchange(&self, a: &Path, b: &Path) -> io::Result<bool> {
        match rename_with(a, b, libc::RENAME_SWAP) {
            Ok(()) => Ok(true),
            Err(error) if matches!(error.raw_os_error(), Some(libc::ENOTSUP | libc::ENOSYS)) => {
                Ok(false)
            }
            Err(error) => Err(error),
        }
    }

    fn move_to(&self, from: &Path, to: &Path) -> io::Result<()> {
        rename_with(from, to, libc::RENAME_EXCL)
    }

    fn open(&self, target: &Path, deadline: Instant) -> Result<(), Reason> {
        checked(
            "/usr/bin/open",
            &[arg("-n"), target.as_os_str()],
            deadline,
            Reason::Open,
        )?;
        Ok(())
    }
}

impl System {
    pub(super) fn signature_valid(&self, copy: &Path, deadline: Instant) -> Result<(), Reason> {
        checked(
            "/usr/bin/codesign",
            &[
                arg("--verify"),
                arg("--deep"),
                arg("--strict"),
                copy.as_os_str(),
            ],
            deadline,
            Reason::Signature,
        )?;
        Ok(())
    }

    pub(super) fn identity_accepted(&self, copy: &Path, deadline: Instant) -> Result<(), Reason> {
        self.identity_display(copy, deadline)?;
        checked(
            "/usr/sbin/spctl",
            &[
                arg("--assess"),
                arg("--type"),
                arg("execute"),
                copy.as_os_str(),
            ],
            deadline,
            Reason::Gatekeeper,
        )?;
        Ok(())
    }

    fn identity_display(&self, copy: &Path, deadline: Instant) -> Result<(), Reason> {
        let display = checked(
            "/usr/bin/codesign",
            &[arg("--display"), arg("--verbose=4"), copy.as_os_str()],
            deadline,
            Reason::Team,
        )?;
        let info = std::str::from_utf8(&display.stderr).map_err(|_| Reason::Team)?;
        if !signed_identity(info) {
            return Err(Reason::Team);
        }
        Ok(())
    }
}

pub(super) fn signed_identity(info: &str) -> bool {
    fn matches_key(info: &str, key: &str, expected: &str) -> bool {
        let mut values = info.lines().filter_map(|line| line.strip_prefix(key));
        values.next() == Some(expected) && values.next().is_none()
    }
    matches_key(info, "TeamIdentifier=", TEAM_ID)
        && bundle_identifier().is_some_and(|id| matches_key(info, "Identifier=", id))
}
