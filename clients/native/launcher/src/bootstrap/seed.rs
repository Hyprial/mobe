#![cfg(target_os = "macos")]
//! Offline seed path validation, outer app signature verification and
//! sanitized installer environment construction for macOS first launch.
//!
//! Decisions:
//! - Production offline-seed selection is gated strictly to
//!   `<App>.app/Contents/Resources/offline-seed` derived from Tauri's
//!   `resource_dir`. No ambient PATH or environment path selection and no
//!   online fallback are permitted.
//! - Every bundle ancestor (`offline-seed`, `Resources`, `Contents`, `*.app`)
//!   is checked with `symlink_metadata` and canonicalized so symlinks cannot
//!   redirect outside the signed bundle.
//! - Outer app verification invokes absolute `/usr/bin/codesign --verify --deep --strict`
//!   through the existing `ProcessRunner`, keeping native process spawn sites
//!   limited to the two reviewed platform modules.
//! - The first-install track is the one the signed seed's `manifest.json`
//!   names; the installer reads it after verifying the seed. The launcher
//!   removes any ambient `MOBE_TRACK` and never sets one (#1598).

use crate::command::LaunchCommand;
use crate::home::EnvChange;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Component, Path, PathBuf};

pub(crate) const CODESIGN_PROGRAM: &str = "/usr/bin/codesign";
pub(crate) const CODESIGN_ARGS: &[&str] = &["--verify", "--deep", "--strict"];
pub(crate) const OFFLINE_SEED_DIR: &str = "offline-seed";
const SYSTEM_PATH: &str = "/usr/bin:/bin";

const REQUIRED_SEED_FILES: &[&str] = &[
    "SHA256SUMS",
    "manifest.json",
    "inputs.json",
    "wheels.py",
    "inventory.py",
    "uv",
    "python/bin/python3.12",
];

const REQUIRED_SEED_DIRS: &[&str] = &["python", "wheels"];

const STRIPPED_INSTALLER_ENV: &[&str] = &[
    "MOBE_DL_BASE",
    "MOBE_TRACK",
    "UV_INDEX",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_FIND_LINKS",
    "UV_CONFIG_FILE",
    "UV_NO_CONFIG",
    "UV_OFFLINE",
    "UV_NO_INDEX",
    "UV_PYTHON_DOWNLOADS",
    "UV_PYTHON",
    "UV_MANAGED_PYTHON",
    "UV_NO_MANAGED_PYTHON",
    "UV_PYTHON_PREFERENCE",
    "UV_PYTHON_INSTALL_MIRROR",
    "UV_PYPY_INSTALL_MIRROR",
    "UV_CONSTRAINT",
    "UV_OVERRIDE",
    "UV_EXCLUDE",
    "UV_BUILD_CONSTRAINT",
    "UV_NO_BUILD",
    "UV_NO_BUILD_ISOLATION",
    "UV_NO_BINARY",
    "UV_ONLY_BINARY",
    "UV_INSECURE_HOST",
    "UV_NATIVE_TLS",
    "UV_SYSTEM_CERTS",
    "UV_HTTP_TIMEOUT",
    "UV_CONCURRENT_DOWNLOADS",
    "UV_NO_CACHE",
    "UV_CACHE_DIR",
    "UV_LINK_MODE",
    "UV_PROJECT",
    "UV_WORKING_DIR",
    "UV_PROJECT_ENVIRONMENT",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "PIP_FIND_LINKS",
    "PIP_CONFIG_FILE",
    "PIP_CONSTRAINT",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PYTHONUSERBASE",
    "PYTHONEXECUTABLE",
    "PYTHONOPTIMIZE",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONWARNINGS",
    "PYTHONSAFEPATH",
    "PYTHONINSPECT",
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_FRAMEWORK_PATH",
    "DYLD_IMAGE_SUFFIX",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
];

const STRIPPED_CODESIGN_ENV: &[&str] = &[
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_FRAMEWORK_PATH",
    "DYLD_IMAGE_SUFFIX",
];

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct VerifiedSeedPaths {
    pub(crate) app_bundle: PathBuf,
    pub(crate) seed_dir: PathBuf,
}

pub(crate) fn resolve_offline_seed(
    resource_dir: Option<&Path>,
) -> Result<VerifiedSeedPaths, &'static str> {
    let resource_dir = resource_dir.ok_or("SEED_UNAVAILABLE")?;
    if !is_clean_absolute_path(resource_dir) {
        return Err("SEED_UNAVAILABLE");
    }
    if resource_dir.file_name() != Some(OsStr::new("Resources")) || !is_real_dir(resource_dir) {
        return Err("SEED_UNAVAILABLE");
    }
    let contents_dir = resource_dir.parent().ok_or("SEED_UNAVAILABLE")?;
    if contents_dir.file_name() != Some(OsStr::new("Contents")) || !is_real_dir(contents_dir) {
        return Err("SEED_UNAVAILABLE");
    }
    let app_bundle = contents_dir.parent().ok_or("SEED_UNAVAILABLE")?;
    let app_name = app_bundle
        .file_name()
        .and_then(OsStr::to_str)
        .ok_or("SEED_UNAVAILABLE")?;
    if !app_name.ends_with(".app") || app_name.len() <= 4 || !is_real_dir(app_bundle) {
        return Err("SEED_UNAVAILABLE");
    }

    let seed_dir = resource_dir.join(OFFLINE_SEED_DIR);
    if !is_real_dir(&seed_dir) {
        return Err("SEED_UNAVAILABLE");
    }
    let canonical_app = fs::canonicalize(app_bundle).map_err(|_| "SEED_UNAVAILABLE")?;
    let canonical_seed = fs::canonicalize(&seed_dir).map_err(|_| "SEED_UNAVAILABLE")?;
    if !is_clean_absolute_path(&canonical_app) || !is_clean_absolute_path(&canonical_seed) {
        return Err("SEED_UNAVAILABLE");
    }
    let expected_seed = canonical_app
        .join("Contents")
        .join("Resources")
        .join(OFFLINE_SEED_DIR);
    if canonical_seed != expected_seed {
        return Err("SEED_UNAVAILABLE");
    }
    for dir_rel in REQUIRED_SEED_DIRS {
        if !is_real_dir(&canonical_seed.join(dir_rel)) {
            return Err("SEED_UNAVAILABLE");
        }
    }
    for file_rel in REQUIRED_SEED_FILES {
        if !is_real_file(&canonical_seed.join(file_rel)) {
            return Err("SEED_UNAVAILABLE");
        }
    }
    Ok(VerifiedSeedPaths {
        app_bundle: canonical_app,
        seed_dir: canonical_seed,
    })
}

pub(crate) fn codesign_invocation(app_bundle: &Path) -> (LaunchCommand, Vec<OsString>) {
    let mut env = Vec::with_capacity(STRIPPED_CODESIGN_ENV.len() + 1);
    env.push(EnvChange::Set(
        OsString::from("PATH"),
        OsString::from(SYSTEM_PATH),
    ));
    for name in STRIPPED_CODESIGN_ENV {
        env.push(EnvChange::Remove(OsString::from(name)));
    }
    let command = LaunchCommand::new(CODESIGN_PROGRAM)
        .with_prefix(CODESIGN_ARGS)
        .with_environment(env);
    (command, vec![app_bundle.as_os_str().to_os_string()])
}

pub(crate) fn sanitized_installer_env() -> Vec<EnvChange> {
    let mut env = Vec::with_capacity(STRIPPED_INSTALLER_ENV.len() + 1);
    for name in STRIPPED_INSTALLER_ENV {
        env.push(EnvChange::Remove(OsString::from(name)));
    }
    env.push(EnvChange::Set(
        OsString::from("PATH"),
        OsString::from(SYSTEM_PATH),
    ));
    env
}

fn is_clean_absolute_path(path: &Path) -> bool {
    let Some(text) = path.to_str() else {
        return false;
    };
    if text.is_empty()
        || !path.is_absolute()
        || text.contains('\\')
        || text.chars().any(char::is_control)
    {
        return false;
    }
    !path
        .components()
        .any(|component| matches!(component, Component::ParentDir | Component::CurDir))
}

fn is_real_dir(path: &Path) -> bool {
    fs::symlink_metadata(path)
        .map(|meta| !meta.file_type().is_symlink() && meta.is_dir())
        .unwrap_or(false)
}

fn is_real_file(path: &Path) -> bool {
    fs::symlink_metadata(path)
        .map(|meta| !meta.file_type().is_symlink() && meta.is_file())
        .unwrap_or(false)
}
