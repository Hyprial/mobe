//! Validate pending-update data and bind cleanup to the exact filesystem objects
//! that took part in a swap. The cleanup record never supplies a path to delete.

use super::{Build, Operations, Paths, Reason};
use serde::{Deserialize, Serialize};
use std::ffi::{CStr, CString, OsStr, OsString};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

const NOTE: &str = ".mobe.app.swapped.json";
const PREVIOUS_NOTE: &str = ".mobe.app.swapped.previous.json";
const LIMIT: u64 = 4096;

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub(super) struct Pending {
    schema: u8,
    version: String,
    source_commit: String,
    track: String,
    dmg_sha256: String,
}

impl Pending {
    pub(super) fn read(path: &Path) -> Option<Self> {
        let pending: Self = read_json(path, LIMIT)?;
        (pending.schema == 1 && lowercase_hex(&pending.dmg_sha256, 64) && pending.build().valid())
            .then_some(pending)
    }

    pub(super) fn build(&self) -> Build {
        Build {
            version: self.version.clone(),
            source_commit: self.source_commit.clone(),
            track: self.track.clone(),
        }
    }
}

pub(super) fn lowercase_hex(text: &str, len: usize) -> bool {
    text.len() == len
        && text
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn open_file(path: &Path) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW_ANY | libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("not a regular file"));
    }
    Ok(file)
}

pub(super) fn is_bounded_file(path: &Path, limit: u64) -> bool {
    open_file(path)
        .and_then(|file| file.metadata())
        .is_ok_and(|metadata| metadata.len() <= limit)
}

/// The bytes of a regular file of at most `limit` bytes, opened without
/// following a link. `None` for anything else.
pub(super) fn read_bounded(path: &Path, limit: u64) -> Option<Vec<u8>> {
    let mut data = Vec::new();
    open_file(path)
        .ok()?
        .take(limit + 1)
        .read_to_end(&mut data)
        .ok()?;
    (data.len() as u64 <= limit).then_some(data)
}

fn read_json<T: serde::de::DeserializeOwned>(path: &Path, limit: u64) -> Option<T> {
    serde_json::from_slice(&read_bounded(path, limit)?).ok()
}

/// Rename without ever replacing what is at `to`: when something is already
/// there, even an empty directory, the call fails and nothing moves.
pub(super) fn move_exclusive(from: &Path, to: &Path) -> io::Result<()> {
    let from = CString::new(from.as_os_str().as_bytes())?;
    let to = CString::new(to.as_os_str().as_bytes())?;
    if unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_EXCL) } == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

/// A new private directory directly inside `parent`, with a name nobody has
/// used: `prefix` followed by six letters or digits chosen by `mkdtemp`.
pub(super) fn make_private_dir(parent: &Path, prefix: &str) -> io::Result<PathBuf> {
    let template = parent.join(format!("{prefix}XXXXXX"));
    let mut bytes = CString::new(template.as_os_str().as_bytes())?.into_bytes_with_nul();
    let ptr = unsafe { libc::mkdtemp(bytes.as_mut_ptr().cast()) };
    if ptr.is_null() {
        return Err(io::Error::last_os_error());
    }
    Ok(PathBuf::from(OsString::from_vec(
        unsafe { CStr::from_ptr(ptr) }.to_bytes().to_vec(),
    )))
}

pub(super) fn receipt_matches(path: &Path, build: &Build) -> bool {
    let Some(receipt) = read_json::<serde_json::Value>(path, 64 * 1024) else {
        return false;
    };
    receipt["schema"].as_u64() == Some(1)
        && receipt["install"]["installed_version"].as_str() == Some(build.version.as_str())
        && receipt["install"]["track"].as_str() == Some(build.track.as_str())
}

pub(super) fn is_dir(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|metadata| metadata.is_dir())
}

pub(super) fn real_ancestors(path: &Path) -> bool {
    path.is_absolute() && path.ancestors().all(is_dir)
}

pub(super) fn private_stage(path: &Path) -> bool {
    real_ancestors(path)
        && fs::symlink_metadata(path).is_ok_and(|metadata| {
            metadata.uid() == unsafe { libc::geteuid() } && metadata.mode() & 0o077 == 0
        })
}

pub(super) fn real_bundle(root: &Path) -> bool {
    fn check(root: &Path, depth: u8, entries: &mut u32) -> io::Result<bool> {
        if depth > 32 || !is_dir(root) {
            return Ok(false);
        }
        for entry in fs::read_dir(root)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            *entries += 1;
            if *entries > 32_768
                || !(kind.is_file() || kind.is_dir() && check(&entry.path(), depth + 1, entries)?)
            {
                return Ok(false);
            }
        }
        Ok(true)
    }
    check(root, 0, &mut 0).unwrap_or(false)
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct FileId {
    device: u64,
    inode: u64,
}

impl FileId {
    pub(super) fn of(metadata: &Metadata) -> Self {
        Self {
            device: metadata.dev(),
            inode: metadata.ino(),
        }
    }

    pub(super) fn dir(path: &Path) -> Option<Self> {
        let metadata = fs::symlink_metadata(path).ok()?;
        metadata.is_dir().then(|| Self::of(&metadata))
    }

    pub(super) fn file(path: &Path) -> Option<Self> {
        let metadata = fs::symlink_metadata(path).ok()?;
        metadata.is_file().then(|| Self::of(&metadata))
    }

    pub(super) fn remove_dir(self, path: &Path) -> io::Result<()> {
        if Self::dir(path) != Some(self) {
            return Err(io::Error::other("directory changed"));
        }
        fs::remove_dir_all(path)
    }

    pub(super) fn remove_file(self, path: &Path) -> io::Result<()> {
        if Self::file(path) != Some(self) {
            return Err(io::Error::other("file changed"));
        }
        fs::remove_file(path)
    }
}

pub(super) fn make_copy(parent: &Path) -> io::Result<(PathBuf, String)> {
    let template = parent.join(".mobe.app.new.XXXXXXXX");
    let mut bytes = CString::new(template.as_os_str().as_bytes())?.into_bytes_with_nul();
    let ptr = unsafe { libc::mkdtemp(bytes.as_mut_ptr().cast()) };
    if ptr.is_null() {
        return Err(io::Error::last_os_error());
    }
    let path = PathBuf::from(OsString::from_vec(
        unsafe { CStr::from_ptr(ptr) }.to_bytes().to_vec(),
    ));
    let token = path
        .file_name()
        .and_then(OsStr::to_str)
        .and_then(|name| name.strip_prefix(".mobe.app.new."))
        .filter(|token| token_valid(token))
        .ok_or_else(|| io::Error::other("unexpected temporary name"))?;
    Ok((path.clone(), token.to_owned()))
}

fn token_valid(token: &str) -> bool {
    token.len() == 8 && token.bytes().all(|ch| ch.is_ascii_alphanumeric())
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SwapNote {
    pub(super) token: String,
    pub(super) previous: FileId,
    pub(super) installed: FileId,
    pub(super) stage: FileId,
    pub(super) pending: FileId,
    pub(super) build: Build,
}

impl SwapNote {
    pub(super) fn path(paths: &Paths) -> PathBuf {
        paths.target.with_file_name(NOTE)
    }

    pub(super) fn store(&self, paths: &Paths) -> io::Result<FileId> {
        let note = Self::path(paths);
        let data = serde_json::to_vec(self)?;
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&note)?;
        let id = FileId::of(&file.metadata()?);
        if let Err(error) = file.write_all(&data).and_then(|()| file.sync_all()) {
            let _ = id.remove_file(&note);
            return Err(error);
        }
        Ok(id)
    }

    pub(super) fn read(paths: &Paths) -> Option<(Self, FileId)> {
        let path = Self::path(paths);
        if !private_record(&fs::symlink_metadata(&path).ok()?) {
            return None;
        }
        let file = open_file(&path).ok()?;
        let metadata = file.metadata().ok()?;
        if !private_record(&metadata) {
            return None;
        }
        let mut data = Vec::new();
        file.take(LIMIT + 1).read_to_end(&mut data).ok()?;
        if data.len() as u64 > LIMIT {
            return None;
        }
        let note: Self = serde_json::from_slice(&data).ok()?;
        (token_valid(&note.token) && note.build.valid()).then(|| (note, FileId::of(&metadata)))
    }

    pub(super) fn settle(paths: &Paths, ops: &impl Operations) -> io::Result<bool> {
        let path = Self::path(paths);
        let metadata = match fs::symlink_metadata(&path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
            Err(error) => return Err(error),
        };
        let id = FileId::of(&metadata);
        if let Some((note, read_id)) = Self::read(paths) {
            if read_id != id {
                return Err(io::Error::other("cleanup record changed"));
            }
            let old = note.old_path(paths);
            match fs::symlink_metadata(&old) {
                Ok(metadata) if metadata.is_dir() && FileId::of(&metadata) == note.previous => {
                    note.previous.remove_dir(&old)?;
                    id.remove_file(&path)?;
                    return Ok(true);
                }
                Err(error) if error.kind() == io::ErrorKind::NotFound => {
                    id.remove_file(&path)?;
                    return Ok(true);
                }
                _ => {}
            }
        }
        if FileId::of(&fs::symlink_metadata(&path)?) != id {
            return Err(io::Error::other("cleanup record changed"));
        }
        let aside = path.with_file_name(PREVIOUS_NOTE);
        match fs::symlink_metadata(&aside) {
            Ok(metadata) if private_record(&metadata) => fs::rename(&path, &aside)?,
            Err(error) if error.kind() == io::ErrorKind::NotFound => ops.move_to(&path, &aside)?,
            Ok(_) => return Err(io::Error::other("previous cleanup record is not private")),
            Err(error) => return Err(error),
        }
        Ok(true)
    }

    pub(super) fn remove(paths: &Paths, id: FileId) {
        let _ = id.remove_file(&Self::path(paths));
    }

    pub(super) fn old_path(&self, paths: &Paths) -> PathBuf {
        paths
            .target
            .with_file_name(format!(".mobe.app.old.{}", self.token))
    }

    pub(super) fn valid_for(&self, paths: &Paths, build: &Build) -> bool {
        self.build == *build
            && FileId::dir(&paths.target) == Some(self.installed)
            && FileId::dir(&paths.staging) == Some(self.stage)
            && FileId::file(&paths.staging.join("pending.json")) == Some(self.pending)
            && FileId::dir(&self.old_path(paths)) == Some(self.previous)
    }
}

fn private_record(metadata: &Metadata) -> bool {
    metadata.is_file()
        && metadata.uid() == unsafe { libc::geteuid() }
        && metadata.mode() & 0o077 == 0
        && metadata.nlink() == 1
}

pub(super) fn write_failure(paths: &Paths, reason: Reason) {
    fn append(path: &Path, data: &[u8], append: bool) -> io::Result<()> {
        let mut file = OpenOptions::new()
            .write(true)
            .create(true)
            .append(append)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW_ANY | libc::O_NONBLOCK)
            .open(path)?;
        let meta = file.metadata()?;
        if !meta.is_file() || meta.nlink() != 1 {
            return Err(io::Error::other("not a private file"));
        }
        if !append {
            file.set_len(0)?;
        }
        file.write_all(data)
    }
    if private_stage(&paths.staging) {
        let data = format!("{{\"schema\":1,\"reason\":\"{}\"}}\n", reason.code());
        let _ = append(
            &paths.staging.join("last-result.json"),
            data.as_bytes(),
            false,
        );
    }
    if let Some(parent) = paths.log.parent() {
        if real_ancestors(parent) {
            let message = format!("app update: {}\n", reason.code());
            if append(&paths.log, message.as_bytes(), true).is_ok() {
                return;
            }
        }
    }
    eprintln!("app update: {}", reason.code());
}
