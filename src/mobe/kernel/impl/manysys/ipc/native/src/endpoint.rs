use crate::Error;
use serde_json::Value;
use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::path::Path;

const MAX_BYTES: usize = 4096;
const PREFIX: &str = r"\\.\pipe\mobe-";

fn parse(contents: &[u8]) -> Result<String, Error> {
    if contents.len() > MAX_BYTES {
        return Err(Error::InvalidEndpoint);
    }
    let document: Value = serde_json::from_slice(contents).map_err(|_| Error::InvalidEndpoint)?;
    let document = document.as_object().ok_or(Error::InvalidEndpoint)?;
    if document.get("transport").and_then(Value::as_str) != Some("windows-pipe-v1") {
        return Err(Error::InvalidEndpoint);
    }
    let pipe = document
        .get("pipe")
        .and_then(Value::as_str)
        .ok_or(Error::InvalidEndpoint)?;
    let suffix = pipe.strip_prefix(PREFIX).ok_or(Error::InvalidEndpoint)?;
    if suffix.len() != 32
        || !suffix
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
    {
        return Err(Error::InvalidEndpoint);
    }
    Ok(pipe.to_owned())
}

fn open(path: &Path) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_TYPE_DISK, GetFileType, SECURITY_ANONYMOUS,
        };

        options.security_qos_flags(SECURITY_ANONYMOUS);
        let file = options.open(path)?;
        if unsafe { GetFileType(file.as_raw_handle()) } != FILE_TYPE_DISK {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "endpoint is not a disk file",
            ));
        }
        Ok(file)
    }
    #[cfg(not(windows))]
    options.open(path)
}

pub(crate) fn read(path: &Path) -> Result<String, Error> {
    let file = open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "endpoint is not a regular file",
        )
        .into());
    }
    let mut contents = Vec::new();
    file.take((MAX_BYTES + 1) as u64)
        .read_to_end(&mut contents)?;
    parse(&contents)
}

#[cfg(test)]
#[path = "../tests/endpoint.rs"]
mod tests;
