# Real-uv tests for #2863: `uv tool install --force` removes the tool in use
# before it downloads the packages of the new one, so a download that breaks
# leaves no mobe at all.  The installers therefore install into a private folder
# first, which fills uv's cache, and only then replaces the tool, offline.
"""Real-uv tests that a broken download leaves the installed mobe working."""

from __future__ import annotations

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from threading import Event, Thread
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[5]
OLD, NEW = "0.5.6.1", "0.5.6.2"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh requires a POSIX host")


def _pack(path: Path, name: str, version: str, module: str, requires: str = "", entry: str = "") -> bytes:
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": module,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": entry,
        f"{info}/RECORD": "",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for member, text in files.items():
            archive.writestr(member, text)
    return path.read_bytes()


class _Site:
    """The mobe download site and a package index, which can break in several ways."""

    def __init__(self, directory: Path) -> None:
        system, machine = platform.system(), platform.machine()
        tag = f"macosx_13_0_{machine}" if system == "Darwin" else f"manylinux_2_17_{machine}"
        self.mode = "ok"
        self.over = Event()
        self.files: dict[str, bytes] = {}
        self._tag = tag
        self._directory = directory
        for version in (OLD, NEW):
            name = f"mobedep-{version}-py3-none-any.whl"
            self.files[f"/files/{name}"] = _pack(
                directory / name, "mobedep", version, f"VERSION = {version!r}\nPAD = '{os.urandom(300_000).hex()}'\n"
            )
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def _answer(self, status: int, body: bytes = b"", sent: int | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body[:sent])
                    self.wfile.flush()

            def do_GET(self) -> None:
                if self.path.startswith("/simple/mobedep"):
                    self._answer(404 if site.mode == "404" else 200, b"" if site.mode == "404" else site.index())
                elif self.path.endswith(".metadata"):
                    version = OLD if OLD in self.path else NEW
                    self._answer(200, f"Metadata-Version: 2.1\nName: mobedep\nVersion: {version}\n".encode())
                elif self.path not in site.files:
                    self._answer(404)
                elif not self.path.startswith("/files/") or site.mode in ("ok", "404"):
                    self._answer(200, site.files[self.path])
                elif site.mode == "503":
                    self._answer(503)
                else:
                    body = site.files[self.path]
                    self._answer(200, body, len(body) // 2)
                    if site.mode == "stall":
                        site.over.wait(10)
                    self.close_connection = True

            do_HEAD = do_GET

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def index(self) -> bytes:
        return "".join(
            f'<a href="{path}#sha256={sha256(body).hexdigest()}" data-core-metadata="true">{path.rpartition("/")[2]}</a>'
            for path, body in self.files.items() if path.startswith("/files/")
        ).encode()

    def offer(self, version: str) -> None:
        name = f"mobe-{version}-py3-none-{self._tag}.whl"
        body = _pack(
            self._directory / name, "mobe", version,
            "import mobedep\n\n\ndef main():\n    print('mobe', mobedep.VERSION)\n",
            f"Requires-Dist: mobedep=={version}\n", "[console_scripts]\nmobe = mobe:main\n",
        )
        self.files[f"/wheel/stable/{name}"] = body
        self.files["/wheel/stable/SHA256SUMS"] = f"{sha256(body).hexdigest()}  {name}\n".encode()

    def close(self) -> None:
        self.over.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3)


@pytest.fixture
def site(tmp_path: Path):
    found = _Site(tmp_path / "site")
    yield found
    found.close()


@pytest.fixture
def env(tmp_path: Path, site: _Site) -> dict[str, str]:
    """An isolated user whose ``uv`` is the real one behind a script that logs its arguments."""

    real = shutil.which("uv")
    assert real, "real uv executable is required"
    home, commands = tmp_path / "home", tmp_path / "commands"
    commands.mkdir()
    home.mkdir()
    shim = commands / "uv"
    shim.write_text(
        '#!/bin/sh\ncase "$*" in "tool install"*) printf "%s\\n" "$*" >> "$UV_LOG" ;; esac\n'
        'case "$*" in *--offline*) [ -z "${FAIL_OFFLINE:-}" ] || exit 9 ;; esac\n'
        f'exec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    return {
        "PATH": f"{commands}:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(tmp_path),
        "UV_TOOL_DIR": str(home / "tools"), "UV_TOOL_BIN_DIR": str(home / "bin"), "UV_CACHE_DIR": str(home / "cache"),
        "UV_PYTHON": sys.executable, "UV_PYTHON_DOWNLOADS": "never", "UV_DEFAULT_INDEX": f"{site.url}/simple",
        "UV_HTTP_TIMEOUT": "2", "UV_HTTP_RETRIES": "0", "UV_LOG": str(tmp_path / "uv.log"),
        "MOBE_DL_BASE": site.url, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
    }


def _install(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    Path(env["UV_LOG"]).unlink(missing_ok=True)
    return subprocess.run(["sh", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=60)


def _installs(env: dict[str, str]) -> list[str]:
    return Path(env["UV_LOG"]).read_text().splitlines()


def _says(env: dict[str, str]) -> str:
    command = Path(env["UV_TOOL_BIN_DIR"]) / "mobe"
    return subprocess.run([str(command)], capture_output=True, text=True, check=True, timeout=15).stdout.strip()


def _receipt(env: dict[str, str]) -> bytes:
    return (Path(env["HOME"]) / ".config/mobe/install.json").read_bytes()


def _leftovers(env: dict[str, str]) -> list[Path]:
    return [*Path(env["UV_CACHE_DIR"]).glob("mobe-install.*"), *Path(env["TMPDIR"]).glob("mobe-install.*")]


@pytest.fixture
def installed(env: dict[str, str], site: _Site) -> dict[str, str]:
    site.offer(OLD)
    result = _install(env)
    assert result.returncode == 0, result.stderr
    assert _says(env) == f"mobe {OLD}"
    site.offer(NEW)
    return env


@pytest.mark.parametrize("mode", ["cut", "stall", "503", "404"])
def test_a_broken_download_leaves_the_old_mobe_working(installed: dict[str, str], site: _Site, mode: str) -> None:
    receipt = _receipt(installed)
    site.mode = mode
    result = _install(installed)
    assert result.returncode != 0
    assert "uv tool install failed" in result.stderr
    assert "the installed mobe was not changed" in result.stderr
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == receipt
    assert len(_installs(installed)) == 1
    assert _leftovers(installed) == []

    site.mode = "ok"
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    assert _says(installed) == f"mobe {NEW}"


def test_powershell_downloads_first_and_replaces_offline_once() -> None:
    lines = [line.strip() for line in (ROOT / "install.ps1").read_text(encoding="utf-8").splitlines()]
    private = lines.index("$env:UV_TOOL_DIR = Join-Path $fetchStage 'tools'")
    download = lines.index("& uv tool install --force @pythonArgs $wheelPath")
    restored = lines.index("$env:UV_TOOL_DIR = $oldToolDirs[0]")
    in_use = lines.index("$existingToolDir = & $getToolDir")
    replace = lines.index("& uv tool install --force @pythonArgs @offlineArgs $wheelPath")
    assert private < download < restored < in_use < replace
    assert lines[private + 1] == "$env:UV_TOOL_BIN_DIR = Join-Path $fetchStage 'bin'"
    assert "if ($fetchStage) { $offlineArgs = @('--offline') }" in lines
    assert sum(line.startswith("& uv tool install") for line in lines) == 2


def test_the_tool_is_replaced_without_the_network(installed: dict[str, str]) -> None:
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    first, second = _installs(installed)
    assert "--offline" not in first
    assert "--offline" in second
    assert _says(installed) == f"mobe {NEW}"
    assert _leftovers(installed) == []
    assert result.stderr.count("is not on your PATH") <= 1
    assert "mobe-install." not in result.stderr


def test_a_failed_replacement_is_not_repeated(installed: dict[str, str]) -> None:
    result = _install({**installed, "FAIL_OFFLINE": "1"})
    assert result.returncode != 0
    assert "uv tool install failed" in result.stderr
    assert "the installed mobe was not changed" not in result.stderr
    assert len(_installs(installed)) == 2
    assert _leftovers(installed) == []


@pytest.mark.parametrize("setting", ["environment", "uv.toml"])
def test_a_user_without_a_cache_installs_directly(installed: dict[str, str], setting: str) -> None:
    if setting == "environment":
        installed["UV_NO_CACHE"] = "1"
    else:
        config = Path(installed["HOME"]) / ".config/uv/uv.toml"
        config.parent.mkdir(parents=True)
        config.write_text("no-cache = true\n")
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    assert len(_installs(installed)) == 1
    assert _says(installed) == f"mobe {NEW}"
