//! Bounded `u32_be` length-prefixed UTF-8 JSON framing over [`TunnelStream`].
//!
//! Enforces WP3 <-> WP4 spec section 2: lengths must lie in `1..=16 MiB`,
//! invalid lengths close the stream immediately without reading body bytes,
//! partial reads loop until complete, sticky frames are buffered cleanly, and
//! `FramedStream::into_inner` hands off trailing bytes when upgrading to SSE.

use std::time::{Duration, Instant};

use crate::transport::{TransportError, TunnelStream, MAX_TRANSPORT_IO_BYTES};
use crate::ClientError;

/// Maximum JSON payload size in a single wire frame (16 MiB).
pub const MAX_FRAME_BYTES: usize = 16 * 1024 * 1024;
/// Maximum serialized byte size of RPC request `params` (1 MiB).
pub const MAX_REQUEST_PARAMS_BYTES: usize = 1024 * 1024;
/// Maximum serialized byte size of RPC response `result` (8 MiB).
pub const MAX_RESPONSE_RESULT_BYTES: usize = 8 * 1024 * 1024;

const READ_CHUNK_BYTES: usize = 64 * 1024;

/// Buffered length-prefixed frame reader/writer owning a [`TunnelStream`].
pub struct FramedStream<S: TunnelStream> {
    stream: S,
    read_buf: Vec<u8>,
}

impl<S: TunnelStream> FramedStream<S> {
    pub fn new(stream: S) -> Self {
        Self {
            stream,
            read_buf: Vec::new(),
        }
    }

    /// Read one complete UTF-8 JSON frame within `timeout_ms`.
    pub fn read_frame(&mut self, timeout_ms: u64) -> Result<String, ClientError> {
        let deadline = Instant::now() + Duration::from_millis(timeout_ms);
        self.fill(4, deadline, false)?;
        let len = u32::from_be_bytes(self.read_buf[..4].try_into().unwrap()) as usize;
        if len == 0 || len > MAX_FRAME_BYTES {
            self.read_buf.clear();
            let _ = self.stream.close();
            return Err(ClientError::FrameInvalidLength(len));
        }
        let total = 4 + len;
        self.fill(total, deadline, true)?;
        let body = self.read_buf[4..total].to_vec();
        self.read_buf.drain(..total);
        String::from_utf8(body).map_err(|_| {
            let _ = self.stream.close();
            ClientError::FrameInvalidUtf8
        })
    }

    /// Write one length-prefixed JSON payload frame within `timeout_ms`.
    pub fn write_frame(&mut self, payload: &[u8], timeout_ms: u64) -> Result<(), ClientError> {
        if payload.is_empty() || payload.len() > MAX_FRAME_BYTES {
            return Err(ClientError::FrameInvalidLength(payload.len()));
        }
        let deadline = Instant::now() + Duration::from_millis(timeout_ms);
        let header = (payload.len() as u32).to_be_bytes();
        if 4 + payload.len() <= MAX_TRANSPORT_IO_BYTES {
            let mut buf = Vec::with_capacity(4 + payload.len());
            buf.extend_from_slice(&header);
            buf.extend_from_slice(payload);
            self.write_all(&buf, deadline)
        } else {
            self.write_all(&header, deadline)?;
            self.write_all(payload, deadline)
        }
    }

    pub fn close_write(&mut self) -> Result<(), TransportError> {
        self.stream.close_write()
    }

    pub fn close(&mut self) -> Result<(), TransportError> {
        self.stream.close()
    }

    pub fn into_inner(self) -> (S, Vec<u8>) {
        (self.stream, self.read_buf)
    }

    fn fill(&mut self, target: usize, deadline: Instant, mid: bool) -> Result<(), ClientError> {
        let mut scratch = vec![0u8; READ_CHUNK_BYTES.min(MAX_TRANSPORT_IO_BYTES)];
        while self.read_buf.len() < target {
            let want = (target - self.read_buf.len()).min(scratch.len());
            match self
                .stream
                .read(&mut scratch[..want], remaining_ms(deadline)?)
            {
                Ok(0) | Err(TransportError::Closed) => {
                    let _ = self.stream.close();
                    return Err(if mid || !self.read_buf.is_empty() {
                        ClientError::FrameTruncated
                    } else {
                        ClientError::FrameClosed
                    });
                }
                Ok(n) => self.read_buf.extend_from_slice(&scratch[..n]),
                Err(err) => {
                    let _ = self.stream.close();
                    return Err(ClientError::Transport(err));
                }
            }
        }
        Ok(())
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), ClientError> {
        let mut off = 0;
        while off < data.len() {
            let end = (off + MAX_TRANSPORT_IO_BYTES).min(data.len());
            match self.stream.write(&data[off..end], remaining_ms(deadline)?) {
                Ok(0) => {
                    let _ = self.stream.close();
                    return Err(ClientError::FrameClosed);
                }
                Ok(n) => off += n,
                Err(err) => {
                    let _ = self.stream.close();
                    return Err(ClientError::Transport(err));
                }
            }
        }
        Ok(())
    }
}

fn remaining_ms(deadline: Instant) -> Result<u64, ClientError> {
    let now = Instant::now();
    if now >= deadline {
        return Err(ClientError::Transport(TransportError::Timeout));
    }
    Ok(
        u64::try_from(deadline.saturating_duration_since(now).as_millis())
            .unwrap_or(u64::MAX)
            .max(1),
    )
}
