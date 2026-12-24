"""The first step of ``mobe`` repairs the Python of a macOS app install (#2237)."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys

import pytest

from mobe.cli import macos_python

REAL_MAC = pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64", reason="needs macOS signing"
)
PROGRAM = """
import os, sys
sys.path.insert(0, sys.argv[1])
import macos_python
started = os.environ.setdefault("STARTED", str(os.getpid()))
macos_python.ensure_loadable_libraries()
print(started == str(os.getpid()), macos_python._accepts_only_our_libraries(),
      "MOBE_PYTHON_SIGNED_AGAIN" in os.environ, sys.argv[2:])
"""


@pytest.fixture
def packaged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    executable = tmp_path / "mobe-runtime/3.12.16-seed/bin/python3.12"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"packaged")
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "orig_argv", ["python", "-m", "mobe.cli", "version", "a b"])
    monkeypatch.setattr(macos_python, "_accepts_only_our_libraries", lambda: True)
    monkeypatch.setenv("MOBE_PYTHON_SIGNED_AGAIN", "restored after the test")
    monkeypatch.delenv("MOBE_PYTHON_SIGNED_AGAIN")
    return executable


def _refuse(*_args: object) -> None:
    raise AssertionError("must not run")


def test_signs_again_and_restarts_with_the_same_arguments(packaged, monkeypatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(macos_python, "_sign_again", calls.append)
    monkeypatch.setattr(os, "execv", lambda path, argv: calls.append((path, argv, os.environ.get("MOBE_PYTHON_SIGNED_AGAIN"))))
    macos_python.ensure_loadable_libraries()
    assert calls == [
        packaged.resolve(),
        (str(packaged), [str(packaged), "-m", "mobe.cli", "version", "a b"], "1"),
    ]


@pytest.mark.parametrize("case", ["other-python", "already-usable"])
def test_leaves_every_other_install_alone(case, packaged, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(macos_python, "_sign_again", _refuse)
    monkeypatch.setattr(os, "execv", _refuse)
    if case == "other-python":
        monkeypatch.setattr(sys, "executable", str(tmp_path / "cpython-3.12/x/bin/python3.12"))
    else:
        monkeypatch.setattr(macos_python, "_accepts_only_our_libraries", lambda: False)
    macos_python.ensure_loadable_libraries()


@pytest.mark.parametrize("case", ["signing-fails", "still-restricted"])
def test_failure_names_the_cause_and_the_repair_and_does_not_loop(case, packaged, monkeypatch, capsys) -> None:
    def fail(_path: Path) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(macos_python, "_sign_again", fail if case == "signing-fails" else _refuse)
    monkeypatch.setattr(os, "execv", _refuse)
    if case == "still-restricted":
        monkeypatch.setenv("MOBE_PYTHON_SIGNED_AGAIN", "1")
    with pytest.raises(SystemExit) as stopped:
        macos_python.ensure_loadable_libraries()
    assert stopped.value.code == 1
    message = capsys.readouterr().err
    assert ("no space left" if case == "signing-fails" else "still restricts") in message
    assert "https://dl.hyprial.com/install.sh" in message
    assert "MOBE_PYTHON_SIGNED_AGAIN" not in os.environ


@REAL_MAC
def test_real_processes_repair_themselves_even_when_several_start_at_once(tmp_path: Path) -> None:
    runtime = tmp_path / "mobe-runtime/3.12.16-seed"
    shutil.copytree(Path(sys.base_prefix).resolve(), runtime, symlinks=True)
    executable = (runtime / "bin/python3.12").resolve()
    entitlements = tmp_path / "entitlements.plist"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.cs.disable-library-validation": True}))
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--options", "runtime", "--entitlements",
         str(entitlements), "--sign", "-", str(executable)],
        check=True, capture_output=True,
    )
    library = tmp_path / "library"
    library.mkdir()
    shutil.copy(Path(macos_python.__file__), library)
    environment = {key: value for key, value in os.environ.items() if key != "STARTED"}
    running = [
        subprocess.Popen(
            [str(executable), "-c", PROGRAM, str(library), "version", "a b"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment,
        )
        for _ in range(4)
    ]
    for process in running:
        out, err = process.communicate(timeout=60)
        assert (process.returncode, out.strip()) == (0, "True False False ['version', 'a b']"), err
    assert os.listdir(tmp_path / "mobe-runtime") == ["3.12.16-seed"]
