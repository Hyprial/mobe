//! AF_UNIX transport: nonblocking sockets and `poll`, with a pipe as the
//! cancellation signal. A full accept queue is retried only on Linux (EAGAIN);
//! macOS answers it with ECONNREFUSED. An interrupted connect starts over on
//! Linux and completes in the background on macOS. The peer's user is the one
//! recorded by the kernel (SO_PEERCRED, LOCAL_PEERCRED), as in `posix.py`.

use crate::{Error, ErrorKind, Result, RETRY_INTERVAL};
use std::io::{self, PipeReader, PipeWriter, Read, Write};
use std::mem::{offset_of, zeroed};
use std::net::Shutdown;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Instant;

pub(crate) type Identity = u32;

pub(crate) struct Signal {
    receiver: PipeReader,
    sender: PipeWriter,
}

impl Signal {
    pub(crate) fn new() -> io::Result<Self> {
        let (receiver, sender) = io::pipe()?;
        Ok(Self { receiver, sender })
    }

    pub(crate) fn raise(&self) {
        let _ = (&self.sender).write_all(b"C");
    }
}

pub(crate) struct Stream {
    socket: UnixStream,
}

impl Stream {
    pub(crate) fn connect(endpoint: &Path, deadline: Instant, signal: &Signal) -> Result<Self> {
        let (address, length) = socket_address(endpoint)?;
        let socket = new_socket().map_err(|error| Error::os(ErrorKind::Io, &error))?;
        loop {
            let pointer = (&raw const address).cast();
            if unsafe { libc::connect(socket.as_raw_fd(), pointer, length) } == 0 {
                return Ok(Self { socket });
            }
            let error = io::Error::last_os_error();
            match error.raw_os_error() {
                Some(libc::EAGAIN) => {
                    let retry = deadline.min(Instant::now() + RETRY_INTERVAL);
                    wait(-1, 0, retry, signal)?;
                    if Instant::now() >= deadline {
                        return Err(Error::os(ErrorKind::Busy, &error));
                    }
                }
                Some(libc::EINTR) if cfg!(target_os = "linux") => {}
                Some(libc::EINPROGRESS | libc::EINTR) => {
                    if !wait(socket.as_raw_fd(), libc::POLLOUT, deadline, signal)? {
                        return Err(ErrorKind::Timeout.into());
                    }
                    return match socket.take_error() {
                        Ok(None) => Ok(Self { socket }),
                        Ok(Some(error)) | Err(error) => {
                            Err(Error::os(ErrorKind::Unreachable, &error))
                        }
                    };
                }
                _ => return Err(Error::os(ErrorKind::Unreachable, &error)),
            }
        }
    }

    pub(crate) fn peer_identity(&self) -> Result<Identity> {
        peer_identity(self.socket.as_raw_fd())
    }

    pub(crate) fn read(
        &self,
        buffer: &mut [u8],
        deadline: Instant,
        signal: &Signal,
    ) -> Result<usize> {
        self.transfer(libc::POLLIN, deadline, signal, || {
            (&self.socket).read(buffer)
        })
    }

    pub(crate) fn write(&self, data: &[u8], deadline: Instant, signal: &Signal) -> Result<usize> {
        #[cfg(target_os = "linux")]
        const FLAGS: libc::c_int = libc::MSG_NOSIGNAL;
        #[cfg(not(target_os = "linux"))]
        const FLAGS: libc::c_int = 0;
        self.transfer(libc::POLLOUT, deadline, signal, || {
            let pointer = data.as_ptr().cast();
            let count = unsafe { libc::send(self.socket.as_raw_fd(), pointer, data.len(), FLAGS) };
            usize::try_from(count).map_err(|_| io::Error::last_os_error())
        })
    }

    pub(crate) fn shutdown(&self) {
        let _ = self.socket.shutdown(Shutdown::Both);
    }

    fn transfer(
        &self,
        events: libc::c_short,
        deadline: Instant,
        signal: &Signal,
        mut attempt: impl FnMut() -> io::Result<usize>,
    ) -> Result<usize> {
        loop {
            let error = match attempt() {
                Ok(count) => return Ok(count),
                Err(error) => error,
            };
            match error.kind() {
                io::ErrorKind::Interrupted => {}
                io::ErrorKind::WouldBlock => {
                    if !wait(self.socket.as_raw_fd(), events, deadline, signal)? {
                        return Err(ErrorKind::Timeout.into());
                    }
                }
                io::ErrorKind::BrokenPipe
                | io::ErrorKind::ConnectionReset
                | io::ErrorKind::NotConnected => return Err(Error::os(ErrorKind::Closed, &error)),
                _ => return Err(Error::os(ErrorKind::Io, &error)),
            }
        }
    }
}

pub(crate) fn own_identity() -> Result<Identity> {
    Ok(unsafe { libc::geteuid() })
}

/// The error for a peer that is not the current user.
pub(crate) fn refusal(_peer: &Identity) -> ErrorKind {
    ErrorKind::NotSameUser
}

#[cfg(target_os = "linux")]
pub(crate) fn peer_identity(fd: RawFd) -> Result<Identity> {
    let (credential, length) =
        socket_option::<libc::ucred>(fd, libc::SOL_SOCKET, libc::SO_PEERCRED)?;
    if length != size_of::<libc::ucred>() {
        return Err(ErrorKind::IdentityUnreadable.into());
    }
    Ok(credential.uid)
}

#[cfg(target_os = "macos")]
pub(crate) fn peer_identity(fd: RawFd) -> Result<Identity> {
    let (credential, length) =
        socket_option::<libc::xucred>(fd, libc::SOL_LOCAL, libc::LOCAL_PEERCRED)?;
    if length < offset_of!(libc::xucred, cr_ngroups) || credential.cr_version != 0 {
        return Err(ErrorKind::IdentityUnreadable.into());
    }
    Ok(credential.cr_uid)
}

fn socket_option<T>(fd: RawFd, level: libc::c_int, name: libc::c_int) -> Result<(T, usize)> {
    let mut value: T = unsafe { zeroed() };
    let mut length = size_of::<T>() as libc::socklen_t;
    let pointer = (&raw mut value).cast();
    if unsafe { libc::getsockopt(fd, level, name, pointer, &mut length) } != 0 {
        let error = io::Error::last_os_error();
        return Err(Error::os(ErrorKind::IdentityUnreadable, &error));
    }
    Ok((value, length as usize))
}

fn socket_address(endpoint: &Path) -> Result<(libc::sockaddr_un, libc::socklen_t)> {
    let path = endpoint.as_os_str().as_bytes();
    let mut address: libc::sockaddr_un = unsafe { zeroed() };
    if path.is_empty() || path.len() >= address.sun_path.len() || path.contains(&0) {
        return Err(ErrorKind::InvalidInput.into());
    }
    for (target, source) in address.sun_path.iter_mut().zip(path) {
        *target = *source as libc::c_char;
    }
    let length = offset_of!(libc::sockaddr_un, sun_path) + path.len() + 1;
    address.sun_family = libc::AF_UNIX as libc::sa_family_t;
    #[cfg(target_os = "macos")]
    {
        address.sun_len = length as u8;
    }
    Ok((address, length as libc::socklen_t))
}

fn new_socket() -> io::Result<UnixStream> {
    #[cfg(target_os = "linux")]
    const KIND: libc::c_int = libc::SOCK_STREAM | libc::SOCK_CLOEXEC;
    #[cfg(not(target_os = "linux"))]
    const KIND: libc::c_int = libc::SOCK_STREAM;
    let fd = unsafe { libc::socket(libc::AF_UNIX, KIND, 0) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let socket = UnixStream::from(unsafe { OwnedFd::from_raw_fd(fd) });
    #[cfg(target_os = "macos")]
    {
        let enabled: libc::c_int = 1;
        let (pointer, length) = ((&raw const enabled).cast(), size_of::<libc::c_int>() as u32);
        let failed = unsafe {
            libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) != 0
                || libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_NOSIGPIPE, pointer, length) != 0
        };
        if failed {
            return Err(io::Error::last_os_error());
        }
    }
    socket.set_nonblocking(true)?;
    Ok(socket)
}

/// Waits for `events` on `fd`, or only for cancellation when `fd` is -1.
/// Returns false at the deadline.
fn wait(fd: RawFd, events: libc::c_short, deadline: Instant, signal: &Signal) -> Result<bool> {
    let entry = |fd, events| libc::pollfd {
        fd,
        events,
        revents: 0,
    };
    let mut entries = [
        entry(signal.receiver.as_raw_fd(), libc::POLLIN),
        entry(fd, events),
    ];
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Ok(false);
        }
        let milliseconds = (remaining.as_millis() + 1).min(i32::MAX as u128) as i32;
        let ready = unsafe { libc::poll(entries.as_mut_ptr(), 2, milliseconds) };
        if ready < 0 {
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::Interrupted {
                return Err(Error::os(ErrorKind::Io, &error));
            }
        } else if entries[0].revents != 0 {
            return Err(ErrorKind::Cancelled.into());
        } else if ready > 0 {
            return Ok(true);
        }
    }
}
