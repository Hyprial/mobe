//! Real-process coverage for external desktop termination on macOS.
//!
//! Decisions (desktop shared-install SIGTERM/SIGINT repair, 2026-12-12):
//! - This is a harness-free test executable so the child host can block signals
//!   before it creates any thread, exactly like the desktop entry point.
//! - The parent sends an exact-pid SIGTERM and SIGINT in separate runs. The host
//!   consumes the signal synchronously and stops a registered bootstrap group
//!   whose leader and descendant both ignore TERM, forcing the bounded KILL and
//!   leader reap path rather than relying on stdin EOF.
//! - Every failure path cleans up only the processes started by this test.
//! - Non-macOS hosts compile an explicit UNMEASURED entry; they never claim
//!   external-signal acceptance from this macOS-only real-process scenario.
//! - SIGKILL cannot be caught and is deliberately outside this host-side test;
//!   physical macOS residual measurement remains a separate acceptance item.

#[cfg(target_os = "macos")]
mod macos {
    use mobe_shell_launcher::{
        BootstrapChildSlot, LaunchCommand, ProcessRequest, ProcessRunner, StopBudget,
        SupervisedChildProcessRunner, TerminationSignals,
    };
    use std::path::{Path, PathBuf};
    use std::process::{Child, Command, ExitStatus};
    use std::thread;
    use std::time::{Duration, Instant};

    const HOST_ENV: &str = "MOBE_LAUNCHER_EXTERNAL_SIGNAL_HOST";
    const POLL: Duration = Duration::from_millis(20);
    const QUICK: StopBudget = StopBudget {
        stdin_grace: Duration::from_millis(100),
        term_grace: Duration::from_millis(100),
    };

    pub(super) fn run() {
        if std::env::var_os(HOST_ENV).is_some() {
            run_host();
            return;
        }
        for (name, signal) in [("SIGTERM", libc::SIGTERM), ("SIGINT", libc::SIGINT)] {
            if let Err(error) = exercise(name, signal) {
                eprintln!("external_signal: FAIL {name}: {error}");
                std::process::exit(1);
            }
            println!("external_signal: PASS {name}");
        }
    }

    fn run_host() {
        let signals = TerminationSignals::block().expect("block external termination signals");
        let directory = PathBuf::from(std::env::var_os(HOST_ENV).expect("host directory"));
        let leader_file = directory.join("leader.pid");
        let grandchild_file = directory.join("grandchild.pid");
        let body = format!(
        "trap '' TERM\nprintf '%s\\n' $$ > '{}'\n( trap '' TERM; exec 0</dev/null 1>&- 2>&-; while :; do sleep 1; done ) &\nprintf '%s\\n' $! > '{}'\nexec 0</dev/null 1>&- 2>&-\nwhile :; do sleep 1; done\n",
        leader_file.display(),
        grandchild_file.display()
    );
        let request = ProcessRequest {
            command: LaunchCommand::new("/bin/sh").with_prefix(["-c", body.as_str()]),
            args: Vec::new(),
            stdin: Vec::new(),
            timeout: Duration::from_secs(30),
            stop_budget: QUICK,
            output_limit: 1024,
        };
        let slot = BootstrapChildSlot::default();
        let runner = SupervisedChildProcessRunner::new(slot.clone());
        let worker = thread::spawn(move || runner.run(&request));
        signals.wait().expect("wait for external termination");
        slot.stop_with(QUICK).expect("stop registered bootstrap");
        let _ = worker.join().expect("join bootstrap runner");
    }

    fn exercise(name: &str, signal: libc::c_int) -> Result<(), String> {
        let directory = tempfile::tempdir().map_err(|error| error.to_string())?;
        let executable = std::env::current_exe().map_err(|error| error.to_string())?;
        let mut child = Command::new(executable)
            .env(HOST_ENV, directory.path())
            .spawn()
            .map_err(|error| error.to_string())?;
        let leader_file = directory.path().join("leader.pid");
        let grandchild_file = directory.path().join("grandchild.pid");
        let result = wait_for_registration(&mut child, &leader_file, &grandchild_file).and_then(
        |(leader, grandchild)| {
            let delivered = unsafe { libc::kill(child.id() as libc::pid_t, signal) };
            if delivered != 0 {
                return Err(format!(
                    "could not deliver {name}: {}",
                    std::io::Error::last_os_error()
                ));
            }
            let status = wait_for_host(&mut child)?;
            let group_survives = wait_for_group_gone(leader);
            let survivors = [leader, grandchild]
                .into_iter()
                .filter(|pid| alive(*pid))
                .collect::<Vec<_>>();
            if !status.success() || group_survives || !survivors.is_empty() {
                return Err(format!(
                    "host status {status:?}; process group alive={group_survives}; surviving bootstrap pids {survivors:?}"
                ));
            }
            Ok(())
        },
    );
        let failed = result.is_err();
        cleanup(&mut child, &leader_file, failed);
        result
    }

    fn wait_for_registration(
        child: &mut Child,
        leader_file: &Path,
        grandchild_file: &Path,
    ) -> Result<(libc::pid_t, libc::pid_t), String> {
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if let (Some(leader), Some(grandchild)) =
                (read_pid(leader_file), read_pid(grandchild_file))
            {
                return Ok((leader, grandchild));
            }
            if let Some(status) = child.try_wait().map_err(|error| error.to_string())? {
                return Err(format!("host exited before registration: {status:?}"));
            }
            thread::sleep(POLL);
        }
        Err("host did not register its bootstrap descendant".to_string())
    }

    fn wait_for_host(child: &mut Child) -> Result<ExitStatus, String> {
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if let Some(status) = child.try_wait().map_err(|error| error.to_string())? {
                return Ok(status);
            }
            thread::sleep(POLL);
        }
        Err("host did not exit after the external signal".to_string())
    }

    fn read_pid(path: &Path) -> Option<libc::pid_t> {
        std::fs::read_to_string(path).ok()?.trim().parse().ok()
    }

    fn alive(pid: libc::pid_t) -> bool {
        let signalled = unsafe { libc::kill(pid, 0) == 0 };
        signalled && !exited_unreaped(pid)
    }

    fn wait_for_group_gone(leader: libc::pid_t) -> bool {
        let deadline = Instant::now() + Duration::from_secs(5);
        while unsafe { libc::kill(-leader, 0) == 0 } && Instant::now() < deadline {
            thread::sleep(POLL);
        }
        unsafe { libc::kill(-leader, 0) == 0 }
    }

    fn exited_unreaped(pid: libc::pid_t) -> bool {
        std::fs::read_to_string(format!("/proc/{pid}/stat"))
            .ok()
            .and_then(|stat| {
                stat.rsplit_once(')')
                    .map(|(_, rest)| rest.trim_start().starts_with('Z'))
            })
            .unwrap_or(false)
    }

    fn cleanup(child: &mut Child, leader_file: &Path, failed: bool) {
        if let Ok(None) = child.try_wait() {
            unsafe { libc::kill(child.id() as libc::pid_t, libc::SIGKILL) };
        }
        if failed {
            if let Some(leader) = read_pid(leader_file) {
                unsafe { libc::kill(-leader, libc::SIGKILL) };
            }
        }
        let _ = child.wait();
        if failed {
            if let Some(leader) = read_pid(leader_file) {
                let deadline = Instant::now() + Duration::from_secs(5);
                while alive(leader) && Instant::now() < deadline {
                    thread::sleep(POLL);
                }
            }
        }
    }
}

#[cfg(target_os = "macos")]
fn main() {
    macos::run();
}

#[cfg(not(target_os = "macos"))]
fn main() {
    println!("external_signal: UNMEASURED (requires macOS)");
}
