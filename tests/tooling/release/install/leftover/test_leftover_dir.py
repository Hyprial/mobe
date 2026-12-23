# Real-uv reproduction and regression tests for #2413:
# When a leftover .mobe-upgrade-* directory exists inside UV_TOOL_DIR (such as
# .mobe-upgrade-abc/previous/Scripts/python.exe left behind by an older Windows
# upgrade), `uv tool list` exits 2 while `uv tool install --force` and
# `uv tool dir` still succeed. Both install.sh (online and macOS --local-seed)
# and install.ps1 must verify the installed package version directly through
# the newly installed mobe tool interpreter, write install.json, keep the
# leftover directory intact (cleanup belongs to mobe itself), fail closed on
# version mismatch or unreadable metadata, and not false-positive in the
# Windows in-use guard when a leftover .mobe-upgrade-* file is held open.
"""Real-uv tests for installing with leftover .mobe-upgrade-* directories."""

from __future__ import annotations

from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from threading import Thread
import time
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[5]


def _host_posix_tag() -> str:
    system = platform.system()
    machine = platform.machine()
    if system == "Darwin" and machine in ("arm64", "x86_64"):
        return f"macosx_13_0_{machine}"
    if system == "Linux" and machine in ("x86_64", "aarch64"):
        return f"manylinux_2_17_{machine}"
    pytest.skip(f"unsupported POSIX host for install.sh real-uv test: {system}/{machine}")


def _build_minimal_wheel(
    directory: Path, *, version: str, tag: str, abi: str = "py3-none"
) -> tuple[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    name = f"mobe-{version}-{abi}-{tag}.whl"
    wheel_path = directory / name
    with zipfile.ZipFile(wheel_path, "w") as archive:
        archive.writestr("mobe/__init__.py", f'__version__ = "{version}"\n')
        archive.writestr("mobe/cli.py", "def main():\n    return 0\n")
        archive.writestr(
            f"mobe-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: mobe\nVersion: {version}\n",
        )
        archive.writestr(
            f"mobe-{version}.dist-info/WHEEL",
            f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {abi}-{tag}\n",
        )
        archive.writestr(
            f"mobe-{version}.dist-info/entry_points.txt",
            "[console_scripts]\nmobe = mobe.cli:main\n",
        )
        archive.writestr(f"mobe-{version}.dist-info/RECORD", "")
    digest = sha256(wheel_path.read_bytes()).hexdigest()
    return name, f"{digest}  {name}\n"


def _seed_leftover_upgrade_dir(tool_dir: Path) -> Path:
    leftover_file = tool_dir / ".mobe-upgrade-abc" / "previous" / "Scripts" / "python.exe"
    leftover_file.parent.mkdir(parents=True, exist_ok=True)
    leftover_file.write_bytes(b"leftover-previous-python")
    return leftover_file


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh requires a POSIX host")
def test_posix_real_uv_install_succeeds_with_leftover_upgrade_dir(tmp_path: Path) -> None:
    uv_bin = shutil.which("uv")
    assert uv_bin, "real uv executable is required"
    tag = _host_posix_tag()
    version = "0.5.6.3+g1234567"

    web = tmp_path / "web"
    name, line = _build_minimal_wheel(web / "wheel" / "stable", version=version, tag=tag)
    (web / "wheel" / "stable" / "SHA256SUMS").write_text(line, encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(web)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        home = (tmp_path / "home").resolve()
        tool_dir = (tmp_path / "tools").resolve()
        bin_dir = (tmp_path / "tool-bin").resolve()
        cache_dir = (tmp_path / "uv-cache").resolve()
        config_dir = (tmp_path / "config").resolve()
        for path in (home, tool_dir, bin_dir, cache_dir, config_dir):
            path.mkdir(parents=True, exist_ok=True)
        leftover_file = _seed_leftover_upgrade_dir(tool_dir)

        env = {
            "PATH": f"{Path(uv_bin).parent}:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmp_path),
            "XDG_CONFIG_HOME": str(config_dir),
            "UV_TOOL_DIR": str(tool_dir),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "UV_CACHE_DIR": str(cache_dir),
            "UV_OFFLINE": "1",
            "UV_NO_INDEX": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_PYTHON": sys.executable,
            "MOBE_TRACK": "stable",
            "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }

        uv_ver = subprocess.run([uv_bin, "--version"], env=env, capture_output=True, text=True, check=True, timeout=15).stdout
        probe_list = subprocess.run([uv_bin, "tool", "list"], env=env, capture_output=True, text=True, timeout=30)
        assert ".mobe-upgrade-abc" in probe_list.stderr
        if uv_ver.startswith("uv 0.11.7"):
            assert probe_list.returncode == 2, probe_list.stderr

        result = subprocess.run(
            ["sh", str(ROOT / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert leftover_file.is_file(), "installer must not delete .mobe-upgrade-* directories"

        receipt = json.loads((config_dir / "mobe" / "install.json").read_text(encoding="utf-8"))["install"]
        assert receipt["selected_version"] == version
        assert receipt["installed_version"] == version
        assert receipt["wheel_asset_name"] == name
        assert receipt["tool_dir"] == str(tool_dir)

        tool_python = tool_dir / "mobe" / "bin" / "python"
        assert tool_python.is_file()
        reported = subprocess.run(
            [str(tool_python), "-I", "-B", "-c", "import importlib.metadata; print(importlib.metadata.version('mobe'))"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
        assert reported == version
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh requires a POSIX host")
@pytest.mark.parametrize(
    ("stub_body", "expected_error"),
    [
        ('printf "0.5.6.2\\n"', "Installed version mismatch"),
        ('printf ""', "Cannot read installed version"),
        ('printf "0.5.6.3\\nextra\\n"', "Cannot read installed version"),
        ("exit 1", "Cannot read installed version"),
    ],
    ids=["mismatch", "empty", "multiline", "nonzero"],
)
def test_posix_install_fails_closed_when_tool_python_version_unverified(
    tmp_path: Path, stub_body: str, expected_error: str
) -> None:
    tag = _host_posix_tag()
    version = "0.5.6.3"
    web = tmp_path / "web"
    _, line = _build_minimal_wheel(web / "wheel" / "stable", version=version, tag=tag)
    (web / "wheel" / "stable" / "SHA256SUMS").write_text(line, encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(web)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        bin_dir = tmp_path / "bin"
        home = tmp_path / "home"
        tool_dir = home / "tools"
        bin_dir.mkdir(parents=True)
        (tool_dir / "mobe" / "bin").mkdir(parents=True)

        uv_stub = bin_dir / "uv"
        uv_stub.write_text(
            '#!/bin/sh\nif [ "$1 $2" = "tool dir" ]; then printf "%s\\n" "$UV_TOOL_DIR"; fi\nexit 0\n',
            encoding="utf-8",
            newline="\n",
        )
        uv_stub.chmod(0o755)
        py_stub = tool_dir / "mobe" / "bin" / "python"
        py_stub.write_text(f"#!/bin/sh\n{stub_body}\n", encoding="utf-8", newline="\n")
        py_stub.chmod(0o755)

        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmp_path),
            "UV_TOOL_DIR": str(tool_dir),
            "MOBE_TRACK": "stable",
            "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        result = subprocess.run(
            ["sh", str(ROOT / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode != 0
        assert expected_error in result.stderr
        assert not (home / ".config" / "mobe" / "install.json").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="local-seed offline installer runs on macOS arm64 only",
)
def test_local_seed_install_succeeds_with_leftover_upgrade_dir(tmp_path: Path) -> None:
    from tests.tooling.release.offline_launch.seed_fixture import (
        create_real_seed_bundle,
        make_tree_writable,
        run_local_seed_installer,
    )

    bundle = create_real_seed_bundle(tmp_path / "dmg-mount", read_only=True)
    try:
        home = (tmp_path / "isolated-home").resolve()
        tool_dir = home / "uv-tools"
        leftover_file = _seed_leftover_upgrade_dir(tool_dir)

        probe_list = subprocess.run(
            [str(bundle.seed_dir / "uv"), "tool", "list"],
            env={
                "HOME": str(home),
                "PATH": "/usr/bin:/bin",
                "UV_TOOL_DIR": str(tool_dir),
                "UV_OFFLINE": "1",
                "UV_NO_INDEX": "1",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert probe_list.returncode == 2, probe_list.stderr

        result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
        assert leftover_file.is_file()
        receipt = json.loads((home / "xdg-config" / "mobe" / "install.json").read_text(encoding="utf-8"))["install"]
        assert receipt["installed_version"] == "0.5.6"
        assert receipt["selected_version"] == "0.5.6"
    finally:
        make_tree_writable(bundle.app_bundle)


@pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 requires Windows amd64")
@pytest.mark.parametrize("scenario", ["idle-leftover", "held-leftover"])
def test_powershell_real_uv_install_succeeds_with_leftover_upgrade_dir(
    tmp_path: Path, scenario: str
) -> None:
    uv_bin = shutil.which("uv")
    assert uv_bin, "real uv executable is required"
    version = "0.5.6.3+g1234567"
    web = tmp_path / "web"
    name, line = _build_minimal_wheel(web / "wheel" / "stable", version=version, tag="win_amd64")
    wheel_body = (web / "wheel" / "stable" / name).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path in ("/wheel/stable/SHA256SUMS.v2", "/wheel/stable/SHA256SUMS"):
                body = line.encode("utf-8")
            elif self.path == f"/wheel/stable/{name}" or self.path == f"/wheel/stable/{name.replace('+', '%2B')}":
                body = wheel_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    holder = None
    try:
        shells = [s for s in dict.fromkeys((shutil.which("powershell"), shutil.which("pwsh"))) if s]
        assert shells
        for idx, shell in enumerate(shells):
            run_dir = (tmp_path / f"win-real-uv-{idx}").resolve()
            home = run_dir / "home"
            tool_dir = run_dir / "tools"
            bin_dir = run_dir / "tool-bin"
            cache_dir = run_dir / "uv-cache"
            config_dir = run_dir / "config"
            for path in (home, tool_dir, bin_dir, cache_dir, config_dir):
                path.mkdir(parents=True, exist_ok=True)
            leftover_file = _seed_leftover_upgrade_dir(tool_dir)

            ready_flag = run_dir / "ready.flag"
            stop_flag = run_dir / "stop.flag"
            if scenario == "held-leftover":
                holder = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        "import os, pathlib, time; "
                        "f = open(os.environ['LOCK_TARGET'], 'rb'); "
                        "pathlib.Path(os.environ['LOCK_READY']).write_text('ok'); "
                        "stop = pathlib.Path(os.environ['LOCK_STOP']); "
                        "deadline = time.monotonic() + 60; "
                        "\nwhile not stop.exists() and time.monotonic() < deadline: time.sleep(0.05)\n"
                        "f.close()",
                    ],
                    env={
                        **os.environ,
                        "LOCK_TARGET": str(leftover_file),
                        "LOCK_READY": str(ready_flag),
                        "LOCK_STOP": str(stop_flag),
                    },
                )
                deadline = time.monotonic() + 10
                while not ready_flag.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert ready_flag.exists()

            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "XDG_CONFIG_HOME": str(config_dir),
                "TEMP": str(run_dir),
                "TMP": str(run_dir),
                "UV_TOOL_DIR": str(tool_dir),
                "UV_TOOL_BIN_DIR": str(bin_dir),
                "UV_CACHE_DIR": str(cache_dir),
                "UV_OFFLINE": "1",
                "UV_NO_INDEX": "1",
                "UV_PYTHON_DOWNLOADS": "never",
                "UV_PYTHON": sys.executable,
                "MOBE_TRACK": "stable",
                "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
                "NO_PROXY": "127.0.0.1",
                "no_proxy": "127.0.0.1",
            }
            try:
                uv_ver = subprocess.run([uv_bin, "--version"], env=env, capture_output=True, text=True, check=True, timeout=15).stdout
                probe_list = subprocess.run([uv_bin, "tool", "list"], env=env, capture_output=True, text=True, timeout=30)
                assert ".mobe-upgrade-abc" in probe_list.stderr
                if uv_ver.startswith("uv 0.11.7"):
                    assert probe_list.returncode == 2, probe_list.stderr

                result = subprocess.run(
                    [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
            finally:
                if holder is not None:
                    stop_flag.write_text("cleanup")
                    holder.wait(timeout=10)
                    holder = None

            assert result.returncode == 0, result.stderr
            assert leftover_file.is_file(), "installer must not delete .mobe-upgrade-* directories"
            receipt = json.loads((config_dir / "mobe" / "install.json").read_text(encoding="utf-8"))["install"]
            assert receipt["selected_version"] == version
            assert receipt["installed_version"] == version
            assert receipt["wheel_asset_name"] == name
            assert receipt["tool_dir"] == str(tool_dir)

            tool_python = tool_dir / "mobe" / "Scripts" / "python.exe"
            assert tool_python.is_file()
            reported = subprocess.run(
                [str(tool_python), "-I", "-B", "-c", "import importlib.metadata; print(importlib.metadata.version('mobe'))"],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            ).stdout.strip()
            assert reported == version
    finally:
        if holder is not None:
            holder.kill()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 requires Windows amd64")
@pytest.mark.parametrize("installed_version", ["0.5.6.2", None], ids=["mismatch", "missing-dist"])
def test_powershell_fails_closed_when_tool_python_version_unverified(
    tmp_path: Path, installed_version: str | None
) -> None:
    version = "0.5.6.3"
    web = tmp_path / "web"
    name, line = _build_minimal_wheel(web / "wheel" / "stable", version=version, tag="win_amd64")
    wheel_body = (web / "wheel" / "stable" / name).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path in ("/wheel/stable/SHA256SUMS.v2", "/wheel/stable/SHA256SUMS"):
                body = line.encode("utf-8")
            elif self.path == f"/wheel/stable/{name}":
                body = wheel_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        assert shell
        run_dir = (tmp_path / "win-mismatch").resolve()
        tool_dir = run_dir / "tools"
        mobe_dir = tool_dir / "mobe"
        bin_dir = run_dir / "bin"
        bin_dir.mkdir(parents=True)
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(mobe_dir)], check=True, timeout=60)
        if installed_version is not None:
            dist = mobe_dir / "Lib" / "site-packages" / f"mobe-{installed_version}.dist-info"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "METADATA").write_text(
                f"Metadata-Version: 2.1\nName: mobe\nVersion: {installed_version}\n",
                encoding="utf-8",
            )
        (bin_dir / "uv.cmd").write_text(
            f'@echo off\r\nif "%2"=="dir" (echo {tool_dir}& exit /b 0)\r\nexit /b 0\r\n'
        )
        home = run_dir / "home"
        home.mkdir()
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(run_dir / "config"),
            "TEMP": str(run_dir),
            "TMP": str(run_dir),
            "MOBE_TRACK": "stable",
            "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
        }
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert result.returncode != 0
        expected_msg = "Installed version mismatch" if installed_version else "Cannot read installed version"
        assert expected_msg in result.stderr
        assert not (run_dir / "config" / "mobe" / "install.json").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
