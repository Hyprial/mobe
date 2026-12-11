"""Local fixtures for macOS packaging stages.

Decision record (2026-12-11): packaging tests execute the real shell entry
points against a temporary repository. Host download and runtime tools are
replaced by recording stubs, while ordinary file utilities remain real. No
fixture reads a user home, contacts a network, builds Rust, or signs a bundle.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "build" / "package-macos-shell.sh"
SIGNED_COLLECT = ROOT / "scripts" / "build" / "macos-package" / "signed-collect.sh"
INSTALL_SH = ROOT / "install.sh"
INSTALL_SHA256 = hashlib.sha256(INSTALL_SH.read_bytes()).hexdigest()
BASH = shutil.which("bash")
SOURCE_COMMIT = "1234567890abcdef1234567890abcdef12345678"
LEGAL_FILES = {
    "launcher-Cargo.lock.NOTICES.txt": b"launcher Rust lockfile notices\n",
    "shell-Cargo.lock.NOTICES.txt": b"shell Rust lockfile notices\n",
    "static-page.NOTICES.txt": b"static local page notices\n",
}


def make_thin_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    legal = repo / "packaging" / "legal" / "dmg"
    legal.mkdir(parents=True)
    for name, payload in LEGAL_FILES.items():
        (legal / name).write_bytes(payload)
    unrelated = repo / "packaging" / "legal" / "runtime"
    unrelated.mkdir()
    (unrelated / "python-runtime.NOTICES.txt").write_text("python\n", encoding="utf-8")
    (unrelated / "go-runtime.NOTICES.txt").write_text("go\n", encoding="utf-8")
    (repo / "install.sh").write_bytes(INSTALL_SH.read_bytes())
    wheel_dir = repo / "dist" / "shell-macos-work" / "wheel"
    wheel_dir.mkdir(parents=True)
    (wheel_dir / "mobe-0.0.0-py3-none-macosx_13_0_arm64.whl").write_bytes(b"legacy wheel\n")
    return repo


def run_packaging_stage(
    repo: Path,
    snippet: str,
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    scratch = repo.parent
    tools = scratch / "tools"
    tools.mkdir(exist_ok=True)
    tool_log = scratch / "forbidden-tools.log"
    for name in ("uv", "curl", "wget"):
        path = tools / name
        path.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' '{name}' >> \"${{FORBIDDEN_TOOL_LOG}}\"\n"
            "exit 0\n",
            encoding="utf-8",
        )
        path.chmod(0o755)
    program = (
        f'source "{SCRIPT}"\n'
        f'ROOT="{repo}"\n'
        "init_paths\n"
        f'OUT="{repo}/out"\n'
        'mkdir -p "${WORK}" "${OUT}"\n'
        f"{snippet}\n"
    )
    return subprocess.run(
        [BASH, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", program],
        cwd=repo,
        env={
            "PATH": os.pathsep.join((str(tools), os.defpath)),
            "HOME": str(scratch / "home"),
            "TMPDIR": str(scratch),
            "FORBIDDEN_TOOL_LOG": str(tool_log),
            "LC_ALL": "C",
            **(env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
    )


def forbidden_tool_calls(repo: Path) -> list[str]:
    log = repo.parent / "forbidden-tools.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []
