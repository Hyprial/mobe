# Real-uv tests for #2863: `uv tool install --force` removes the tool in use
# before it downloads the packages of the new one, so a download that breaks
# leaves no mobe at all.  The installers therefore install into a private folder
# first, which fills uv's cache, and only then replaces the tool, offline.
# The test site answers with "Age: 1": uv counts the age of a cached index page in
# whole seconds, so a page fetched in the same second is still fresh, and a second
# install would not ask the site again and would miss its 404.  The site notes
# every broken answer, and the test checks that uv got one (#2896).
"""Real-uv tests that a broken download leaves the installed mobe working."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from threading import Event, Thread
import time
import zipfile

import pytest

import mobe.core.app.updates as updates

ROOT = Path(__file__).resolve().parents[5]
OLD, NEW = "0.5.6.1", "0.5.6.2"

WINDOWS = sys.platform == "win32"
SHELLS = ["powershell", "pwsh"] if WINDOWS else ["sh"]


def _pack(path: Path, name: str, version: str, module: str, requires: str = "", entry: str = "") -> bytes:
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": module,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": entry,
    }
    rows = []
    for member, content in files.items():
        data = content.encode()
        digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
        rows.append(f"{member},sha256={digest},{len(data)}\n")
    files[f"{info}/RECORD"] = "".join(rows) + f"{info}/RECORD,,\n"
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
        if WINDOWS:
            tag = "win_amd64"
        self.mode = "ok"
        self.down = directory / "down"
        self.over = Event()
        self.pause_at = "/wheel/stable/SHA256SUMS"
        self.requested = Event()
        self.download = Event()
        self.download.set()
        self.broken: list[str] = []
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
                self.send_header("Age", "1")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body[:sent])
                    self.wfile.flush()

            def do_GET(self) -> None:
                if self.path == site.pause_at:
                    site.requested.set()
                    if not site.download.wait(30):
                        self._answer(503)
                        return
                mode = "cut" if site.down.exists() else site.mode
                fails = "/simple/mobedep" if mode == "404" else "/files/"
                if mode != "ok" and self.path.startswith(fails) and not self.path.endswith(".metadata"):
                    site.broken.append(self.path)
                if self.path.startswith("/simple/mobedep"):
                    self._answer(404 if mode == "404" else 200, b"" if mode == "404" else site.index())
                elif self.path.endswith(".metadata"):
                    version = OLD if OLD in self.path else NEW
                    self._answer(200, f"Metadata-Version: 2.1\nName: mobedep\nVersion: {version}\n".encode())
                elif self.path not in site.files:
                    self._answer(404)
                elif not self.path.startswith("/files/") or mode in ("ok", "404"):
                    self._answer(200, site.files[self.path])
                elif mode == "503":
                    self._answer(503)
                else:
                    body = site.files[self.path]
                    self._answer(200, body, len(body) // 2)
                    if mode == "stall":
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

    def offer(self, version: str, *, entry: str = "main") -> None:
        name = f"mobe-{version}-py3-none-{self._tag}.whl"
        body = _pack(
            self._directory / name, "mobe", version,
            "import os\nimport sys\nimport time\n\nimport mobedep\n\n\ndef main():\n"
            f"    if os.environ.get('HOLD_LIVE') == sys.prefix and mobedep.VERSION == {NEW!r}:\n"
            "        open(os.environ['PROBED'], 'x').close()\n"
            "        limit = time.monotonic() + 26\n"
            "        while not os.path.exists(os.environ['RELEASE']) and time.monotonic() < limit:\n"
            "            time.sleep(0.05)\n"
            f"    if os.environ.get('FAIL_LIVE') == sys.prefix and mobedep.VERSION == {NEW!r}:\n"
            "        open(os.environ['PROBED'], 'w').close()\n"
            "        sys.exit(1)\n"
            "    if sys.argv[1:] == ['hold']:\n"
            "        from importlib import reload\n"
            "        open(os.environ['ENTERED'], 'x').close()\n"
            "        deadline = time.monotonic() + 140\n"
            "        while not os.path.exists(os.environ['RESUME']):\n"
            "            if time.monotonic() >= deadline:\n                sys.exit(3)\n"
            "            time.sleep(0.05)\n"
            "        reload(mobedep)\n"
            "    if sys.argv[1:] == ['daemon', 'status', '--json']:\n"
            "        sys.stdin.read()\n        answer = os.environ.get('TEST_DAEMON_STATUS', '')\n"
            "        print(answer, flush=True)\n        time.sleep(60 if answer == 'hang' else 0)\n"
            "    else:\n        print('mobe', mobedep.VERSION)\n",
            f"Requires-Dist: mobedep=={version}\n", f"[console_scripts]\nmobe = mobe:{entry}\n",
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


@pytest.fixture(params=SHELLS)
def env(request: pytest.FixtureRequest, tmp_path: Path, site: _Site) -> dict[str, str]:
    """An isolated user whose ``uv`` is the real one behind a script that logs its arguments.

    With ``LOSE_CACHE`` set, that script empties uv's cache before the offline step.
    With ``LOSE_NETWORK`` set, it also breaks the downloads from there on.
    """

    real = shutil.which("uv")
    assert real, "real uv executable is required"
    home, commands = tmp_path / "home", tmp_path / "commands"
    commands.mkdir()
    home.mkdir()
    base = {name: value for name, value in os.environ.items() if not name.upper().startswith(("UV_", "MOBE_"))}
    if WINDOWS:
        base.pop("PSMODULEPATH", None)
        shell = shutil.which(request.param)
        assert shell, f"{request.param} is required"
        (commands / "uv.cmd").write_text(
            '@echo off\nif not "%1 %2"=="tool install" goto run\necho %*>>"%UV_LOG%"\n'
            'echo %*| findstr /C:"--offline" >nul\nif errorlevel 1 goto run\n'
            'if defined LOSE_CACHE rmdir /s /q "%UV_CACHE_DIR%"\nif defined LOSE_NETWORK echo down>"%LOSE_NETWORK%"\n'
            f':run\n"{real}" %*\nexit /b %ERRORLEVEL%\n'
        )
        path = os.pathsep.join([str(commands), base["PATH"]])
        base |= {"USERPROFILE": str(home), "TEMP": str(tmp_path), "TMP": str(tmp_path)}
    else:
        shell = "sh"
        shim = commands / "uv"
        shim.write_text(
            '#!/bin/sh\ncase "$*" in "tool install"*) printf "%s\\n" "$*" >> "$UV_LOG" ;; esac\n'
            'case "$*" in *--offline*)\n[ -z "${LOSE_CACHE:-}" ] || rm -rf "${UV_CACHE_DIR:?}"\n'
            '[ -z "${LOSE_NETWORK:-}" ] || echo down > "$LOSE_NETWORK" ;;\nesac\n'
            f'exec "{real}" "$@"\n'
        )
        shim.chmod(0o755)
        base, path = {}, f"{commands}:/usr/bin:/bin"
    return base | {
        "PATH": path, "HOME": str(home), "TMPDIR": str(tmp_path), "XDG_CONFIG_HOME": str(home / ".config"),
        "UV_TOOL_DIR": str(home / "tools"), "UV_TOOL_BIN_DIR": str(home / "bin"), "UV_CACHE_DIR": str(home / "cache"),
        "UV_PYTHON": sys.executable, "UV_PYTHON_DOWNLOADS": "never", "UV_DEFAULT_INDEX": f"{site.url}/simple",
        "UV_HTTP_TIMEOUT": "2", "UV_HTTP_RETRIES": "0", "UV_LOG": str(tmp_path / "uv.log"), "TEST_SHELL": shell,
        "MOBE_DL_BASE": site.url, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
    }


def _install(env: dict[str, str], directory: Path = ROOT) -> subprocess.CompletedProcess[str]:
    Path(env["UV_LOG"]).unlink(missing_ok=True)
    command = [env["TEST_SHELL"], str(directory / "install.sh")]
    if WINDOWS:
        command = [env["TEST_SHELL"], "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-File", str(directory / "install.ps1")]
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)


def _said(result: subprocess.CompletedProcess[str], text: str) -> bool:
    """Whether the installer reported ``text``; Windows PowerShell breaks long error lines."""

    return "".join(text.split()) in "".join(result.stderr.split())


def _installs(env: dict[str, str]) -> list[str]:
    return Path(env["UV_LOG"]).read_text().splitlines()


def _says(env: dict[str, str]) -> str:
    command = Path(env["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    return subprocess.run([str(command)], env=env, capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def _receipt(env: dict[str, str]) -> bytes:
    return (Path(env["XDG_CONFIG_HOME"]) / "mobe/install.json").read_bytes()


def _leftovers(env: dict[str, str]) -> list[Path]:
    places = (Path(env["UV_CACHE_DIR"]), Path(env["TMPDIR"]))
    return [found for place in places for name in ("mobe-install*", "mi-*") for found in place.glob(name)]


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
    broken = "/simple/mobedep" if mode == "404" else f"/files/mobedep-{NEW}-"
    assert any(path.startswith(broken) for path in site.broken), "uv did not ask the site"
    assert result.returncode != 0
    assert _said(result, "uv tool install failed while downloading the packages; the installed mobe was not changed")
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == receipt
    assert len(_installs(installed)) == 1
    assert _leftovers(installed) == []

    site.mode = "ok"
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    assert _says(installed) == f"mobe {NEW}"


def test_standalone_installers_embed_the_same_recovery_program():
    posix = (ROOT / "install.sh").read_text(encoding="utf-8")
    windows = (ROOT / "install.ps1").read_text(encoding="utf-8")
    script = posix.split("<<'MOBE_PUBLISH'\n", 1)[1].split("\nMOBE_PUBLISH", 1)[0]
    assert script == windows.split("$program = @'\n", 1)[1].split("\n'@", 1)[0]
    assert script.isascii()
    compile(script, "publish.py", "exec")


def test_powershell_downloads_first_and_then_replaces_offline() -> None:
    lines = [line.strip() for line in (ROOT / "install.ps1").read_text(encoding="utf-8").splitlines()]
    private = lines.index("$env:UV_TOOL_DIR = Join-Path $fetchStage 'tools'")
    download = lines.index("& uv tool install --force @pythonArgs $wheelPath")
    restored = lines.index("$env:UV_TOOL_DIR = $oldToolDirs[0]")
    in_use = lines.index("$existingToolDir = & $getToolDir")
    replace = lines.index("& uv tool install --force @pythonArgs --offline $wheelPath")
    assert private < download < restored < in_use < replace
    assert lines[private + 1] == "$env:UV_TOOL_BIN_DIR = Join-Path $fetchStage 'bin'"
    assert lines.index("$fetchStage = $newStage") == lines.index("New-Item -ItemType Directory -Path $newStage | Out-Null") + 1
    again = lines.index("& uv tool install --force @pythonArgs $wheelPath", replace)
    assert lines[again - 1] == "if (-not $installed) {"
    assert sum(line.startswith("& uv tool install") for line in lines) == 3


def test_the_tool_is_replaced_without_the_network(installed: dict[str, str]) -> None:
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    first, second = _installs(installed)
    assert "--offline" not in first
    assert "--offline" in second
    assert _says(installed) == f"mobe {NEW}"
    assert _leftovers(installed) == []
    assert result.stderr.count("is not on your PATH") <= 1


def test_a_failed_offline_step_is_repeated_with_the_network(installed: dict[str, str]) -> None:
    result = _install({**installed, "LOSE_CACHE": "1"})
    assert result.returncode == 0, result.stderr
    assert ["--offline" in line for line in _installs(installed)] == [False, True, False]
    assert _says(installed) == f"mobe {NEW}"
    assert _leftovers(installed) == []


def test_when_both_steps_fail_the_user_is_told_and_can_run_it_again(installed: dict[str, str], site: _Site) -> None:
    receipt = _receipt(installed)
    result = _install({**installed, "LOSE_CACHE": "1", "LOSE_NETWORK": str(site.down)})
    assert result.returncode != 0
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"
    assert _said(result, "the installed mobe was not changed")
    assert len(_installs(installed)) == 3
    assert _leftovers(installed) == []

    site.down.unlink()
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    assert _says(installed) == f"mobe {NEW}"


@pytest.mark.parametrize("setting", ["environment", "uv.toml"])
def test_a_user_without_a_cache_installs_directly(installed: dict[str, str], setting: str) -> None:
    if setting == "environment":
        installed["UV_NO_CACHE"] = "1"
    else:
        config = Path(installed["XDG_CONFIG_HOME"]) / "uv/uv.toml"
        config.parent.mkdir(parents=True)
        config.write_text("no-cache = true\n")
        if WINDOWS:
            installed["UV_CONFIG_FILE"] = str(config)
    result = _install(installed)
    assert result.returncode == 0, result.stderr
    assert len(_installs(installed)) == 1
    assert _says(installed) == f"mobe {NEW}"


@pytest.mark.parametrize("without_cache", [False, True])
def test_unusable_candidate_preserves_public_command_and_receipt(installed, site, without_cache):
    if without_cache:
        installed["UV_NO_CACHE"] = "1"
    receipt = _receipt(installed)
    site.offer(NEW, entry="absent")
    result = _install(installed)
    assert result.returncode != 0
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"

    site.offer(NEW)
    retried = _install(installed)
    assert retried.returncode == 0, retried.stderr
    assert _says(installed) == f"mobe {NEW}"


def test_track_confirmed_during_download_discards_the_old_candidate(installed, site):
    original = (Path(installed["UV_TOOL_DIR"]) / "mobe").stat()
    site.requested.clear()
    site.download.clear()
    with ThreadPoolExecutor(max_workers=1) as workers:
        installer = workers.submit(_install, installed)
        try:
            assert site.requested.wait(20)
            assert updates.write_receipt_track("nightly", installed).track == "nightly"
            confirmed = _receipt(installed)
        finally:
            site.download.set()
        result = installer.result(timeout=90)
    assert result.returncode != 0
    assert _said(result, "Installation changed during download")
    assert _receipt(installed) == confirmed
    assert os.path.samestat(original, (Path(installed["UV_TOOL_DIR"]) / "mobe").stat())
    assert _says(installed) == f"mobe {OLD}"


@pytest.mark.parametrize("phase", ["manifest", "packages", "legacy", "generation"])
def test_round_trip_track_edit_invalidates_the_waiting_installer(installed, site, phase):
    original = (Path(installed["UV_TOOL_DIR"]) / "mobe").stat()
    if phase == "legacy":
        path = updates.receipt_path(installed)
        raw = json.loads(_receipt(installed))
        raw["install"]["track"] = "nightly"
        path.write_bytes(json.dumps(raw, separators=(",", ":")).encode())
        assert not path.with_name(".track-generation").exists()
    else:
        assert updates.write_receipt_track("nightly", installed).track == "nightly"
    before = _receipt(installed)
    if phase == "packages":
        site.pause_at = f"/files/mobedep-{NEW}-py3-none-any.whl"
    site.requested.clear()
    site.download.clear()
    with ThreadPoolExecutor(max_workers=1) as workers:
        installer = workers.submit(_install, installed | {"UV_HTTP_TIMEOUT": "45"})
        try:
            assert site.requested.wait(35)
            path = updates.receipt_path(installed)
            if phase == "legacy":
                for track in ("stable", "nightly"):
                    saved = path.with_name("old-writer")
                    saved.write_bytes(before.replace(b'"track":"nightly"', f'"track":"{track}"'.encode()))
                    os.replace(saved, path)
                    assert json.loads(_receipt(installed))["install"]["track"] == track
            elif phase == "generation":
                path.with_name(".track-generation").write_text(json.dumps("a" * 32) + "\n", encoding="utf-8")
            else:
                assert updates.write_receipt_track("stable", installed).track == "stable"
                assert updates.write_receipt_track("nightly", installed).track == "nightly"
            assert _receipt(installed) == before
        finally:
            site.download.set()
        result = installer.result(timeout=90)
    assert result.returncode != 0
    assert _said(result, "Installation changed during download")
    assert _receipt(installed) == before
    assert os.path.samestat(original, (Path(installed["UV_TOOL_DIR"]) / "mobe").stat())
    assert _says(installed) == f"mobe {OLD}"
    retry = _install(installed)
    assert retry.returncode == 0, retry.stderr
    assert _says(installed) == f"mobe {NEW}"


def test_live_version_command_outlives_its_probe_helper(installed, tmp_path):
    filename = "install.ps1" if WINDOWS else "install.sh"
    script = (ROOT / filename).read_text(encoding="utf-8")
    boundary = '                check_tool(live, parse(proposed)["installed_version"]'
    start = "def decide(state):"
    assert script.count(boundary) == script.count(start) == 1
    fault = """
                def interrupt():
                    while not Path(os.environ["PROBED"]).exists():
                        time.sleep(0.02)
                    os._exit(71)
                threading.Thread(target=interrupt, daemon=True).start()
"""
    script = script.replace(boundary, fault + boundary)
    script = script.replace(start, start + '\n    Path(os.environ["DECIDING"]).touch()')
    (tmp_path / filename).write_text(script, encoding="utf-8")
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    original = live.stat()
    receipt = _receipt(installed)
    reached, release, deciding = tmp_path / "reached", tmp_path / "release", tmp_path / "deciding"
    with ThreadPoolExecutor(max_workers=1) as workers:
        installer = workers.submit(_install, installed | {
            "HOLD_LIVE": str(live), "PROBED": str(reached), "RELEASE": str(release), "DECIDING": str(deciding),
        }, tmp_path)
        try:
            deadline = time.monotonic() + 45
            while not deciding.exists() and not installer.done() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert reached.exists() and deciding.exists()
            time.sleep(1)
            assert not installer.done() and not os.path.samestat(original, live.stat())
        finally:
            release.touch()
        assert installer.result(timeout=25).returncode != 0
    assert os.path.samestat(original, live.stat())
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"


def test_recovery_waits_for_the_interrupted_publishers_live_probe(installed, tmp_path):
    filename = "install.ps1" if WINDOWS else "install.sh"
    script = (ROOT / filename).read_text(encoding="utf-8")
    boundary = "            protect_entry(state)"
    start = "            raw = decide(state)"
    assert script.count(boundary) == script.count(start) == 1
    fault = """
            def interrupt():
                while not Path(os.environ["PROBED"]).exists():
                    time.sleep(0.02)
                os._exit(71)
            threading.Thread(target=interrupt, daemon=True).start()
"""
    script = script.replace(boundary, fault + boundary)
    script = script.replace(start, '            Path(os.environ["RECOVERING"]).touch()\n' + start)
    (tmp_path / filename).write_text(script, encoding="utf-8")
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    original = live.stat()
    receipt = _receipt(installed)
    reached, release, recovering = tmp_path / "reached", tmp_path / "release", tmp_path / "recovering"
    try:
        result = _install(installed | {
            "HOLD_LIVE": str(live), "PROBED": str(reached), "RELEASE": str(release),
        }, tmp_path)
        assert reached.exists() and result.returncode != 0, result.stderr
        candidate = live.stat()
        assert not os.path.samestat(candidate, original)
        with ThreadPoolExecutor(max_workers=1) as workers:
            try:
                reader = workers.submit(_says, installed | {"RECOVERING": str(recovering), "UV_OFFLINE": "1"})
                until = time.monotonic() + 12
                while not recovering.exists() and not reader.done() and time.monotonic() < until:
                    time.sleep(0.05)
                assert recovering.exists()
                time.sleep(1)
                assert not reader.done() and os.path.samestat(candidate, live.stat())
            finally:
                release.touch()
            assert reader.result(timeout=25) == f"mobe {OLD}"
    finally:
        release.touch()
    assert os.path.samestat(original, live.stat())
    assert _receipt(installed) == receipt


def test_failed_live_check_rolls_back_before_publishing(installed, tmp_path):
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    probed = tmp_path / "reached"
    receipt = _receipt(installed)
    result = _install(installed | {"FAIL_LIVE": str(live), "PROBED": str(probed)})
    assert probed.exists()
    assert result.returncode != 0
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == receipt
    assert _install(installed).returncode == 0
    assert _says(installed) == f"mobe {NEW}"


def test_upgrade_lock_excludes_an_installer(installed):
    receipt = _receipt(installed)
    lock = Path(installed["XDG_CONFIG_HOME"]) / "mobe/.upgrade.lock"
    with lock.open("a+b") as held:
        if WINDOWS:
            import msvcrt

            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        result = _install(installed)
    assert result.returncode != 0
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == receipt
    assert _install(installed).returncode == 0


def test_existing_tool_with_damaged_uv_receipt_is_left_in_place(installed):
    record = Path(installed["UV_TOOL_DIR"]) / "mobe/uv-receipt.toml"
    record.write_text("invalid")
    previous = _receipt(installed)
    result = _install(installed)
    assert result.returncode != 0
    assert record.read_text() == "invalid"
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == previous


def test_public_command_replaced_by_someone_else_is_untouched(installed):
    public = Path(installed["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    receipt = _receipt(installed)
    public.unlink()
    public.write_bytes(b"another command")
    result = _install(installed)
    assert result.returncode != 0
    assert public.read_bytes() == b"another command"
    assert _receipt(installed) == receipt


def test_previous_receipt_version_must_match_the_live_tool(installed):
    receipt = _receipt(installed).replace(OLD.encode(), b"0.4.0.1")
    (Path(installed["XDG_CONFIG_HOME"]) / "mobe/install.json").write_bytes(receipt)
    result = _install(installed)
    assert result.returncode != 0
    assert _says(installed) == f"mobe {OLD}"
    assert _receipt(installed) == receipt


def _interrupt_installation(installed, tmp_path, point, *, interrupt_finish=False):
    filename = "install.ps1" if WINDOWS else "install.sh"
    script = (ROOT / filename).read_text(encoding="utf-8")
    boundary = {
        "before-protection": "protect_entry(state)",
        "protected": "protect_entry(state)",
        "between": "live.rename(backup)",
        "switched": "recheck(state)",
        "checked": "publish_receipt(state)",
        "published": "publish_receipt(state)",
        "write-failed": "publish_receipt(state)",
    }[point]
    marker = tmp_path / "interrupted"
    if interrupt_finish:
        clear = "        pending.unlink()"
        assert script.count(clear) == 1
        script = script.replace(clear, clear + "\n        os._exit(72)")
    lines = script.splitlines()
    matching = [index for index, line in enumerate(lines) if line.strip() == boundary]
    assert len(matching) == 1, "cannot prove the requested interruption"
    index = matching[0]
    indent = lines[index].removesuffix(boundary)
    offset = int(point in ("protected", "between", "published"))
    lines[index + offset:index + offset] = [
        indent + "Path(os.environ['INTERRUPTION']).touch()",
        indent + ("raise OSError('cannot publish')" if point == "write-failed" else "os._exit(71)"),
    ]
    (tmp_path / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")
    receipt = _receipt(installed)
    result = _install(installed | {"INTERRUPTION": str(marker)}, tmp_path)
    assert marker.exists(), result.stderr
    assert result.returncode != 0
    return receipt


@pytest.mark.parametrize("point", ["protected", "published"])
@pytest.mark.parametrize("legacy", [False, True])
def test_track_requested_before_offline_recovery(installed, tmp_path, point, legacy):
    _interrupt_installation(installed, tmp_path, point)
    path = updates.receipt_path(installed)
    current = path.read_bytes()
    saved = json.loads(current)
    expected = OLD if point == "protected" else NEW
    assert saved["install"]["installed_version"] == expected
    assert saved["install"]["track"] == "stable"
    if legacy:
        saved["install"]["track"] = "nightly"
        current = json.dumps(saved, indent=2, sort_keys=True).encode()
        with (tmp_path / "confirmed.json").open("xb") as output:
            output.write(current)
        os.replace(tmp_path / "confirmed.json", path)
    else:
        with pytest.raises(OSError, match="(?i)recover"):
            updates.write_receipt_track("nightly", installed)
    assert path.read_bytes() == current
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    assert _says(offline) == f"mobe {expected}"
    assert path.read_bytes() == current
    if not legacy:
        assert updates.write_receipt_track("nightly", installed).track == "nightly"
    assert _says(offline) == f"mobe {expected}"
    assert json.loads(path.read_bytes())["install"] == {**saved["install"], "track": "nightly"}


def test_recovery_cannot_treat_another_digest_as_a_track_edit(installed, tmp_path):
    _interrupt_installation(installed, tmp_path, "switched")
    path = updates.receipt_path(installed)
    changed = json.loads(path.read_bytes())
    changed["install"].update(track="nightly", wheel_sha256="ab" * 32)
    invalid = json.dumps(changed, sort_keys=True).encode()
    path.write_bytes(invalid)
    public = Path(installed["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    result = subprocess.run([str(public)], env=installed, timeout=30, capture_output=True)
    assert result.returncode != 0
    assert path.read_bytes() == invalid


def test_unprotected_pending_installation_can_recover_before_downloading(installed, tmp_path):
    record = updates.receipt_path(installed)
    marker = record.with_name(".recovery-pending")
    previous = _interrupt_installation(installed, tmp_path, "before-protection")
    assert marker.is_file()
    with pytest.raises(OSError, match="(?i)recover"):
        updates.write_receipt_track("nightly", installed)
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    assert _says(offline) == f"mobe {OLD}"
    assert record.read_bytes() == previous
    assert _install(offline).returncode != 0
    assert not marker.exists() and record.read_bytes() == previous
    assert updates.write_receipt_track("nightly", installed).track == "nightly"
    assert _says(offline) == f"mobe {OLD}"


def test_upgrade_retries_after_interrupted_entry_restoration(installed, tmp_path):
    receipt = _interrupt_installation(installed, tmp_path, "switched", interrupt_finish=True)
    public = Path(installed["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    config = updates.receipt_path(installed).parent
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    command = [str(public), "daemon", "upgrade"]
    interrupted = subprocess.run(command, env=offline, capture_output=True, timeout=30)
    assert interrupted.returncode != 0
    assert not (config / ".recovery-pending").exists()
    assert (config / ".recovery-delegate").exists()
    resumed = subprocess.run(command, env=offline, capture_output=True, text=True, timeout=30)
    assert resumed.returncode == 0, resumed.stderr
    assert resumed.stdout.strip() == f"mobe {OLD}"
    if not WINDOWS:
        assert public.is_symlink()
        assert not (config / ".recovery-delegate").exists()
    assert _receipt(installed) == receipt
    assert _says(offline) == f"mobe {OLD}"
    assert _install(installed).returncode == 0
    assert _says(installed) == f"mobe {NEW}"


def test_first_recovery_refuses_upgrade_without_preventing_a_later_retry(installed, tmp_path):
    old = _interrupt_installation(installed, tmp_path, "switched")
    public = Path(installed["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    result = subprocess.run([str(public), "daemon", "upgrade"], env=offline, timeout=30, capture_output=True)
    assert result.returncode != 0 and b"retry" in result.stderr.lower()
    assert old == _receipt(installed)
    assert not updates.receipt_path(installed).with_name(".recovery-pending").exists()
    assert _says(offline) == f"mobe {OLD}"
    assert _install(installed).returncode == 0
    assert _says(installed) == f"mobe {NEW}"


@pytest.mark.parametrize("variable", ["MOBE_HOME", "HARNESS_STATE_DIR"])
def test_user_data_nested_inside_a_tool_blocks_publication(installed, variable):
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    data = live / "my-data"
    data.mkdir()
    (data / "keep").write_bytes(b"local-history")
    receipt = _receipt(installed)
    result = _install(installed | {variable: str(data)})
    assert result.returncode != 0
    assert (data / "keep").read_bytes() == b"local-history"
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"


def test_missing_live_directory_with_a_receipt_cannot_become_a_first_install(installed, tmp_path):
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    receipt = _receipt(installed)
    live.rename(tmp_path / "held")
    result = _install(installed)
    assert result.returncode != 0 and not live.exists()
    assert _receipt(installed) == receipt
    assert (tmp_path / "held" / "uv-receipt.toml").is_file()


@pytest.mark.skipif(not WINDOWS, reason="Windows locks a byte range at the current offset")
def test_recovery_locks_start_at_zero_even_if_not_empty(installed):
    receipt = _receipt(installed)
    lock = Path(installed["XDG_CONFIG_HOME"]) / "mobe/.upgrade.lock"
    lock.write_bytes(b"not-empty")
    import msvcrt

    with lock.open("r+b") as owner:
        msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
        assert _install(installed).returncode != 0
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"


def test_live_recovery_user_prevents_an_installer_switch(installed):
    receipt = _receipt(installed)
    directory = Path(installed["XDG_CONFIG_HOME"]) / "mobe/.recovery-users"
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / ("0" * 32 + ".lock")).open("a+b") as held:
        if WINDOWS:
            import msvcrt

            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        result = _install(installed)
    assert result.returncode != 0
    assert _receipt(installed) == receipt
    assert _says(installed) == f"mobe {OLD}"
    assert _install(installed).returncode == 0
    assert _says(installed) == f"mobe {NEW}"


def test_recovery_command_keeps_its_environment_during_a_competing_install(installed, tmp_path):
    original = (Path(installed["UV_TOOL_DIR"]) / "mobe").stat()
    receipt = _interrupt_installation(installed, tmp_path, "checked")
    entered, resume = tmp_path / "entered", tmp_path / "resume"
    public = Path(installed["UV_TOOL_BIN_DIR"]) / ("mobe.exe" if WINDOWS else "mobe")
    offline = installed | {
        "UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1",
        "ENTERED": str(entered), "RESUME": str(resume),
    }
    with ThreadPoolExecutor(max_workers=1) as workers:
        reader = workers.submit(
            subprocess.run, [str(public), "hold"], env=offline, capture_output=True, text=True, timeout=170,
        )
        try:
            deadline = time.monotonic() + 30
            while not reader.done() and not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert entered.exists()
            assert _install(installed).returncode != 0
            assert _receipt(installed) == receipt
            assert os.path.samestat(original, (Path(installed["UV_TOOL_DIR"]) / "mobe").stat())
        finally:
            resume.touch()
        result = reader.result(timeout=20)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f"mobe {OLD}"
    assert _install(installed).returncode == 0
    assert _says(installed) == f"mobe {NEW}"


def test_installer_recovers_even_when_the_index_cannot_be_reached(installed, tmp_path):
    live = Path(installed["UV_TOOL_DIR"]) / "mobe"
    original = live.stat()
    receipt = _interrupt_installation(installed, tmp_path, "switched")
    assert not os.path.samestat(live.stat(), original)
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    assert _install(offline).returncode != 0
    assert os.path.samestat(live.stat(), original)
    assert _receipt(installed) == receipt
    assert _says(offline) == f"mobe {OLD}"


@pytest.mark.parametrize("point", [
    "protected", *(["between"] if WINDOWS else []), "switched", "checked", "published", "write-failed",
])
def test_public_entry_recovers_locally_before_any_retry(installed, site, tmp_path, point):
    receipt = _interrupt_installation(installed, tmp_path, point)
    site.mode = "503"
    offline = installed | {"UV_OFFLINE": "1", "MOBE_DL_BASE": "http://127.0.0.1:1"}
    expected = NEW if point == "published" else OLD
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(_says, [offline, offline])) == [f"mobe {expected}"] * 2
    assert _says(offline) == f"mobe {expected}"
    if point == "published":
        assert _receipt(installed) != receipt
    else:
        assert _receipt(installed) == receipt
    if point == "checked":
        record = Path(installed["XDG_CONFIG_HOME"]) / "mobe/install.json"
        changed = receipt.replace(b"stable", b"nightly")
        assert changed != receipt
        record.write_bytes(changed)
        assert _says(offline) == f"mobe {OLD}"
        assert record.read_bytes() == changed
    site.mode = "ok"
    retry = _install(installed)
    assert retry.returncode == 0, retry.stderr
    assert _says(installed) == f"mobe {NEW}"
