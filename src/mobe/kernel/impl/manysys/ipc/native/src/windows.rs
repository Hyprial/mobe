// Pipe ownership is queried through the already connected handle, not the
// endpoint file, the pipe name, or a PID lookup. A pipe name's security
// descriptor can be shared across instances; verify owner-only instance
// creation and ACL mutation before trusting the owner as the peer identity.
// Pending I/O owns its buffer, manual-reset event and OVERLAPPED until the
// kernel reports completion, including after a cancellation request.

use crate::{Budget, Error, admit, endpoint};
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use std::time::Duration;
use windows_sys::Win32::Foundation::{
    ERROR_BROKEN_PIPE, ERROR_HANDLE_EOF, ERROR_IO_INCOMPLETE, ERROR_IO_PENDING, ERROR_NO_DATA,
    ERROR_OPERATION_ABORTED, ERROR_PIPE_BUSY, ERROR_PIPE_NOT_CONNECTED, GENERIC_ALL, GENERIC_WRITE,
    HANDLE, INVALID_HANDLE_VALUE, LocalFree, WAIT_FAILED, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::Security::Authorization::{GetSecurityInfo, SE_KERNEL_OBJECT};
use windows_sys::Win32::Security::{
    ACCESS_ALLOWED_ACE, ACE_HEADER, ACL, DACL_SECURITY_INFORMATION, EqualSid, GetAce,
    GetTokenInformation, IsValidAcl, IsValidSid, OWNER_SECURITY_INFORMATION, PSID, TOKEN_QUERY,
    TOKEN_USER, TokenUser,
};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, FILE_CREATE_PIPE_INSTANCE, FILE_FLAG_OVERLAPPED, FILE_GENERIC_READ,
    FILE_WRITE_DATA, OPEN_EXISTING, ReadFile, SECURITY_ANONYMOUS, SECURITY_SQOS_PRESENT, WRITE_DAC,
    WRITE_OWNER, WriteFile,
};
use windows_sys::Win32::System::IO::{CancelIoEx, GetOverlappedResult, OVERLAPPED};
use windows_sys::Win32::System::SystemServices::{ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE};
use windows_sys::Win32::System::Threading::{
    CreateEventW, GetCurrentProcess, OpenProcessToken, SetEvent, WaitForMultipleObjects,
    WaitForSingleObject,
};

const WRITE_CHUNK: usize = 4096;

pub(crate) struct CancelSignal(OwnedHandle);

impl CancelSignal {
    pub(crate) fn new() -> io::Result<Self> {
        event().map(Self)
    }

    pub(crate) fn notify(&self) -> io::Result<()> {
        if unsafe { SetEvent(self.0.as_raw_handle()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    pub(crate) fn wait(&self, duration: Duration) -> io::Result<()> {
        match unsafe { WaitForSingleObject(self.0.as_raw_handle(), millis(duration)) } {
            WAIT_TIMEOUT | WAIT_OBJECT_0 => Ok(()),
            WAIT_FAILED => Err(io::Error::last_os_error()),
            _ => Err(io::Error::other("unexpected local IPC wait result")),
        }
    }
}

fn millis(duration: Duration) -> u32 {
    duration
        .as_nanos()
        .div_ceil(1_000_000)
        .min(u128::from(u32::MAX - 1)) as u32
}

fn event() -> io::Result<OwnedHandle> {
    own(unsafe { CreateEventW(null(), 1, 0, null()) })
}

fn own(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        Err(io::Error::last_os_error())
    } else {
        Ok(unsafe { OwnedHandle::from_raw_handle(handle) })
    }
}

#[derive(Debug)]
pub(crate) struct Stream(pub(crate) OwnedHandle);

pub(crate) fn connect(path: &Path, budget: Budget<'_>) -> Result<Stream, Error> {
    let name = endpoint::read(path)?;
    budget.check()?;
    let expected = process_sid().map_err(Error::IdentityUnknown)?;
    loop {
        budget.check()?;
        match open_pipe(&name, FILE_GENERIC_READ | FILE_WRITE_DATA) {
            Ok(stream) => {
                budget.check()?;
                return admit(stream, |stream| unsafe {
                    same_user(stream, expected.as_ptr())
                });
            }
            Err(error) if error.raw_os_error() == Some(ERROR_PIPE_BUSY as i32) => budget.retry()?,
            Err(error) => return Err(error.into()),
        }
    }
}

pub(crate) fn open_pipe(name: &str, access: u32) -> io::Result<Stream> {
    let name: Vec<u16> = name.encode_utf16().chain([0]).collect();
    let handle = unsafe {
        CreateFileW(
            name.as_ptr(),
            access,
            0,
            null(),
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS,
            null_mut(),
        )
    };
    own(handle).map(Stream)
}

pub(crate) struct TokenSid(Vec<usize>);

impl TokenSid {
    pub(crate) fn as_ptr(&self) -> PSID {
        unsafe { (*self.0.as_ptr().cast::<TOKEN_USER>()).User.Sid }
    }
}

pub(crate) fn process_sid() -> io::Result<TokenSid> {
    let mut token = null_mut();
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let token = own(token)?;
    let mut buffer = vec![0usize; 32];
    let mut used = 0;
    if unsafe {
        GetTokenInformation(
            token.as_raw_handle(),
            TokenUser,
            buffer.as_mut_ptr().cast(),
            std::mem::size_of_val(buffer.as_slice()) as u32,
            &mut used,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    let sid = TokenSid(buffer);
    if (used as usize) < std::mem::size_of::<TOKEN_USER>() || !valid_sid(sid.as_ptr()) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "missing process user SID",
        ));
    }
    Ok(sid)
}

struct Descriptor(HANDLE);

impl Drop for Descriptor {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe { LocalFree(self.0) };
        }
    }
}

fn valid_sid(sid: PSID) -> bool {
    !sid.is_null() && unsafe { IsValidSid(sid) } != 0
}

#[doc = "`expected` must point to a valid SID that lives throughout the call."]
pub(crate) unsafe fn same_user(stream: &Stream, expected: PSID) -> io::Result<bool> {
    let mut owner = null_mut();
    let mut dacl = null_mut();
    let mut descriptor = Descriptor(null_mut());
    let status = unsafe {
        GetSecurityInfo(
            stream.0.as_raw_handle(),
            SE_KERNEL_OBJECT,
            OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &mut owner,
            null_mut(),
            &mut dacl,
            null_mut(),
            &mut descriptor.0,
        )
    };
    if status != 0 {
        return Err(io::Error::from_raw_os_error(status as i32));
    }
    if descriptor.0.is_null() || !valid_sid(owner) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "missing pipe owner SID",
        ));
    }
    if unsafe { EqualSid(owner, expected) } == 0 {
        return Ok(false);
    }
    if !unsafe { owner_controls_instances(dacl, owner) } {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "pipe instance ownership is not exclusive",
        ));
    }
    Ok(true)
}

unsafe fn owner_controls_instances(dacl: *const ACL, owner: PSID) -> bool {
    if dacl.is_null() || unsafe { IsValidAcl(dacl) } == 0 {
        return false;
    }
    let sensitive =
        FILE_CREATE_PIPE_INSTANCE | GENERIC_ALL | GENERIC_WRITE | WRITE_DAC | WRITE_OWNER;
    for index in 0..u32::from(unsafe { (*dacl).AceCount }) {
        let mut ace = null_mut();
        if unsafe { GetAce(dacl, index, &mut ace) } == 0 || ace.is_null() {
            return false;
        }
        let header = unsafe { *ace.cast::<ACE_HEADER>() };
        match u32::from(header.AceType) {
            ACCESS_DENIED_ACE_TYPE => continue,
            ACCESS_ALLOWED_ACE_TYPE => {
                let sid_offset = std::mem::offset_of!(ACCESS_ALLOWED_ACE, SidStart);
                let size = usize::from(header.AceSize);
                if size < sid_offset + 8 {
                    return false;
                }
                let mask = unsafe { (*ace.cast::<ACCESS_ALLOWED_ACE>()).Mask };
                if mask & sensitive == 0 {
                    continue;
                }
                let sid = unsafe { ace.cast::<u8>().add(sid_offset) };
                let sub_authorities = usize::from(unsafe { *sid.add(1) });
                if size < sid_offset + 8 + 4 * sub_authorities
                    || !valid_sid(sid.cast())
                    || unsafe { EqualSid(sid.cast(), owner) } == 0
                {
                    return false;
                }
            }
            _ => return false,
        }
    }
    true
}

fn wait_for_io(event: HANDLE, budget: Budget<'_>) -> Result<(), Error> {
    let handles = [event, budget.cancel.0.signal.0.as_raw_handle()];
    loop {
        match unsafe { WaitForMultipleObjects(2, handles.as_ptr(), 0, millis(budget.remaining()?)) }
        {
            WAIT_OBJECT_0 => return Ok(()),
            result if result == WAIT_OBJECT_0 + 1 => return Err(Error::Cancelled),
            WAIT_TIMEOUT => continue,
            WAIT_FAILED => return Err(io::Error::last_os_error().into()),
            _ => return Err(io::Error::other("unexpected local IPC I/O wait result").into()),
        }
    }
}

fn complete(handle: HANDLE, operation: *const OVERLAPPED) -> io::Result<usize> {
    loop {
        let mut count = 0;
        if unsafe { GetOverlappedResult(handle, operation, &mut count, 1) } != 0 {
            return Ok(count as usize);
        }
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(ERROR_IO_INCOMPLETE as i32) {
            return Err(error);
        }
        std::thread::yield_now();
    }
}

fn pipe_error(error: io::Error) -> Error {
    match error.raw_os_error().map(|code| code as u32) {
        Some(ERROR_BROKEN_PIPE | ERROR_HANDLE_EOF | ERROR_NO_DATA | ERROR_PIPE_NOT_CONNECTED) => {
            Error::Disconnected
        }
        _ => error.into(),
    }
}

impl Stream {
    pub(crate) fn read(&self, buffer: &mut [u8], budget: Budget<'_>) -> Result<usize, Error> {
        let length = buffer.len().min(64 * 1024) as u32;
        self.transfer(budget, |handle, operation| unsafe {
            ReadFile(handle, buffer.as_mut_ptr(), length, null_mut(), operation)
        })
        .map_err(|(error, _)| error)
    }

    pub(crate) fn write(&self, buffer: &[u8], budget: Budget<'_>) -> Result<usize, (Error, bool)> {
        let length = buffer.len().min(WRITE_CHUNK) as u32;
        self.transfer(budget, |handle, operation| unsafe {
            WriteFile(handle, buffer.as_ptr(), length, null_mut(), operation)
        })
    }

    fn transfer(
        &self,
        budget: Budget<'_>,
        issue: impl FnOnce(HANDLE, *mut OVERLAPPED) -> i32,
    ) -> Result<usize, (Error, bool)> {
        budget.check().map_err(|error| (error, false))?;
        let event = event().map_err(|error| (error.into(), false))?;
        let mut operation = OVERLAPPED {
            hEvent: event.as_raw_handle(),
            ..Default::default()
        };
        let operation = &raw mut operation;
        let handle = self.0.as_raw_handle();
        budget.check().map_err(|error| (error, false))?;
        if issue(handle, operation) != 0 {
            return complete(handle, operation).map_err(|error| (pipe_error(error), true));
        }
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(ERROR_IO_PENDING as i32) {
            return Err((pipe_error(error), false));
        }
        let stop = wait_for_io(event.as_raw_handle(), budget).err();
        if stop.is_some() {
            unsafe { CancelIoEx(handle, operation) };
        }
        match complete(handle, operation) {
            Ok(count) => Ok(count),
            Err(error) if error.raw_os_error() == Some(ERROR_OPERATION_ABORTED as i32) => {
                Err((stop.unwrap_or_else(|| pipe_error(error)), true))
            }
            Err(error) => Err((pipe_error(error), true)),
        }
    }
}
