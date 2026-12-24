"""The developer script stages the artefact cargo reports, never a guessed path.

The fake artefact is text and cannot be imported, so a stand-in ``uv`` records the
script's last step, the import check, instead of running it. Every other ``uv`` call
goes to the real one. The recorded check then runs here on a Python source file that
stands in for the native module, so its code and the version it requires are tested.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FAKE_CARGO = """#!/bin/sh
dir="${CARGO_TARGET_DIR:-${CARGO_BUILD_TARGET_DIR:-}}"
if [ -z "$dir" ] && [ -f .cargo/config.toml ]; then
  dir=$(sed -n 's/^target-dir *= *"\\(.*\\)"$/\\1/p' .cargo/config.toml)
fi
dir="${dir:-crates/target}"
case "$dir" in /*) ;; *) dir="$PWD/$dir" ;; esac
mkdir -p "$dir/release"
printf fresh-artifact > "$dir/release/libactors.so"
printf '{"reason":"compiler-artifact","target":{"name":"actors","kind":["cdylib"]},"filenames":["%s/release/libactors.so"]}\\n' "$dir"
"""

FAKE_RUSTUP = """#!/bin/sh
if [ "$1" = run ] && [ "$3" = rustc ]; then
  echo 'rustc 1.93.1 (fake)'
  exit 0
fi
shift 2
exec "$@"
"""

FAKE_UV = """#!/bin/sh
for arg in "$@"; do
  if [ "$arg" = -c ]; then
    printf '%s\\0' "$@" >> "$IMPORT_CHECK_LOG"
    exit 0
  fi
done
exec "$REAL_UV" "$@"
"""


def _checkout(tmp_path: Path) -> Path:
    source_root = Path(__file__).parents[4]
    root = tmp_path / "checkout"
    shutil.copytree(
        source_root / "crates",
        root / "crates",
        ignore=shutil.ignore_patterns("target", "target-ft"),
    )
    (root / "scripts/build").mkdir(parents=True)
    script = root / "scripts/build/build_native_engine.sh"
    shutil.copy2(source_root / "scripts/build/build_native_engine.sh", script)
    script.chmod(0o755)
    native_engine = root / "src/mobe/cli/packaging/native_engine.py"
    native_engine.parent.mkdir(parents=True)
    shutil.copy2(source_root / "src/mobe/cli/packaging/native_engine.py", native_engine)
    shutil.copy2(
        source_root / "src/mobe/cli/packaging/native_editable.py",
        native_engine.with_name("native_editable.py"),
    )
    return root


def _fake_toolchain(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, text in (("rustup", FAKE_RUSTUP), ("cargo", FAKE_CARGO), ("uv", FAKE_UV)):
        (fake_bin / name).write_text(text, encoding="utf-8")
        (fake_bin / name).chmod(0o755)
    return fake_bin


def _run_check(check: str, tmp_path: Path, *, version: int) -> subprocess.CompletedProcess[str]:
    module = tmp_path / f"stand_in_{version}.py"
    module.write_text(f"class transport:\n    TRANSPORT_ABI_VERSION = {version}\n", encoding="utf-8")
    as_source = "import importlib.machinery as m; m.ExtensionFileLoader = m.SourceFileLoader\n"
    return subprocess.run(
        [sys.executable, "-I", "-c", as_source + check, str(module)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "way", ["CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR", "config", "default", "path with (from "]
)
def test_script_stages_the_artefact_cargo_reports(tmp_path: Path, way: str) -> None:
    root = _checkout(tmp_path)
    decoy = root / "crates/target/release/libactors.so"
    decoy.parent.mkdir(parents=True)
    decoy.write_bytes(b"STALE-DECOY-MARKER")
    external = tmp_path / "external-target"
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR")
    }
    real_uv = shutil.which("uv")
    assert real_uv is not None
    import_check = tmp_path / "import-check.log"
    env["REAL_UV"] = real_uv
    env["IMPORT_CHECK_LOG"] = str(import_check)
    env["PATH"] = f"{_fake_toolchain(tmp_path)}:{env['PATH']}"
    env["PYO3_PYTHON"] = sys.executable
    if way in ("CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR"):
        env[way] = "external-target"
    elif way == "path with (from ":
        env["CARGO_TARGET_DIR"] = "external (from here)/target (from there)"
    elif way == "config":
        (root / ".cargo").mkdir()
        (root / ".cargo/config.toml").write_text(
            f'[build]\ntarget-dir = "{external}"\n', encoding="utf-8"
        )
    decoy_before = hashlib.sha256(decoy.read_bytes()).hexdigest()

    completed = subprocess.run(
        [str(root / "scripts/build/build_native_engine.sh")],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    staged = (root / "src/mobe/_core/actors.abi3.so").read_bytes()
    assert staged == b"fresh-artifact"
    if way != "default":
        assert hashlib.sha256(decoy.read_bytes()).hexdigest() == decoy_before
    assert (root / "src/mobe/_core/actors.stamp.json").is_file()
    assert "staged src/mobe/_core/actors.abi3.so (from " in completed.stdout
    *command, check, checked, end = import_check.read_text(encoding="utf-8").split("\0")
    assert command == ["run", "--no-project", "--python", "3.12", "python", "-I", "-c"]
    assert (checked, end) == ("src/mobe/_core/actors.abi3.so", "")
    assert _run_check(check, tmp_path, version=1).returncode == 0
    refused = _run_check(check, tmp_path, version=10)
    assert refused.returncode == 1
    assert "reports TRANSPORT_ABI_VERSION 10; this source tree requires 1" in refused.stderr
