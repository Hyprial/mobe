//! Named-pipe transport matching `windows_pipe.py`: the endpoint file names the
//! pipe, and the pipe is opened with anonymous impersonation so that the server
//! cannot act as this user. The peer is judged by the owner SID of the connected
//! pipe object, which must be the current user; the Administrators group is
//! refused under its own error. Every overlapped operation is settled before its
//! buffers go away.

use crate::{Error, ErrorKind, Result, RETRY_INTERVAL};
use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use std::time::Instant;
use windows_sys::core::BOOL;
use windows_sys::Win32::Foundation::{
    LocalFree, ERROR_BROKEN_PIPE, ERROR_HANDLE_EOF, ERROR_IO_PENDING, ERROR_NO_DATA,
    ERROR_OPERATION_ABORTED, ERROR_PIPE_BUSY, ERROR_PIPE_NOT_CONNECTED, HANDLE, WAIT_OBJECT_0,
    WAIT_TIMEOUT,
};
use windows_sys::Win32::Security::Authorization::{GetSecurityInfo, SE_KERNEL_OBJECT};
use windows_sys::Win32::Security::{
    GetLengthSid, GetTokenInformation, IsValidSid, IsWellKnownSid, TokenUser,
    WinBuiltinAdministratorsSid, OWNER_SECURITY_INFORMATION, PSID, TOKEN_QUERY, TOKEN_USER,
};
use windows_sys::Win32::Storage::FileSystem::{
    ReadFile, WriteFile, FILE_FLAG_OVERLAPPED, SECURITY_ANONYMOUS,
};
use windows_sys::Win32::System::Threading::{
    CreateEventW, GetCurrentProcess, OpenProcessToken, SetEvent, WaitForMultipleObjects,
    WaitForSingleObject,
};
use windows_sys::Win32::System::IO::{CancelIoEx, GetOverlappedResult, OVERLAPPED};

/// The bytes of a SID; equal SIDs have equal bytes.
pub(crate) type Identity = Vec<u8>;

pub(crate) struct Signal {
    event: OwnedHandle,
}

impl Signal {
    pub(crate) fn new() -> io::Result<Self> {
        let event = unsafe { CreateEventW(null(), 1, 0, null()) };
        if event.is_null() {
            return Err(io::Error::last_os_error());
        }
        let event = unsafe { OwnedHandle::from_raw_handle(event) };
        Ok(Self { event })
    }

    pub(crate) fn raise(&self) {
        unsafe { SetEvent(self.event.as_raw_handle()) };
    }
}

pub(crate) struct Stream {
    pipe: OwnedHandle,
}

impl Stream {
    pub(crate) fn connect(endpoint: &Path, deadline: Instant, signal: &Signal) -> Result<Self> {
        let mut hint = String::new();
        File::open(endpoint)
            .map_err(|error| Error::os(ErrorKind::Unreachable, &error))?
            .take(4097)
            .read_to_string(&mut hint)
            .map_err(|error| Error::os(ErrorKind::InvalidInput, &error))?;
        let name = pipe_name(&hint).ok_or(ErrorKind::InvalidInput)?;
        loop {
            let opened = OpenOptions::new()
                .read(true)
                .write(true)
                .share_mode(0)
                .custom_flags(FILE_FLAG_OVERLAPPED)
                .security_qos_flags(SECURITY_ANONYMOUS)
                .open(&name);
            let error = match opened {
                Ok(file) => return Ok(Self { pipe: file.into() }),
                Err(error) => error,
            };
            if error.raw_os_error() != Some(ERROR_PIPE_BUSY as i32) {
                return Err(Error::os(ErrorKind::Unreachable, &error));
            }
            let retry = milliseconds_until(deadline.min(Instant::now() + RETRY_INTERVAL));
            if unsafe { WaitForSingleObject(signal.event.as_raw_handle(), retry) } == WAIT_OBJECT_0
            {
                return Err(ErrorKind::Cancelled.into());
            }
            if Instant::now() >= deadline {
                return Err(Error::os(ErrorKind::Busy, &error));
            }
        }
    }

    pub(crate) fn peer_identity(&self) -> Result<Identity> {
        peer_identity(self.pipe.as_raw_handle())
    }

    pub(crate) fn read(
        &self,
        buffer: &mut [u8],
        deadline: Instant,
        signal: &Signal,
    ) -> Result<usize> {
        let (pointer, length) = (buffer.as_mut_ptr(), buffer.len() as u32);
        self.transfer(deadline, signal, |pipe, operation| unsafe {
            ReadFile(pipe, pointer, length, null_mut(), operation)
        })
    }

    pub(crate) fn write(&self, data: &[u8], deadline: Instant, signal: &Signal) -> Result<usize> {
        let (pointer, length) = (data.as_ptr(), data.len() as u32);
        self.transfer(deadline, signal, |pipe, operation| unsafe {
            WriteFile(pipe, pointer, length, null_mut(), operation)
        })
    }

    pub(crate) fn shutdown(&self) {}

    /// Runs one overlapped operation. The kernel owns the buffer and `operation`
    /// until `GetOverlappedResult` returns, so every path after a successful
    /// start goes through it. Bytes that moved before an interruption count.
    fn transfer(
        &self,
        deadline: Instant,
        signal: &Signal,
        start: impl FnOnce(HANDLE, *mut OVERLAPPED) -> BOOL,
    ) -> Result<usize> {
        let pipe = self.pipe.as_raw_handle();
        let done = Signal::new().map_err(|error| Error::os(ErrorKind::Io, &error))?;
        let mut operation = OVERLAPPED {
            hEvent: done.event.as_raw_handle(),
            ..Default::default()
        };
        let operation = &raw mut operation;
        if start(pipe, operation) == 0 {
            let error = io::Error::last_os_error();
            if error.raw_os_error() != Some(ERROR_IO_PENDING as i32) {
                return Err(stream_error(&error));
            }
        }
        let events = [done.event.as_raw_handle(), signal.event.as_raw_handle()];
        let remaining = milliseconds_until(deadline);
        let interrupted = match unsafe { WaitForMultipleObjects(2, events.as_ptr(), 0, remaining) }
        {
            WAIT_OBJECT_0 => None,
            WAIT_TIMEOUT => Some(ErrorKind::Timeout),
            state if state == WAIT_OBJECT_0 + 1 => Some(ErrorKind::Cancelled),
            _ => Some(ErrorKind::Io),
        };
        if interrupted.is_some() {
            unsafe { CancelIoEx(pipe, operation) };
        }
        let mut count = 0;
        if unsafe { GetOverlappedResult(pipe, operation, &mut count, 1) } != 0 {
            return Ok(count as usize);
        }
        let error = io::Error::last_os_error();
        match interrupted {
            Some(kind) if error.raw_os_error() == Some(ERROR_OPERATION_ABORTED as i32) => {
                Err(Error::os(kind, &error))
            }
            _ => Err(stream_error(&error)),
        }
    }
}

pub(crate) fn own_identity() -> Result<Identity> {
    let unreadable = || Error::os(ErrorKind::IdentityUnreadable, &io::Error::last_os_error());
    let mut token = null_mut();
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
        return Err(unreadable());
    }
    let token = unsafe { OwnedHandle::from_raw_handle(token) };
    let mut user = [0_usize; 32];
    let mut length = size_of_val(&user) as u32;
    let pointer = user.as_mut_ptr().cast();
    let read = unsafe {
        GetTokenInformation(
            token.as_raw_handle(),
            TokenUser,
            pointer,
            length,
            &mut length,
        )
    };
    if read == 0 || (length as usize) < size_of::<TOKEN_USER>() {
        return Err(unreadable());
    }
    unsafe { sid_bytes((*pointer.cast::<TOKEN_USER>()).User.Sid) }
}

/// The error for a peer that is not the current user.
pub(crate) fn refusal(peer: &Identity) -> ErrorKind {
    let sid = peer.as_ptr().cast_mut().cast();
    if unsafe { IsWellKnownSid(sid, WinBuiltinAdministratorsSid) } != 0 {
        return ErrorKind::OwnedByAdministrators;
    }
    ErrorKind::NotSameUser
}

pub(crate) fn peer_identity(pipe: HANDLE) -> Result<Identity> {
    let mut owner = null_mut();
    let mut descriptor = null_mut();
    let status = unsafe {
        GetSecurityInfo(
            pipe,
            SE_KERNEL_OBJECT,
            OWNER_SECURITY_INFORMATION,
            &mut owner,
            null_mut(),
            null_mut(),
            null_mut(),
            &mut descriptor,
        )
    };
    if status != 0 {
        let error = io::Error::from_raw_os_error(status as i32);
        return Err(Error::os(ErrorKind::IdentityUnreadable, &error));
    }
    let identity = unsafe { sid_bytes(owner) };
    unsafe { LocalFree(descriptor) };
    identity
}

/// # Safety
/// `sid` must be null or point to a readable SID.
unsafe fn sid_bytes(sid: PSID) -> Result<Identity> {
    if sid.is_null() || IsValidSid(sid) == 0 {
        return Err(ErrorKind::IdentityUnreadable.into());
    }
    Ok(std::slice::from_raw_parts(sid.cast(), GetLengthSid(sid) as usize).to_vec())
}

/// Accepts only the exact document `windows_pipe.py` writes, so that a changed
/// file cannot point the client at another path or machine.
pub(crate) fn pipe_name(hint: &str) -> Option<String> {
    let nonce = hint
        .strip_prefix(r#"{"transport": "windows-pipe-v1", "pipe": "\\\\.\\pipe\\mobe-"#)?
        .strip_suffix("\"}")?;
    let valid = nonce.len() == 32
        && nonce
            .bytes()
            .all(|byte| b"0123456789abcdef".contains(&byte));
    valid.then(|| format!(r"\\.\pipe\mobe-{nonce}"))
}

fn milliseconds_until(deadline: Instant) -> u32 {
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return 0;
    }
    (remaining.as_millis() + 1).min(u128::from(u32::MAX - 1)) as u32
}

fn stream_error(error: &io::Error) -> Error {
    let kind = match error.raw_os_error().map(|code| code as u32) {
        Some(ERROR_BROKEN_PIPE | ERROR_NO_DATA | ERROR_PIPE_NOT_CONNECTED | ERROR_HANDLE_EOF) => {
            ErrorKind::Closed
        }
        _ => ErrorKind::Io,
    };
    Error::os(kind, error)
}
