//! WP5 `mobe-tailcat-mobile` adapter implementing `mobe_client_core::TunnelTransport`.
//!
//! Decisions (W4b `feat/tauri-mobile-shell` & W4c `feat/mobile-packaging-verify`, 2026-12-07):
//! - Formats the 32-byte X25519 master private key as Tailscale `privkey:<64 hex>`
//!   matching `sidecar/mobe-tailcat/mobile/client.go` (`master.UnmarshalText`).
//! - `TailcatMobileStream<S: RawTailcatStream>` compiles unconditionally so host
//!   unit tests exercise the real production `TunnelStream::close()` and `Drop`
//!   implementations directly without linking mobile Go static archives; only the
//!   `RawTailcatStream` impl for native `mobe_tailcat_mobile::Stream` and the C ABI
//!   transport/client handles live behind Cargo feature `native-tailcat`.
//! - Both explicit `TunnelStream::close()` and `Drop` share one idempotent
//!   `AtomicBool`-guarded `close_once()` path (`close_write` -> bounded <=80 ms
//!   EOF drain -> `close`) so peer stream slots release promptly without sleeping.

use std::io::{self, Read, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use mobe_client_core::{TransportError, TunnelStream};
use mobe_tailcat_mobile::{Error as TailcatError, ReadOutcome, WriteError};

#[cfg(feature = "native-tailcat")]
use mobe_client_core::{OpenParams, TunnelClient, TunnelTransport};
#[cfg(feature = "native-tailcat")]
use mobe_tailcat_mobile::{Config, Connection, Stream};

const CLOSE_DRAIN_TIMEOUT: Duration = Duration::from_millis(80);
const CLOSE_DRAIN_MAX_READS: usize = 4;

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

/// Internal raw stream seam so `TailcatMobileStream` compiles and tests its
/// production `TunnelStream::close()` and `Drop` wiring on host without linking C ABI.
#[doc(hidden)]
pub trait RawTailcatStream {
    fn read(&self, buf: &mut [u8], timeout: Duration) -> Result<ReadOutcome, TailcatError>;
    fn write(&self, buf: &[u8], timeout: Duration) -> Result<usize, WriteError>;
    fn close_write(&self) -> Result<(), TailcatError>;
    fn close(&self) -> Result<(), TailcatError>;
}

#[cfg(feature = "native-tailcat")]
impl RawTailcatStream for Stream {
    fn read(&self, buf: &mut [u8], timeout: Duration) -> Result<ReadOutcome, TailcatError> {
        Stream::read(self, buf, timeout)
    }

    fn write(&self, buf: &[u8], timeout: Duration) -> Result<usize, WriteError> {
        Stream::write(self, buf, timeout)
    }

    fn close_write(&self) -> Result<(), TailcatError> {
        Stream::close_write(self)
    }

    fn close(&self) -> Result<(), TailcatError> {
        Stream::close(self)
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

/// Active WP5 Tailcat TCP stream whose `close()` and `Drop` share deterministic FIN draining.
#[cfg(feature = "native-tailcat")]
pub struct TailcatMobileStream<S: RawTailcatStream = Stream> {
    inner: S,
    closed: AtomicBool,
    default_io_timeout: Duration,
}

/// Active WP5 Tailcat TCP stream whose `close()` and `Drop` share deterministic FIN draining.
#[cfg(not(feature = "native-tailcat"))]
pub struct TailcatMobileStream<S: RawTailcatStream> {
    inner: S,
    closed: AtomicBool,
    default_io_timeout: Duration,
}

impl<S: RawTailcatStream> TailcatMobileStream<S> {
    #[cfg(any(feature = "native-tailcat", test))]
    fn from_raw(inner: S, default_io_timeout: Duration) -> Self {
        Self {
            inner,
            closed: AtomicBool::new(false),
            default_io_timeout,
        }
    }

    fn close_once(&self) -> Result<(), TransportError> {
        if self.closed.swap(true, Ordering::AcqRel) {
            return Ok(());
        }
        let _ = self.inner.close_write();
        let deadline = Instant::now() + CLOSE_DRAIN_TIMEOUT;
        let mut scratch = [0u8; 64];
        for _ in 0..CLOSE_DRAIN_MAX_READS {
            let Some(rem) = deadline.checked_duration_since(Instant::now()) else {
                break;
            };
            if rem.is_zero() {
                break;
            }
            match self
                .inner
                .read(&mut scratch, rem.max(Duration::from_millis(1)))
            {
                Ok(ReadOutcome::Bytes(1..)) => continue,
                Ok(ReadOutcome::Eof) | Ok(ReadOutcome::Bytes(0)) | Err(_) => break,
            }
        }
        self.inner
            .close()
            .map_err(|err| map_tailcat_error(err, None))
    }
}

impl<S: RawTailcatStream> Drop for TailcatMobileStream<S> {
    fn drop(&mut self) {
        let _ = self.close_once();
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
        Ok(TailcatMobileStream::from_raw(
            stream,
            self.default_io_timeout,
        ))
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.inner
            .close()
            .map_err(|err| map_tailcat_error(err, Some(&self.expected_server_public)))
    }
}

impl<S: RawTailcatStream> TunnelStream for TailcatMobileStream<S> {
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
        self.close_once()
    }
}

impl<S: RawTailcatStream> Read for TailcatMobileStream<S> {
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

impl<S: RawTailcatStream> Write for TailcatMobileStream<S> {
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;
    use std::sync::{Arc, Mutex};

    #[derive(Debug, Clone, PartialEq, Eq)]
    enum Op {
        CloseWrite,
        ReadDrain(Duration),
        Close,
    }

    struct MockRawStream {
        ops: Arc<Mutex<Vec<Op>>>,
        reads: Mutex<VecDeque<Result<ReadOutcome, TailcatError>>>,
    }

    impl MockRawStream {
        fn new_stream(
            reads: Vec<Result<ReadOutcome, TailcatError>>,
        ) -> (TailcatMobileStream<Self>, Arc<Mutex<Vec<Op>>>) {
            let ops = Arc::new(Mutex::new(Vec::new()));
            let raw = Self {
                ops: Arc::clone(&ops),
                reads: Mutex::new(VecDeque::from(reads)),
            };
            (
                TailcatMobileStream::from_raw(raw, Duration::from_secs(15)),
                ops,
            )
        }
    }

    impl RawTailcatStream for MockRawStream {
        fn read(&self, _buf: &mut [u8], timeout: Duration) -> Result<ReadOutcome, TailcatError> {
            self.ops.lock().unwrap().push(Op::ReadDrain(timeout));
            self.reads
                .lock()
                .unwrap()
                .pop_front()
                .unwrap_or(Ok(ReadOutcome::Eof))
        }

        fn write(&self, buf: &[u8], _timeout: Duration) -> Result<usize, WriteError> {
            Ok(buf.len())
        }

        fn close_write(&self) -> Result<(), TailcatError> {
            self.ops.lock().unwrap().push(Op::CloseWrite);
            Ok(())
        }

        fn close(&self) -> Result<(), TailcatError> {
            self.ops.lock().unwrap().push(Op::Close);
            Ok(())
        }
    }

    #[test]
    fn explicit_close_drains_eof_and_drop_is_idempotent() {
        let (mut stream, ops) = MockRawStream::new_stream(vec![Ok(ReadOutcome::Eof)]);
        stream.close().unwrap();
        stream.close().unwrap();
        drop(stream);
        let rec = ops.lock().unwrap();
        assert_eq!(rec.len(), 3);
        assert_eq!(rec[0], Op::CloseWrite);
        assert!(matches!(rec[1], Op::ReadDrain(d) if d <= CLOSE_DRAIN_TIMEOUT));
        assert_eq!(rec[2], Op::Close);
    }

    #[test]
    fn drop_without_explicit_close_runs_close_write_drain_close() {
        let (stream, ops) = MockRawStream::new_stream(vec![Ok(ReadOutcome::Eof)]);
        drop(stream);
        let rec = ops.lock().unwrap();
        assert_eq!(rec.len(), 3);
        assert_eq!(rec[0], Op::CloseWrite);
        assert!(matches!(rec[1], Op::ReadDrain(d) if d <= CLOSE_DRAIN_TIMEOUT));
        assert_eq!(rec[2], Op::Close);
    }

    #[test]
    fn drain_timeout_still_completes_close_within_bound() {
        let (mut stream, ops) = MockRawStream::new_stream(vec![Err(TailcatError::Timeout)]);
        stream.close().unwrap();
        drop(stream);
        let rec = ops.lock().unwrap();
        assert_eq!(rec.len(), 3);
        assert_eq!(rec[0], Op::CloseWrite);
        assert!(matches!(rec[1], Op::ReadDrain(d) if d <= CLOSE_DRAIN_TIMEOUT));
        assert_eq!(rec[2], Op::Close);
    }
}
