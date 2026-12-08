//! Narrow tunnel transport traits decoupling the client core from WP5 C ABI.
//!
//! Mirrors `MobeTailcatOpen`/`Dial`/`Read`/`Write`/`CloseWrite`/`CloseStream`/`CloseClient`
//! with millisecond timeouts and a 16 MiB per-call cap. Secrets in [`OpenParams`]
//! are redacted in [`fmt::Debug`].

use std::fmt;

/// Maximum bytes transferred in a single transport read or write call (16 MiB).
pub const MAX_TRANSPORT_IO_BYTES: usize = 16 * 1024 * 1024;

/// Parameters passed to [`TunnelTransport::open`] to open a Tailcat client.
#[derive(Clone, PartialEq, Eq)]
pub struct OpenParams {
    pub address: String,
    pub master_private: [u8; 32],
    pub expected_server_public: String,
    pub timeout_ms: u64,
}

impl fmt::Debug for OpenParams {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("OpenParams")
            .field("address", &"<redacted>")
            .field("master_private", &"<redacted>")
            .field("expected_server_public", &self.expected_server_public)
            .field("timeout_ms", &self.timeout_ms)
            .finish()
    }
}

/// Transport-layer failures mapped from the tunnel adapter or scripted fake.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TransportError {
    Timeout,
    Closed,
    AuthRejected(String),
    KeyMismatch {
        expected: String,
        actual: Option<String>,
    },
    InvalidArgument(String),
    Transport(String),
}

impl fmt::Display for TransportError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for TransportError {}

/// Entry point opening a Tailcat tunnel client to a target host.
pub trait TunnelTransport {
    type Client: TunnelClient;
    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError>;
}

/// Active tunnel client dialing reliable byte streams.
pub trait TunnelClient {
    type Stream: TunnelStream;
    fn dial(&self, port: u16, timeout_ms: u64) -> Result<Self::Stream, TransportError>;
    fn close(&mut self) -> Result<(), TransportError>;
}

/// Bidirectional byte stream carried over the tunnel.
pub trait TunnelStream {
    fn read(&mut self, buf: &mut [u8], timeout_ms: u64) -> Result<usize, TransportError>;
    fn write(&mut self, buf: &[u8], timeout_ms: u64) -> Result<usize, TransportError>;
    fn close_write(&mut self) -> Result<(), TransportError>;
    fn close(&mut self) -> Result<(), TransportError>;
}
