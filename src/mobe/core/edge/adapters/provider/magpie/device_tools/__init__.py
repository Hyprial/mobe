"""Device-local CLI checks and a single bounded, opt-in Magpie download per daemon.

APPROVED_DOWNLOADS is written out on purpose: a change of VERSION or RELEASES stays manual-only
until the terms of the new files are checked (contract/identity/device-tools.md).

Which folders others can write to is decided by others_can_write; the rule is in the file header
of mobe/kernel/impl/manysys/fs/account.py. A refused folder is never changed here.

The body is read with read1, so a slow line hands control back after each packet and cancel and
the time limit are seen. At each 30 second checkpoint the download ends as ``slow`` when the
missing bytes cannot arrive before the limit at the speed of those 30 seconds.
Both are checked once more after the body has ended. Cancel during connecting or reading the
response headers waits for that step's own timeout.

A process that stops mid-download leaves a staging folder; a later install removes it. The clean-up
touches only this user's folders with the exact name pattern that are older than 15 minutes. If the
computer slept during a download, at worst that download fails and can be tried again. The earlier
prefix ``.mobe-`` was never offered to users, so nothing looks for it.
"""

import errno
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import current_uid, mark_executable, others_can_write, posix_metadata_enforced

TOOLS = ("magpie", "codex", "claude", "pi", "agy")
VERSION = "0.1.7042"
RELEASES = {
    "linux-amd64": (112337058, "28a9669f5f30f810537a4ed44d955d4249f63a786fba15d2af8b7a7668147cb5"),
    "linux-arm64": (103219362, "5db26eccb4425484d88f9f909147e8493383f4bce11055919d8705733e8ed411"),
    "darwin-amd64": (113876768, "edc04d793ba001e7559e1a18e44f8f3bdb22e9f795a2b17bc23cdd043d1afd8e"),
    "darwin-arm64": (105395586, "521b52a921af043535179706e18e7948761d855a56e2d2bed8c2491a2bc41fbd"),
}
APPROVED_DOWNLOADS: frozenset[tuple[str, str, str]] = frozenset({
    ("0.1.7042", "linux-amd64", "28a9669f5f30f810537a4ed44d955d4249f63a786fba15d2af8b7a7668147cb5"),
    ("0.1.7042", "linux-arm64", "5db26eccb4425484d88f9f909147e8493383f4bce11055919d8705733e8ed411"),
    ("0.1.7042", "darwin-amd64", "edc04d793ba001e7559e1a18e44f8f3bdb22e9f795a2b17bc23cdd043d1afd8e"),
    ("0.1.7042", "darwin-arm64", "521b52a921af043535179706e18e7948761d855a56e2d2bed8c2491a2bc41fbd"),
})
TERMINAL = ("installed", "failed", "canceled")
DOWNLOAD_SECONDS = 600
CHECKPOINT_SECONDS = 30
STAGING_PREFIX = ".mobe-magpie-"
STAGING = re.compile(re.escape(STAGING_PREFIX) + r"[a-z0-9_]{8}")
LEFTOVER_SECONDS = 900


def release():
    arch = platform.machine().lower()
    cpu = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
    asset = platform.system().lower() + "-" + cpu
    if asset in RELEASES and (VERSION, asset, RELEASES[asset][1]) in APPROVED_DOWNLOADS:
        return asset, *RELEASES[asset]
    return None


def destination():
    if not posix_metadata_enforced() or current_uid() == 0:
        return None
    home = Path.home()
    folder = home / ".local" / "bin"
    if str(folder) not in os.get_exec_path():
        return None
    try:
        for path in (home, home / ".local", folder):
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != current_uid() or others_can_write(path, info):
                return None
        target = folder / "magpie"
        if os.access(folder, os.W_OK) and not os.path.lexists(target):
            return target
    except OSError:
        pass
    return None


def remove_leftovers(folder: Path):
    """Remove this user's staging folders that no running download can still own."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in filter(STAGING.fullmatch, names):
        stage = folder / name
        try:
            info = stage.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != current_uid()
                    or time.time() - info.st_mtime < LEFTOVER_SECONDS):
                continue
            content = os.listdir(stage)
            if content == ["magpie"] and stat.S_ISREG((stage / "magpie").lstat().st_mode):
                (stage / "magpie").unlink()
            stage.rmdir()
        except OSError:
            continue


def resolve(tool):
    if tool not in TOOLS:
        raise ValueError
    path = os.pathsep.join(item for item in os.get_exec_path() if os.path.isabs(item))
    return shutil.which(tool, path=path) if path else None


def read(executable, *args, environment=None):
    result = subprocess.run(
        [executable, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=4, check=True, env={**(os.environ if environment is None else environment), "NO_COLOR": "1"},
    )
    return result.stdout[:512].decode("utf-8", "replace").strip()


def version_in(output):
    match = re.search(r"(?<![\d.])(\d{1,5}\.\d{1,5}\.\d{1,6})(?![\d.-])", output)
    return match[1] if match else None


def read_tool_version(executable, environment):
    """The version a program reports about itself, or None when it does not answer with one."""
    try:
        return version_in(read(executable, "--version", environment=environment))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def compatibility(tool, version):
    return "unknown"


def inspect(tool):
    row = dict(tool=tool, state="failed", compatibility="unknown",
               service="unknown" if tool == "magpie" else "on-demand",
               version="", automatic=False, platform=platform.system() + "/" + platform.machine())
    try:
        executable = resolve(tool)
        if executable is None:
            automatic = tool == "magpie" and release() is not None and destination() is not None
            return {**row, "state": "missing", "automatic": automatic}
        output = read(executable, "--version")
        version = version_in(output)
        if version is None and tool == "magpie":
            match = (re.fullmatch(r"magpie ([\w.+-]{1,64})", output)
                     or re.fullmatch(r"(\d{1,5}\.\d{1,5}\.\d{1,6}(?:-[\w.+-]{1,32})?)", output))
            version = match[1] if match else None
        if version:
            row.update(state="installed", version=version, compatibility=compatibility(tool, version))
        if tool == "magpie":
            line = read(executable, "daemon", "status").partition("\n")[0]
            if "the magpie service is running" in line:
                row["service"] = "running"
            elif "the magpie service is not running" in line:
                row["service"] = "stopped"
            elif "the magpie service isn't installed" in line:
                row["service"] = "unregistered"
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return row


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.netloc != "release-assets.githubusercontent.com":
            raise ValueError
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(asset, proxy=None):
    build = release()
    if not build or build[0] != asset:
        raise ValueError
    url = f"https://github.com/yetone/magpie-releases/releases/download/v{VERSION}/magpie-cli-{asset}"
    handlers = (ReleaseRedirect(), *([proxy()] if proxy else []))
    return urllib.request.build_opener(*handlers).open(url, timeout=10)


def write_failure(error):
    """Name the reason a write or publish error maps to without echoing the error text."""
    if error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
        return "space"
    if error.errno in {errno.EACCES, errno.EPERM, errno.EEXIST}:
        return "destination"
    return "disk"


class Install:
    def __init__(self, shutdown: threading.Event, proxy: Callable | None = None):
        self.shutdown = shutdown
        self.proxy = proxy
        self.lock = threading.Lock()
        self.token = uuid4().hex
        self.phase = "starting"
        self.reason = ""
        self.failure = ""
        self.received = 0
        self.total = 0
        self.stopping = False

    def snapshot(self):
        with self.lock:
            return dict(operationId=self.token, phase=self.phase, received=self.received,
                        total=self.total, reason=self.reason)

    def cancel(self):
        with self.lock:
            if self.phase not in TERMINAL:
                self.stopping = True

    def progress(self, phase, received):
        with self.lock:
            if self.stopping or self.shutdown.is_set():
                raise InterruptedError
            self.phase = phase
            self.received = received

    def receive(self, asset, size, file, digest):
        """Store the body and return its length; ``self.failure`` names what went wrong."""
        received = marked = 0
        mark = time.monotonic()
        deadline = mark + DOWNLOAD_SECONDS
        self.failure = "download"
        with download(asset, self.proxy) as stream:
            read = getattr(stream, "read1", stream.read)
            self.failure = "disk"
            with file.open("xb") as output:
                while True:
                    self.failure = "download"
                    chunk = read(128 * 1024)
                    if not chunk:
                        self.failure = "disk"
                        break
                    received += len(chunk)
                    if received > size:
                        raise ValueError
                    self.failure = "disk"
                    output.write(chunk)
                    digest.update(chunk)
                    self.progress("downloading", received)
                    now = time.monotonic()
                    checkpoint = now - mark >= CHECKPOINT_SECONDS
                    rate = (received - marked) / (now - mark) if checkpoint else 0
                    if now >= deadline or checkpoint and rate * (deadline - now) < size - received:
                        self.failure = "slow"
                        raise TimeoutError
                    if checkpoint:
                        mark, marked = now, received
        if received < size:
            self.failure = "download"
            raise ValueError
        self.progress("downloading", received)
        if time.monotonic() >= deadline:
            self.failure = "slow"
            raise TimeoutError
        return received

    def run(self):
        self.failure = "destination"
        try:
            target = destination()
            build = release()
            if not target or not build or resolve("magpie"):
                raise ValueError
            asset, size, expected = build
            with self.lock:
                self.total = size
            remove_leftovers(target.parent)
            digest = sha256()
            self.failure = "disk"
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=STAGING_PREFIX) as stage:
                file = Path(stage) / "magpie"
                self.progress("downloading", 0)
                received = self.receive(asset, size, file, digest)
                self.progress("verifying", received)
                self.failure = "integrity"
                if received != size or digest.hexdigest() != expected:
                    raise ValueError
                self.failure = "destination"
                self.progress("publishing", received)
                if target != destination() or resolve("magpie"):
                    raise ValueError
                mark_executable(file)
                with self.lock:
                    if self.stopping or self.shutdown.is_set():
                        raise InterruptedError
                    self.failure = "link"
                    os.link(file, target)
                    self.phase = "installed"
        except Exception as error:
            if isinstance(error, HTTPError):
                self.failure = "server"
            elif isinstance(error, OSError) and self.failure in {"disk", "link"}:
                self.failure = write_failure(error)
            with self.lock:
                if self.phase != "installed":
                    canceled = self.stopping or self.shutdown.is_set()
                    self.phase = "canceled" if canceled else "failed"
                    self.reason = "" if canceled else self.failure


class DeviceToolManager:
    """Own the active download and its latest receipt for one daemon instance."""

    def __init__(self, shutdown: threading.Event, proxy: Callable | None = None,
                 isolated: Callable[[], bool] | None = None):
        self._shutdown = shutdown
        self._proxy = proxy
        self._isolated = isolated or (lambda: False)
        self._lock = threading.Lock()
        self._current: Install | None = None

    def inspect(self, tool: str):
        row = inspect(tool)
        return {**row, "automatic": False} if self._isolated() else row

    def start_tool_download(self, *, tool: str, approve: bool):
        if approve is not True or tool != "magpie":
            raise ModelProviderError("tool_approval_required")
        with self._lock:
            if self._shutdown.is_set() or self._isolated() or release() is None:
                raise ModelProviderError("tool_download_unavailable")
            if self._current is None or self._current.snapshot()["phase"] in TERMINAL:
                job = Install(self._shutdown, self._proxy)
                try:
                    threading.Thread(target=job.run, daemon=True, name="magpie-download").start()
                except RuntimeError as error:
                    raise ModelProviderError("tool_download_unavailable") from error
                self._current = job
            return self._current.snapshot()

    def _receipt(self, token: str) -> Install:
        if self._current is None or self._current.token != token:
            raise ModelProviderError("tool_receipt_unavailable")
        return self._current

    def operation(self, token: str):
        with self._lock:
            return self._receipt(token).snapshot()

    def cancel(self, token: str):
        with self._lock:
            job = self._receipt(token)
            job.cancel()
            return job.snapshot()
