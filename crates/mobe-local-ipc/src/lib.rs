//! Blocking client for the local daemon endpoint, one line per message.
//!
//! The peer is `mobe.kernel.listen_local_ipc`: an AF_UNIX socket on macOS and
//! Linux, a current-user named pipe on Windows. [`Connection::connect`] returns
//! only after the peer is proven to be the current user, and nothing is sent
//! before that. Line contents are opaque here.
//!
//! A failed connect means nothing was executed. It does not mean that no daemon
//! is running: macOS refuses a connection to a full queue exactly as it refuses
//! one to a dead socket, so both are [`ErrorKind::Unreachable`]. Callers must
//! not start another daemon on that evidence alone.

#[cfg(unix)]
#[path = "posix.rs"]
mod platform;
#[cfg(windows)]
#[path = "windows.rs"]
mod platform;
#[cfg(test)]
mod tests;

use platform::{Identity, Signal, Stream};
use std::fmt;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// Longest line sent, without its newline: the longest request the daemon's
/// `_serve_connection` accepts however its bytes are split.
pub const MAX_REQUEST_BYTES: usize = 8 * 1024 * 1024;
/// Longest line received, without its newline.
pub const MAX_RESPONSE_BYTES: usize = 16 * 1024 * 1024;

const CHUNK_BYTES: usize = 16 * 1024;
const RETRY_INTERVAL: Duration = Duration::from_millis(10);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ErrorKind {
    Timeout,
    /// Cancelled or closed on this side.
    Cancelled,
    /// The peer's user could not be read; the connection was refused.
    IdentityUnreadable,
    /// The peer belongs to another user; the connection was refused.
    NotSameUser,
    /// The Windows pipe belongs to the Administrators group; the connection was
    /// refused. This is usually an older daemon started as administrator.
    /// Callers should tell the user to update the command line tool first, then
    /// restart the daemon as a normal user, not as administrator.
    OwnedByAdministrators,
    /// The peer closed the connection.
    Closed,
    /// The queue or pipe was still full at the deadline.
    Busy,
    /// No connection. On macOS this includes a full queue.
    Unreachable,
    /// A malformed endpoint, or a line that is too long or contains a line break.
    InvalidInput,
    /// Any other system failure.
    Io,
}

#[derive(Clone, Copy, Debug)]
pub struct Error {
    pub kind: ErrorKind,
    /// The operating system's error code, when there is one.
    pub code: Option<i32>,
}

impl Error {
    fn os(kind: ErrorKind, error: &std::io::Error) -> Self {
        let code = error.raw_os_error();
        Self { kind, code }
    }
}

impl From<ErrorKind> for Error {
    fn from(kind: ErrorKind) -> Self {
        Self { kind, code: None }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "local IPC failed: {:?}", self.kind)?;
        match self.code {
            Some(code) => write!(formatter, " (os error {code})"),
            None => Ok(()),
        }
    }
}

impl std::error::Error for Error {}

pub type Result<T> = std::result::Result<T, Error>;

/// Cancels one connection from any thread, including while it is connecting.
/// Cancellation is permanent.
#[derive(Clone)]
pub struct Canceller {
    inner: Arc<(AtomicBool, Signal)>,
}

impl Canceller {
    pub fn new() -> Result<Self> {
        let signal = Signal::new().map_err(|error| Error::os(ErrorKind::Io, &error))?;
        Ok(Self {
            inner: Arc::new((AtomicBool::new(false), signal)),
        })
    }

    pub fn cancel(&self) {
        if !self.inner.0.swap(true, Ordering::SeqCst) {
            self.inner.1.raise();
        }
    }

    fn check(&self) -> Result<()> {
        if self.inner.0.load(Ordering::SeqCst) {
            return Err(ErrorKind::Cancelled.into());
        }
        Ok(())
    }
}

struct Inner {
    stream: Stream,
    canceller: Canceller,
    incoming: Mutex<Vec<u8>>,
    outgoing: Mutex<()>,
}

/// A verified connection. Clones share it, so one thread can read while another
/// writes; the system handle is released with the last clone.
#[derive(Clone)]
pub struct Connection {
    inner: Arc<Inner>,
}

impl Connection {
    pub fn connect(endpoint: &Path, timeout: Duration) -> Result<Self> {
        Self::connect_cancellable(endpoint, timeout, &Canceller::new()?)
    }

    /// Like [`Self::connect`], with a canceller that also works during the call.
    pub fn connect_cancellable(
        endpoint: &Path,
        timeout: Duration,
        canceller: &Canceller,
    ) -> Result<Self> {
        Self::connect_as(endpoint, timeout, canceller, &platform::own_identity()?)
    }

    fn connect_as(
        endpoint: &Path,
        timeout: Duration,
        canceller: &Canceller,
        own: &Identity,
    ) -> Result<Self> {
        let deadline = deadline_after(timeout)?;
        canceller.check()?;
        let stream = Stream::connect(endpoint, deadline, &canceller.inner.1)?;
        ensure_same_user(stream.peer_identity(), own)?;
        Ok(Self {
            inner: Arc::new(Inner {
                stream,
                canceller: canceller.clone(),
                incoming: Mutex::new(Vec::new()),
                outgoing: Mutex::new(()),
            }),
        })
    }

    /// Sends `line` and a newline. Any failure after sending may have begun ends
    /// the connection, because the peer may hold half a line.
    pub fn write_line(&self, line: &[u8], timeout: Duration) -> Result<()> {
        if line.len() > MAX_REQUEST_BYTES || line.contains(&b'\n') || line.contains(&b'\r') {
            return Err(ErrorKind::InvalidInput.into());
        }
        let deadline = deadline_after(timeout)?;
        let _turn = lock(&self.inner.outgoing);
        let sent = self
            .send(line, deadline)
            .and_then(|()| self.send(b"\n", deadline));
        if sent.is_err() {
            self.close();
        }
        sent
    }

    /// Returns the next line without its newline. A timeout keeps the bytes
    /// received so far for the next call; a line that is too long ends the
    /// connection.
    pub fn read_line(&self, timeout: Duration) -> Result<Vec<u8>> {
        let deadline = deadline_after(timeout)?;
        let mut incoming = lock(&self.inner.incoming);
        let mut scanned = 0;
        loop {
            let newline = incoming[scanned..].iter().position(|byte| *byte == b'\n');
            scanned = newline.map_or(incoming.len(), |offset| scanned + offset);
            if scanned > MAX_RESPONSE_BYTES {
                *incoming = Vec::new();
                self.close();
                return Err(ErrorKind::InvalidInput.into());
            }
            if newline.is_some() {
                let rest = incoming.split_off(scanned + 1);
                let mut line = std::mem::replace(&mut *incoming, rest);
                line.pop();
                return Ok(line);
            }
            self.check(deadline)?;
            let mut chunk = [0; CHUNK_BYTES];
            let signal = &self.inner.canceller.inner.1;
            let count = self.inner.stream.read(&mut chunk, deadline, signal)?;
            if count == 0 {
                return Err(ErrorKind::Closed.into());
            }
            incoming.extend_from_slice(&chunk[..count]);
        }
    }

    /// Wakes pending reads and writes, which then fail with `Cancelled`.
    pub fn cancel(&self) {
        self.inner.canceller.cancel();
    }

    /// Cancels and disconnects. On Windows the peer sees the end once the last
    /// clone is dropped.
    pub fn close(&self) {
        self.cancel();
        self.inner.stream.shutdown();
    }

    fn send(&self, mut data: &[u8], deadline: Instant) -> Result<()> {
        while !data.is_empty() {
            self.check(deadline)?;
            let signal = &self.inner.canceller.inner.1;
            let count = self.inner.stream.write(data, deadline, signal)?;
            data = &data[count..];
        }
        Ok(())
    }

    fn check(&self, deadline: Instant) -> Result<()> {
        self.inner.canceller.check()?;
        if Instant::now() >= deadline {
            return Err(ErrorKind::Timeout.into());
        }
        Ok(())
    }
}

fn ensure_same_user(peer: Result<Identity>, own: &Identity) -> Result<()> {
    let peer = peer?;
    if peer == *own {
        return Ok(());
    }
    Err(platform::refusal(&peer).into())
}

fn deadline_after(timeout: Duration) -> Result<Instant> {
    Instant::now()
        .checked_add(timeout)
        .ok_or_else(|| ErrorKind::InvalidInput.into())
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}
