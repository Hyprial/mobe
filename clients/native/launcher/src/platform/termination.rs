//! Synchronous external termination for the macOS desktop entry point.
//!
//! Decisions (desktop shared-install SIGTERM/SIGINT repair, 2026-12-12):
//! - The entry point blocks SIGTERM and SIGINT before Tauri or the launcher can
//!   create threads. Every later thread inherits that mask, so process-directed
//!   signals remain pending instead of terminating an arbitrary thread.
//! - A dedicated ordinary Rust thread calls `sigwait`; no raw signal handler
//!   runs, and cleanup can safely take locks, stop process groups and reap the
//!   leader. The signal set is fixed at construction, so a wait error is a
//!   fail-closed application exit rather than an unhandled orphan path.
//! - Child processes do not inherit the mask on macOS: the existing spawn
//!   attributes install an empty signal mask before exec. Windows and Linux do
//!   not compile this module and retain their previous behavior.
//! - SIGKILL cannot be waited for or handled. In particular, no parent-death
//!   signal equivalent is claimed for macOS bootstrap descendants.

use std::io;

pub struct TerminationSignals {
    set: libc::sigset_t,
}

impl TerminationSignals {
    pub fn block() -> io::Result<Self> {
        let mut set: libc::sigset_t = 0;
        cvt(unsafe { libc::sigemptyset(&mut set) })?;
        cvt(unsafe { libc::sigaddset(&mut set, libc::SIGTERM) })?;
        cvt(unsafe { libc::sigaddset(&mut set, libc::SIGINT) })?;
        let result = unsafe { libc::pthread_sigmask(libc::SIG_BLOCK, &set, std::ptr::null_mut()) };
        if result != 0 {
            return Err(io::Error::from_raw_os_error(result));
        }
        Ok(Self { set })
    }

    pub fn wait(&self) -> io::Result<()> {
        let mut received = 0;
        let result = unsafe { libc::sigwait(&self.set, &mut received) };
        if result == 0 {
            debug_assert!(received == libc::SIGTERM || received == libc::SIGINT);
            Ok(())
        } else {
            Err(io::Error::from_raw_os_error(result))
        }
    }
}

fn cvt(result: libc::c_int) -> io::Result<()> {
    if result == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}
