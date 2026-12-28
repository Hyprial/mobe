//! Same-user local IPC client for Linux, macOS and Windows.

#[cfg(any(test, windows))]
mod endpoint;
#[cfg(any(target_os = "linux", target_os = "macos"))]
mod unix;
#[cfg(windows)]
mod windows;

#[cfg(any(target_os = "linux", target_os = "macos"))]
use unix as platform;
#[cfg(windows)]
use windows as platform;

#[cfg(not(any(target_os = "linux", target_os = "macos", windows)))]
compile_error!("mobe-local-ipc requires Linux, macOS, or Windows");

use std::fmt;
use std::io;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};

const RETRY_INTERVAL: Duration = Duration::from_millis(10);
const MAX_CONNECT_WORKERS: usize = 16;
static CONNECT_WORKERS: AtomicUsize = AtomicUsize::new(0);

#[doc = "A connect or transfer failure, free of endpoint names and user identifiers."]
#[derive(Debug)]
pub enum Error {
    InvalidEndpoint,
    PermissionDenied(io::Error),
    IdentityUnknown(io::Error),
    IdentityMismatch,
    TimedOut,
    Cancelled,
    Disconnected,
    Io(io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidEndpoint => "invalid local Windows IPC endpoint",
            Self::PermissionDenied(_) => "local IPC permission denied",
            Self::IdentityUnknown(_) => "local IPC peer identity could not be verified",
            Self::IdentityMismatch => "local IPC peer is owned by another user",
            Self::TimedOut => "local IPC deadline expired",
            Self::Cancelled => "local IPC operation cancelled",
            Self::Disconnected => "local IPC peer disconnected",
            Self::Io(_) => "local IPC I/O failed",
        })
    }
}

impl std::error::Error for Error {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::PermissionDenied(error) | Self::IdentityUnknown(error) | Self::Io(error) => {
                Some(error)
            }
            _ => None,
        }
    }
}

impl From<io::Error> for Error {
    fn from(error: io::Error) -> Self {
        match error.kind() {
            io::ErrorKind::PermissionDenied => Self::PermissionDenied(error),
            io::ErrorKind::BrokenPipe
            | io::ErrorKind::ConnectionAborted
            | io::ErrorKind::ConnectionReset
            | io::ErrorKind::NotConnected => Self::Disconnected,
            _ => Self::Io(error),
        }
    }
}

#[doc = "Bytes confirmed written by the OS before a failure, not bytes read by the peer.\nIf the last write could not be accounted for, close rather than retrying the remainder."]
#[derive(Debug)]
pub struct WriteError {
    pub written: usize,
    pub progress_uncertain: bool,
    pub cause: Error,
}

impl fmt::Display for WriteError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} ({} bytes confirmed", self.cause, self.written)?;
        if self.progress_uncertain {
            f.write_str(", further progress unknown")?;
        }
        f.write_str(")")
    }
}

impl std::error::Error for WriteError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.cause)
    }
}

#[doc = "A one-shot cancellation signal. All clones wake on cancellation; use a new token for an independent operation. A token may be shared across threads."]
#[derive(Clone)]
pub struct CancellationToken(Arc<Cancellation>);

struct Cancellation {
    cancelled: AtomicBool,
    signal: platform::CancelSignal,
}

impl CancellationToken {
    pub fn new() -> io::Result<Self> {
        Ok(Self(Arc::new(Cancellation {
            cancelled: AtomicBool::new(false),
            signal: platform::CancelSignal::new()?,
        })))
    }

    pub fn cancel(&self) -> io::Result<()> {
        self.0.cancelled.store(true, Ordering::Release);
        self.0.signal.notify()
    }

    pub fn is_cancelled(&self) -> bool {
        self.0.cancelled.load(Ordering::Acquire)
    }
}

#[derive(Clone, Copy)]
struct Budget<'a> {
    deadline: Instant,
    cancel: &'a CancellationToken,
}

impl Budget<'_> {
    fn remaining(self) -> Result<Duration, Error> {
        if self.cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            Err(Error::TimedOut)
        } else {
            Ok(remaining)
        }
    }

    fn check(self) -> Result<(), Error> {
        self.remaining().map(|_| ())
    }

    fn retry(self) -> Result<(), Error> {
        self.cancel
            .0
            .signal
            .wait(self.remaining()?.min(RETRY_INTERVAL))?;
        self.check()
    }
}

fn admit<T>(stream: T, same_user: impl FnOnce(&T) -> io::Result<bool>) -> Result<T, Error> {
    if same_user(&stream).map_err(Error::IdentityUnknown)? {
        Ok(stream)
    } else {
        Err(Error::IdentityMismatch)
    }
}

struct ConnectSlot;

impl ConnectSlot {
    fn acquire(budget: Budget<'_>) -> Result<Self, Error> {
        loop {
            budget.check()?;
            if CONNECT_WORKERS
                .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |active| {
                    (active < MAX_CONNECT_WORKERS).then_some(active + 1)
                })
                .is_ok()
            {
                return Ok(Self);
            }
            budget.retry()?;
        }
    }
}

impl Drop for ConnectSlot {
    fn drop(&mut self) {
        CONNECT_WORKERS.fetch_sub(1, Ordering::Relaxed);
    }
}

#[doc = "A peer-verified byte stream with a private native handle. A shared reference permits full duplex; callers must serialize reads with reads and writes with writes."]
#[derive(Debug)]
pub struct LocalIpcStream(platform::Stream);

impl LocalIpcStream {
    #[doc = "Connects and verifies the peer before returning a usable stream. One deadline covers endpoint resolution, retries and verification. A stalled filesystem syscall may outlive this call on a bounded worker; the worker owns the handle and cannot send application bytes."]
    pub fn connect(
        endpoint: impl AsRef<Path>,
        deadline: Instant,
        cancel: &CancellationToken,
    ) -> Result<Self, Error> {
        let budget = Budget { deadline, cancel };
        let slot = ConnectSlot::acquire(budget)?;
        let endpoint = endpoint.as_ref().to_owned();
        let worker_cancel = cancel.clone();
        let (send, receive) = mpsc::sync_channel(1);
        std::thread::Builder::new()
            .name("mobe-ipc-connect".into())
            .spawn(move || {
                let _slot = slot;
                let worker_budget = Budget {
                    deadline,
                    cancel: &worker_cancel,
                };
                let result = worker_budget
                    .check()
                    .and_then(|()| platform::connect(&endpoint, worker_budget))
                    .and_then(|stream| worker_budget.check().map(|()| stream));
                let _ = send.send(result);
            })?;
        loop {
            let wait = budget.remaining()?.min(RETRY_INTERVAL);
            match receive.recv_timeout(wait) {
                Ok(result) => {
                    budget.check()?;
                    return result.map(Self);
                }
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(io::Error::other("local IPC connect worker failed").into());
                }
            }
        }
    }

    #[doc = "Reads up to `buffer.len()` bytes. EOF on a nonempty buffer is `Disconnected`. An empty buffer is a no-op."]
    pub fn read(
        &self,
        buffer: &mut [u8],
        deadline: Instant,
        cancel: &CancellationToken,
    ) -> Result<usize, Error> {
        if buffer.is_empty() {
            return Ok(0);
        }
        match self.0.read(buffer, Budget { deadline, cancel })? {
            0 => Err(Error::Disconnected),
            count => Ok(count),
        }
    }

    #[doc = "Writes the entire buffer using one deadline. Completed I/O wins a race with cancellation; no further write is issued after the stop is observed. An empty buffer is a no-op."]
    pub fn write_all(
        &self,
        buffer: &[u8],
        deadline: Instant,
        cancel: &CancellationToken,
    ) -> Result<(), WriteError> {
        let budget = Budget { deadline, cancel };
        let mut written = 0;
        while written < buffer.len() {
            let (cause, progress_uncertain) = match self.0.write(&buffer[written..], budget) {
                Ok(0) => (Error::Disconnected, false),
                Ok(count) => {
                    written += count;
                    continue;
                }
                Err(error) => error,
            };
            return Err(WriteError {
                written,
                progress_uncertain,
                cause,
            });
        }
        Ok(())
    }
}

#[cfg(test)]
#[path = "../tests/connection.rs"]
mod connection_tests;
#[cfg(test)]
#[path = "../tests/identity.rs"]
mod identity_tests;
