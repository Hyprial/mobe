// The descriptor owners outlive every borrowed poll/read/credential call.
// A cancelled token leaves the wake socket readable without consuming data.

use crate::{Budget, Error, admit};
use socket2::{Domain, SockAddr, Socket, Type};
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::os::fd::{AsRawFd, OwnedFd, RawFd};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::{Duration, Instant};

pub(crate) struct CancelSignal {
    receive: UnixStream,
    signal: UnixStream,
}

impl CancelSignal {
    pub(crate) fn new() -> io::Result<Self> {
        let (receive, signal) = UnixStream::pair()?;
        Ok(Self { receive, signal })
    }

    pub(crate) fn notify(&self) -> io::Result<()> {
        self.signal.shutdown(Shutdown::Write)
    }

    pub(crate) fn wait(&self, duration: Duration) -> io::Result<()> {
        poll_retry(
            &mut [pollfd(self.receive.as_raw_fd(), libc::POLLIN)],
            duration,
        )
    }
}

fn pollfd(fd: RawFd, interest: libc::c_short) -> libc::pollfd {
    let mut entry: libc::pollfd = unsafe { std::mem::zeroed() };
    entry.fd = fd;
    entry.events = interest;
    entry
}

fn poll_retry(entries: &mut [libc::pollfd], duration: Duration) -> io::Result<()> {
    let deadline = Instant::now() + duration;
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        let timeout = remaining
            .as_nanos()
            .div_ceil(1_000_000)
            .min(i32::MAX as u128) as i32;
        let result =
            unsafe { libc::poll(entries.as_mut_ptr(), entries.len() as libc::nfds_t, timeout) };
        if result >= 0 {
            return Ok(());
        }
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::Interrupted {
            return Err(error);
        }
        if Instant::now() >= deadline {
            return Ok(());
        }
    }
}

fn wait(fd: RawFd, interest: libc::c_short, budget: Budget<'_>) -> Result<(), Error> {
    let mut entries = [
        pollfd(fd, interest),
        pollfd(budget.cancel.0.signal.receive.as_raw_fd(), libc::POLLIN),
    ];
    loop {
        poll_retry(
            &mut entries,
            budget.remaining()?.min(Duration::from_secs(3600)),
        )?;
        budget.check()?;
        if entries[0].revents & libc::POLLNVAL != 0 {
            return Err(io::Error::from_raw_os_error(libc::EBADF).into());
        }
        if entries[0].revents != 0 {
            return Ok(());
        }
    }
}

#[derive(Debug)]
pub(crate) struct Stream(pub(crate) UnixStream);

pub(crate) fn connect(path: &Path, budget: Budget<'_>) -> Result<Stream, Error> {
    let address = SockAddr::unix(path)?;
    loop {
        budget.check()?;
        let socket = Socket::new(Domain::UNIX, Type::STREAM, None)?;
        socket.set_nonblocking(true)?;
        match socket.connect(&address) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                drop(socket);
                budget.retry()?;
                continue;
            }
            Err(error) if error.raw_os_error() == Some(libc::EINPROGRESS) => {
                wait(socket.as_raw_fd(), libc::POLLOUT, budget)?;
                if let Some(error) = socket.take_error()? {
                    return Err(error.into());
                }
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error.into()),
        }
        budget.check()?;
        let fd: OwnedFd = socket.into();
        let stream = Stream(UnixStream::from(fd));
        return admit(stream, |stream| same_user(stream, effective_uid()));
    }
}

pub(crate) fn effective_uid() -> libc::uid_t {
    unsafe { libc::geteuid() }
}

pub(crate) fn same_user(stream: &Stream, expected: libc::uid_t) -> io::Result<bool> {
    let peer = peer_uid(stream.0.as_raw_fd())?;
    if peer == libc::uid_t::MAX {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "missing peer uid",
        ));
    }
    Ok(peer == expected)
}

#[cfg(target_os = "linux")]
fn peer_uid(fd: RawFd) -> io::Result<libc::uid_t> {
    let mut credential = std::mem::MaybeUninit::<libc::ucred>::uninit();
    let mut len = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(
            fd,
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            credential.as_mut_ptr().cast(),
            &mut len,
        )
    };
    if result != 0 {
        return Err(io::Error::last_os_error());
    }
    if len as usize != std::mem::size_of::<libc::ucred>() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid peer credential length",
        ));
    }
    Ok(unsafe { credential.assume_init() }.uid)
}

#[cfg(target_os = "macos")]
fn peer_uid(fd: RawFd) -> io::Result<libc::uid_t> {
    let mut uid = 0;
    let mut gid = 0;
    if unsafe { libc::getpeereid(fd, &mut uid, &mut gid) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(uid)
}

impl Stream {
    pub(crate) fn read(&self, buffer: &mut [u8], budget: Budget<'_>) -> Result<usize, Error> {
        self.transfer(libc::POLLIN, budget, |mut stream| stream.read(buffer))
    }

    pub(crate) fn write(&self, buffer: &[u8], budget: Budget<'_>) -> Result<usize, (Error, bool)> {
        self.transfer(libc::POLLOUT, budget, |mut stream| stream.write(buffer))
            .map_err(|error| (error, false))
    }

    fn transfer(
        &self,
        interest: libc::c_short,
        budget: Budget<'_>,
        mut operation: impl FnMut(&UnixStream) -> io::Result<usize>,
    ) -> Result<usize, Error> {
        loop {
            budget.check()?;
            match operation(&self.0) {
                Ok(count) => return Ok(count),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    wait(self.0.as_raw_fd(), interest, budget)?;
                }
                Err(error) => return Err(error.into()),
            }
        }
    }
}
