//! Mobile Tailcat Rust API. The default build is metadata-only and never links
//! a native archive. `native-abi` enables the real C ABI, RAII connection and
//! stream owners, and the independently linked data-plane smoke executable.
#![cfg_attr(not(feature = "native-abi"), forbid(unsafe_code))]
#![deny(unsafe_op_in_unsafe_fn)]

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(i32)]
pub enum Error {
    InvalidArgument = 1,
    InvalidHandle = 2,
    Closed = 3,
    Timeout = 4,
    Eof = 5,
    Transport = 6,
    KeyMismatch = 7,
    Busy = 8,
    Unsupported = 9,
    BufferTooSmall = 10,
    Unknown = 255,
}

impl Error {
    #[cfg(any(feature = "native-abi", test))]
    fn from_code(code: i32) -> Self {
        match code {
            1 => Self::InvalidArgument,
            2 => Self::InvalidHandle,
            3 => Self::Closed,
            4 => Self::Timeout,
            5 => Self::Eof,
            6 => Self::Transport,
            7 => Self::KeyMismatch,
            8 => Self::Busy,
            9 => Self::Unsupported,
            10 => Self::BufferTooSmall,
            _ => Self::Unknown,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ReadOutcome {
    Bytes(usize),
    Eof,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct WriteError {
    pub error: Error,
    pub written: usize,
}

impl From<WriteError> for Error {
    fn from(error: WriteError) -> Self {
        error.error
    }
}

#[cfg(feature = "native-abi")]
mod ffi;

#[cfg(feature = "native-abi")]
pub use ffi::{Config, Connection, Stream};

#[cfg(test)]
mod tests {
    use super::Error;

    #[test]
    fn every_public_status_is_typed() {
        let expected = [
            Error::InvalidArgument,
            Error::InvalidHandle,
            Error::Closed,
            Error::Timeout,
            Error::Eof,
            Error::Transport,
            Error::KeyMismatch,
            Error::Busy,
            Error::Unsupported,
            Error::BufferTooSmall,
        ];
        for (index, error) in expected.into_iter().enumerate() {
            assert_eq!(Error::from_code((index + 1) as i32), error);
        }
        assert_eq!(Error::from_code(0), Error::Unknown);
        assert_eq!(Error::from_code(-1), Error::Unknown);
        assert_eq!(Error::from_code(11), Error::Unknown);
    }
}
