use mobe_shell_launcher::ProcessRequest;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

pub(super) fn populate_seed_markers(seed_dir: &Path) {
    fs::create_dir_all(seed_dir.join("python/bin")).unwrap();
    fs::create_dir_all(seed_dir.join("wheels")).unwrap();
    for rel in [
        "SHA256SUMS",
        "manifest.json",
        "inputs.json",
        "wheels.py",
        "inventory.py",
        "uv",
        "python/bin/python3.12",
    ] {
        let path = seed_dir.join(rel);
        fs::write(&path, "marker").unwrap();
        if rel == "uv" || rel == "python/bin/python3.12" {
            fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
        }
    }
}

pub(super) fn is_codesign(request: &ProcessRequest) -> bool {
    request.command.program() == Path::new("/usr/bin/codesign")
}

pub(super) fn is_installer(request: &ProcessRequest) -> bool {
    request.command.program() == Path::new("/bin/sh")
}
