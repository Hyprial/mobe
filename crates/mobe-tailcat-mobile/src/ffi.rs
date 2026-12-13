//! Real C ABI ownership layer. CString and payload copies live only for each
//! synchronous call. Handles are private integers, every unsafe call is bounded
//! by the Go deadline, and Drop is idempotent. A stream retains its client Arc;
//! explicit client close still invalidates all of its streams in the Go table.

use crate::{Error, ReadOutcome, WriteError};
use std::ffi::{c_char, c_int, c_uchar, c_uint, c_ulonglong, CString};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use std::time::Duration;

unsafe extern "C" {
    fn MobeTailcatOpen(
        address: *mut c_char,
        private: *mut c_char,
        expected: *mut c_char,
        force_derp: c_int,
        timeout_ms: c_uint,
        out_client: *mut c_ulonglong,
    ) -> c_int;
    #[cfg(feature = "abi-smoke")]
    fn MobeTailcatDiagnosticPing(client: c_ulonglong, timeout_ms: c_uint) -> c_int;
    #[cfg(feature = "abi-smoke")]
    fn MobeTailcatDiagnosticRecord(path: *mut c_char, stage: *mut c_char) -> c_int;
    fn MobeTailcatServerPublic(
        client: c_ulonglong,
        buffer: *mut c_uchar,
        capacity: usize,
        out_length: *mut usize,
    ) -> c_int;
    fn MobeTailcatDial(
        client: c_ulonglong,
        port: c_uint,
        timeout_ms: c_uint,
        out_stream: *mut c_ulonglong,
    ) -> c_int;
    fn MobeTailcatRead(
        stream: c_ulonglong,
        buffer: *mut c_uchar,
        capacity: usize,
        timeout_ms: c_uint,
        out_read: *mut usize,
    ) -> c_int;
    fn MobeTailcatWrite(
        stream: c_ulonglong,
        data: *mut c_uchar,
        length: usize,
        timeout_ms: c_uint,
        out_written: *mut usize,
    ) -> c_int;
    fn MobeTailcatCloseWrite(stream: c_ulonglong) -> c_int;
    fn MobeTailcatCloseStream(stream: c_ulonglong) -> c_int;
    fn MobeTailcatCloseClient(client: c_ulonglong) -> c_int;
}

#[derive(Clone, Copy)]
pub struct Config<'a> {
    pub address: &'a str,
    pub client_private: &'a str,
    pub expected_server_public: &'a str,
    pub force_derp: bool,
    pub timeout: Duration,
}

struct ConnectionInner {
    handle: c_ulonglong,
    closed: AtomicBool,
    close_lock: Mutex<()>,
}

impl ConnectionInner {
    fn close(&self) -> Result<(), Error> {
        let _guard = self
            .close_lock
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if self.closed.load(Ordering::Acquire) {
            return Ok(());
        }
        let result = status(unsafe { MobeTailcatCloseClient(self.handle) });
        self.closed.store(true, Ordering::Release);
        result
    }
}

impl Drop for ConnectionInner {
    fn drop(&mut self) {
        let _ = self.close();
    }
}

pub struct Connection {
    inner: Arc<ConnectionInner>,
    server_public: String,
}

impl Connection {
    pub fn open(config: Config<'_>) -> Result<Self, Error> {
        let address = CString::new(config.address).map_err(|_| Error::InvalidArgument)?;
        let private = CString::new(config.client_private).map_err(|_| Error::InvalidArgument)?;
        let expected =
            CString::new(config.expected_server_public).map_err(|_| Error::InvalidArgument)?;
        let timeout = milliseconds(config.timeout)?;
        let mut handle = 0;
        let code = unsafe {
            MobeTailcatOpen(
                address.as_ptr() as *mut c_char,
                private.as_ptr() as *mut c_char,
                expected.as_ptr() as *mut c_char,
                c_int::from(config.force_derp),
                timeout,
                &mut handle,
            )
        };
        status(code)?;
        let server_public = match pinned_server_public(handle) {
            Ok(public) => public,
            Err(error) => {
                let _ = unsafe { MobeTailcatCloseClient(handle) };
                return Err(error);
            }
        };
        Ok(Self {
            inner: Arc::new(ConnectionInner {
                handle,
                closed: AtomicBool::new(false),
                close_lock: Mutex::new(()),
            }),
            server_public,
        })
    }

    pub fn server_public(&self) -> &str {
        &self.server_public
    }

    pub fn dial(&self, port: u16, timeout: Duration) -> Result<Stream, Error> {
        if self.inner.closed.load(Ordering::Acquire) || port == 0 {
            return Err(if port == 0 {
                Error::InvalidArgument
            } else {
                Error::Closed
            });
        }
        let mut handle = 0;
        let code = unsafe {
            MobeTailcatDial(
                self.inner.handle,
                c_uint::from(port),
                milliseconds(timeout)?,
                &mut handle,
            )
        };
        status(code)?;
        Ok(Stream {
            _client: Arc::clone(&self.inner),
            handle,
            closed: AtomicBool::new(false),
            close_lock: Mutex::new(()),
        })
    }

    pub fn close(&self) -> Result<(), Error> {
        self.inner.close()
    }

    #[cfg(feature = "abi-smoke")]
    pub fn verify_diagnostic_ping_for_smoke(&self) -> Result<(), Error> {
        status(unsafe { MobeTailcatDiagnosticPing(self.inner.handle, 5_000) })
    }

    #[cfg(feature = "abi-smoke")]
    pub fn diagnostic_record_for_smoke(&self, stage: &str) -> Result<(), Error> {
        let directory = match std::env::var_os("WP5_SMOKE_DIAGNOSTIC_DIR") {
            Some(value) => std::path::PathBuf::from(value),
            None => return Ok(()),
        };
        let path = CString::new(
            directory
                .join(format!("{stage}.jsonl"))
                .to_str()
                .ok_or(Error::InvalidArgument)?,
        )
        .map_err(|_| Error::InvalidArgument)?;
        let stage = CString::new(stage).map_err(|_| Error::InvalidArgument)?;
        status(unsafe {
            MobeTailcatDiagnosticRecord(path.as_ptr() as *mut c_char, stage.as_ptr() as *mut c_char)
        })
    }

    #[cfg(feature = "abi-smoke")]
    pub fn verify_huge_capacity_for_smoke(&self) -> Result<(), Error> {
        let mut buffer = vec![0; self.server_public.len()];
        let mut written = 0;
        status(unsafe {
            MobeTailcatServerPublic(
                self.inner.handle,
                buffer.as_mut_ptr(),
                usize::MAX,
                &mut written,
            )
        })?;
        if written == self.server_public.len() && buffer == self.server_public.as_bytes() {
            Ok(())
        } else {
            Err(Error::Transport)
        }
    }
}

pub struct Stream {
    _client: Arc<ConnectionInner>,
    handle: c_ulonglong,
    closed: AtomicBool,
    close_lock: Mutex<()>,
}

impl Stream {
    pub fn read(&self, buffer: &mut [u8], timeout: Duration) -> Result<ReadOutcome, Error> {
        if self.closed.load(Ordering::Acquire) {
            return Err(Error::Closed);
        }
        if buffer.is_empty() {
            return Err(Error::InvalidArgument);
        }
        let mut count = 0;
        let code = unsafe {
            MobeTailcatRead(
                self.handle,
                buffer.as_mut_ptr(),
                buffer.len(),
                milliseconds(timeout)?,
                &mut count,
            )
        };
        if code == Error::Eof as i32 {
            return Ok(ReadOutcome::Eof);
        }
        status(code)?;
        if count > buffer.len() {
            return Err(Error::Transport);
        }
        Ok(ReadOutcome::Bytes(count))
    }

    pub fn write(&self, data: &[u8], timeout: Duration) -> Result<usize, WriteError> {
        if self.closed.load(Ordering::Acquire) {
            return Err(WriteError {
                error: Error::Closed,
                written: 0,
            });
        }
        if data.is_empty() {
            return Err(WriteError {
                error: Error::InvalidArgument,
                written: 0,
            });
        }
        let timeout = milliseconds(timeout).map_err(|error| WriteError { error, written: 0 })?;
        let mut count = 0;
        let code = unsafe {
            MobeTailcatWrite(
                self.handle,
                data.as_ptr() as *mut c_uchar,
                data.len(),
                timeout,
                &mut count,
            )
        };
        if count > data.len() {
            return Err(WriteError {
                error: Error::Transport,
                written: 0,
            });
        }
        if code == 0 {
            Ok(count)
        } else {
            Err(WriteError {
                error: Error::from_code(code),
                written: count,
            })
        }
    }

    pub fn close_write(&self) -> Result<(), Error> {
        if self.closed.load(Ordering::Acquire) {
            return Err(Error::Closed);
        }
        status(unsafe { MobeTailcatCloseWrite(self.handle) })
    }

    pub fn close(&self) -> Result<(), Error> {
        let _guard = self
            .close_lock
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if self.closed.load(Ordering::Acquire) {
            return Ok(());
        }
        let result = status(unsafe { MobeTailcatCloseStream(self.handle) });
        self.closed.store(true, Ordering::Release);
        result
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        let _ = self.close();
    }
}

fn pinned_server_public(handle: c_ulonglong) -> Result<String, Error> {
    let mut length = 0;
    status(unsafe { MobeTailcatServerPublic(handle, std::ptr::null_mut(), 0, &mut length) })?;
    if length == 0 || length > 4096 {
        return Err(Error::Transport);
    }
    let mut buffer = vec![0; length];
    let mut written = 0;
    status(unsafe {
        MobeTailcatServerPublic(handle, buffer.as_mut_ptr(), buffer.len(), &mut written)
    })?;
    if written != length {
        return Err(Error::Transport);
    }
    String::from_utf8(buffer).map_err(|_| Error::Transport)
}

fn milliseconds(timeout: Duration) -> Result<c_uint, Error> {
    let value = timeout.as_millis();
    if value == 0 || value > 300_000 {
        return Err(Error::InvalidArgument);
    }
    c_uint::try_from(value).map_err(|_| Error::InvalidArgument)
}

fn status(code: c_int) -> Result<(), Error> {
    if code == 0 {
        Ok(())
    } else {
        Err(Error::from_code(code))
    }
}
