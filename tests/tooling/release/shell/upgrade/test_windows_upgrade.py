"""In-place Windows upgrades must not merge two packaged runtimes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

from tests.tooling.release.shell.support import ROOT

NSIS = ROOT / "clients/native/src-tauri/nsis"
HOOKS = NSIS / "hooks.nsh"


def _record(data: bytes) -> dict[str, str]:
    return {"sha256": hashlib.sha256(data).hexdigest()}


def _previous(base: Path) -> Path:
    root = base / "mobe-previous-1"
    files = {
        "python.exe": _record(b"python"),
        "Lib/site-packages/mobe/_gui/assets/old.js": _record(b"stale"),
        "Lib/site-packages/lark_oapi/__init__.py": _record(b"old sdk"),
    }
    for name, data in zip(files, (b"python", b"stale", b"old sdk"), strict=True):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    manifest = {"version": 1, "target": "x86_64-pc-windows-msvc", "files": files}
    (root / "runtime-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _cleanup(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(NSIS / "retire_runtime.py"), str(root)],
        text=True,
        capture_output=True,
        check=False,
    )


def test_upgrade_starts_with_a_clean_runtime_and_keeps_gui_validation() -> None:
    text = HOOKS.read_text(encoding="utf-8")
    pre = text.split("!macro NSIS_HOOK_PREINSTALL")[1].split("!macroend")[0]
    assert "CheckIfAppIsRunning" in pre
    assert 'Rename "$INSTDIR\\runtime" "$MobePrevious"' in pre
    assert pre.index("CheckIfAppIsRunning") < pre.index("Rename ")
    assert "runtime-manifest.json" in pre and "Abort" in pre
    assert "retire_runtime.py" in text
    assert "RMDir /r" not in text


def test_retire_installer_owned_runtime(tmp_path: Path) -> None:
    root = _previous(tmp_path)
    active = tmp_path / "runtime"
    active.mkdir()
    (active / "python.exe").write_bytes(b"current")
    result = _cleanup(root)
    assert result.returncode == 0, result.stderr
    assert not root.exists()
    assert (active / "python.exe").read_bytes() == b"current"


def test_keep_modified_untracked_and_outside_files(tmp_path: Path) -> None:
    root = _previous(tmp_path)
    modified = root / "Lib/site-packages/mobe/_gui/assets/old.js"
    modified.write_bytes(b"edited")
    (root / "notes.txt").write_bytes(b"keep")
    (root / "empty").mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"protected")
    manifest = root / "runtime-manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for key in (
        "../outside",
        "..\\outside",
        str(outside),
        "C:/other",
        "python.exe:ads",
    ):
        data["files"][key] = _record(b"protected")
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert _cleanup(root).returncode == 0
    assert outside.read_bytes() == b"protected"
    assert modified.read_bytes() == b"edited"
    assert (root / "notes.txt").read_bytes() == b"keep"
    assert (root / "empty").is_dir()
    assert not (root / "python.exe").exists()


def test_never_follow_a_link(tmp_path: Path) -> None:
    root = _previous(tmp_path)
    external = tmp_path / "outside"
    (root / "Lib").rename(external)
    (root / "Lib").symlink_to(external, target_is_directory=True)
    assert _cleanup(root).returncode == 0
    assert (external / "site-packages/mobe/_gui/assets/old.js").read_bytes() == b"stale"


def test_invalid_manifest_does_not_trigger_cleanup(tmp_path: Path) -> None:
    root = _previous(tmp_path)
    (root / "runtime-manifest.json").write_text("{}", encoding="utf-8")
    assert _cleanup(root).returncode != 0
    assert (root / "python.exe").read_bytes() == b"python"


def test_refuse_active_runtime(tmp_path: Path) -> None:
    active = _previous(tmp_path).rename(tmp_path / "runtime")
    assert _cleanup(active).returncode != 0
    assert (active / "python.exe").is_file()


def test_never_retire_through_a_redirected_root(tmp_path: Path) -> None:
    original = _previous(tmp_path)
    target = original.rename(tmp_path / "active")
    original.symlink_to(target, target_is_directory=True)
    assert _cleanup(original).returncode != 0
    assert (target / "python.exe").is_file()


def test_packaging_exercises_a_real_overlay_before_the_desktop_smoke() -> None:
    script = (ROOT / "scripts/build/package-windows-shell.ps1").read_text(
        encoding="utf-8"
    )
    verify = script.split("function Stage-VerifyBundle {", 1)[1].split(
        "function Stage-SmokeClose", 1
    )[0]
    assert verify.count("Invoke-InstallForVerification") == 2
    assert verify.index("previous-gui.js") < verify.rindex(
        "Invoke-InstallForVerification"
    )
    assert verify.rindex("Invoke-InstallForVerification") < verify.index(
        "packaging/clients/verify_runtime.py"
    )
