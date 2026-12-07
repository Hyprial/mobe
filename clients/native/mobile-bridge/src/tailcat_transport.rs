//! WP5 `mobe-tailcat-mobile` adapter implementing `mobe_client_core::TunnelTransport`.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Formats the 32-byte X25519 master private key as Tailscale `privkey:<64 hex>`
//!   matching `sidecar/mobe-tailcat/mobile/client.go` (`master.UnmarshalText`).
//! - Real C ABI bindings compile behind Cargo feature `native-tailcat` so host
//!   unit tests run without linking mobile Go static archives, while key
//!   formatting and error translation remain compiled and tested unconditionally.
//! - Stream wrapper implements both `mobe_client_core::TunnelStream` and
//!   `std::io::Read + std::io::Write`, closing streams and clients on `Drop`.

use mobe_client_core::TransportError;
use mobe_tailcat_mobile::Error as TailcatError;

#[cfg(feature = "native-tailcat")]
use std::io::{self, Read, Write};
#[cfg(feature = "native-tailcat")]
use std::time::Duration;

#[cfg(feature = "native-tailcat")]
use mobe_client_core::{OpenParams, TunnelClient, TunnelStream, TunnelTransport};
#[cfg(feature = "native-tailcat")]
use mobe_tailcat_mobile::{Config, Connection, ReadOutcome, Stream};

/// Format a 32-byte master private key into `privkey:<64 lowercase hex>` for WP5.
pub fn format_master_private_key(master_private: &[u8; 32]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(8 + 64);
    out.push_str("privkey:");
    for &byte in master_private {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

/// Translate a WP5 `mobe-tailcat-mobile` status code into `mobe_client_core::TransportError`.
pub fn map_tailcat_error(
    error: TailcatError,
    expected_server_public: Option<&str>,
) -> TransportError {
    match error {
        TailcatError::Timeout => TransportError::Timeout,
        TailcatError::Closed | TailcatError::InvalidHandle => TransportError::Closed,
        TailcatError::KeyMismatch => TransportError::KeyMismatch {
            expected: expected_server_public.unwrap_or_default().to_string(),
            actual: None,
        },
        TailcatError::InvalidArgument | TailcatError::BufferTooSmall => {
            TransportError::InvalidArgument(format!("tailcat error: {error:?}"))
        }
        TailcatError::Eof => TransportError::Closed,
        TailcatError::Transport
        | TailcatError::Busy
        | TailcatError::Unsupported
        | TailcatError::Unknown => TransportError::Transport(format!("tailcat error: {error:?}")),
    }
}

/// Production Tailcat transport backed by WP5 `mobe-tailcat-mobile` C ABI.
#[cfg(feature = "native-tailcat")]
#[derive(Debug, Clone)]
pub struct TailcatMobileTransport {
    force_derp: bool,
    default_io_timeout: Duration,
}

#[cfg(feature = "native-tailcat")]
impl Default for TailcatMobileTransport {
    fn default() -> Self {
        Self {
            force_derp: false,
            default_io_timeout: Duration::from_secs(15),
        }
    }
}

#[cfg(feature = "native-tailcat")]
impl TailcatMobileTransport {
    /// Construct a transport with explicit forced-DERP mode and fallback I/O timeout.
    pub fn new(force_derp: bool, default_io_timeout: Duration) -> Self {
        Self {
            force_derp,
            default_io_timeout,
        }
    }
}

/// Active WP5 Tailcat client handle whose `Drop` safely closes the native client.
#[cfg(feature = "native-tailcat")]
pub struct TailcatMobileClient {
    inner: Connection,
    expected_server_public: String,
    default_io_timeout: Duration,
}

#[cfg(feature = "native-tailcat")]
impl Drop for TailcatMobileClient {
    fn drop(&mut self) {
        let _ = self.inner.close();
    }
}

/// Active WP5 Tailcat TCP stream whose `Drop` safely closes the native stream.
#[cfg(feature = "native-tailcat")]
pub struct TailcatMobileStream {
    inner: Stream,
    default_io_timeout: Duration,
}

#[cfg(feature = "native-tailcat")]
impl Drop for TailcatMobileStream {
    fn drop(&mut self) {
        let _ = self.inner.close();
    }
}

#[cfg(feature = "native-tailcat")]
impl TunnelTransport for TailcatMobileTransport {
    type Client = TailcatMobileClient;

    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        let private_text = format_master_private_key(&params.master_private);
        let timeout = Duration::from_millis(params.timeout_ms.max(1));
        let connection = Connection::open(Config {
            address: &params.address,
            client_private: &private_text,
            expected_server_public: &params.expected_server_public,
            force_derp: self.force_derp,
            timeout,
        })
        .map_err(|err| map_tailcat_error(err, Some(&params.expected_server_public)))?;
        if connection.server_public() != params.expected_server_public {
            let actual = connection.server_public().to_string();
            let _ = connection.close();
            return Err(TransportError::KeyMismatch {
                expected: params.expected_server_public.clone(),
                actual: Some(actual),
            });
        }
        Ok(TailcatMobileClient {
            inner: connection,
            expected_server_public: params.expected_server_public.clone(),
            default_io_timeout: self.default_io_timeout,
        })
    }
}

#[cfg(feature = "native-tailcat")]
impl TunnelClient for TailcatMobileClient {
    type Stream = TailcatMobileStream;

    fn dial(&self, port: u16, timeout_ms: u64) -> Result<Self::Stream, TransportError> {
        let timeout = Duration::from_millis(timeout_ms.max(1));
        let stream = self
            .inner
            .dial(port, timeout)
            .map_err(|err| map_tailcat_error(err, Some(&self.expected_server_public)))?;
        Ok(TailcatMobileStream {
            inner: stream,
            default_io_timeout: self.default_io_timeout,
        })
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.inner
            .close()
            .map_err(|err| map_tailcat_error(err, Some(&self.expected_server_public)))
    }
}

#[cfg(feature = "native-tailcat")]
impl TunnelStream for TailcatMobileStream {
    fn read(&mut self, buf: &mut [u8], timeout_ms: u64) -> Result<usize, TransportError> {
        let timeout = Duration::from_millis(timeout_ms.max(1));
        match self
            .inner
            .read(buf, timeout)
            .map_err(|err| map_tailcat_error(err, None))?
        {
            ReadOutcome::Bytes(count) => Ok(count),
            ReadOutcome::Eof => Ok(0),
        }
    }

    fn write(&mut self, buf: &[u8], timeout_ms: u64) -> Result<usize, TransportError> {
        let timeout = Duration::from_millis(timeout_ms.max(1));
        self.inner
            .write(buf, timeout)
            .map_err(|err| map_tailcat_error(err.error, None))
    }

    fn close_write(&mut self) -> Result<(), TransportError> {
        self.inner
            .close_write()
            .map_err(|err| map_tailcat_error(err, None))
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.inner
            .close()
            .map_err(|err| map_tailcat_error(err, None))
    }
}

#[cfg(feature = "native-tailcat")]
impl Read for TailcatMobileStream {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self.inner.read(buf, self.default_io_timeout) {
            Ok(ReadOutcome::Bytes(count)) => Ok(count),
            Ok(ReadOutcome::Eof) => Ok(0),
            Err(TailcatError::Timeout) => Err(io::Error::new(io::ErrorKind::TimedOut, "timeout")),
            Err(TailcatError::Closed | TailcatError::InvalidHandle) => {
                Err(io::Error::new(io::ErrorKind::BrokenPipe, "stream closed"))
            }
            Err(err) => Err(io::Error::other(format!("tailcat read failed: {err:?}"))),
        }
    }
}

#[cfg(feature = "native-tailcat")]
impl Write for TailcatMobileStream {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        match self.inner.write(buf, self.default_io_timeout) {
            Ok(count) => Ok(count),
            Err(err) if err.error == TailcatError::Timeout => {
                Err(io::Error::new(io::ErrorKind::TimedOut, "timeout"))
            }
            Err(err)
                if matches!(
                    err.error,
                    TailcatError::Closed | TailcatError::InvalidHandle
                ) =>
            {
                Err(io::Error::new(io::ErrorKind::BrokenPipe, "stream closed"))
            }
            Err(err) => Err(io::Error::other(format!(
                "tailcat write failed: {:?}",
                err.error
            ))),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}
