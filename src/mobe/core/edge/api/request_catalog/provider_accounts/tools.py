"""Device-local CLI checks and a single bounded, opt-in Magpie download per daemon."""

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
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from mobe.kernel import DaemonRequestError, current_uid, ipc_errors, mark_executable

TOOLS = ("magpie", "codex", "claude", "pi", "agy")
VERSION = "0.1.5692"
RELEASES = {
    "linux-amd64": (100241570, "e3c7e2bb8a6e00c546d6d0bee533b3ddf5a85db0f1ba4c848a52484f086562b7"),
    "linux-arm64": (92143778, "9991820550d7144064c5fe0274ffb28449f0dc4d6a87fdc3c557b994735c59f7"),
    "darwin-amd64": (101592592, "1e32d6d63b7b4c9e51d9a795c6fa1022003fd6051df2cbc5cd006747c7bcb6a0"),
    "darwin-arm64": (94187810, "16953cb70de147bc2cd1efe085030fa049c536b8de0a20184dc64404660db5a5"),
}
TERMINAL = ("installed", "failed", "canceled")


def release():
    arch = platform.machine().lower()
    cpu = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
    asset = platform.system().lower() + "-" + cpu
    if asset in RELEASES:
        return asset, *RELEASES[asset]
    return None


def destination():
    if release() is None or current_uid() == 0:
        return None
    home = Path.home()
    folder = home / ".local" / "bin"
    if str(folder) not in os.get_exec_path():
        return None
    try:
        for path in (home, home / ".local", folder):
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != current_uid() or info.st_mode & 0o022:
                return None
        target = folder / "magpie"
        if os.access(folder, os.W_OK) and not os.path.lexists(target):
            return target
    except OSError:
        pass
    return None


def resolve(tool):
    if tool not in TOOLS:
        raise ValueError
    path = os.pathsep.join(item for item in os.get_exec_path() if os.path.isabs(item))
    return shutil.which(tool, path=path) if path else None


def read(executable, *args):
    result = subprocess.run(
        [executable, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=4, check=True, env={**os.environ, "NO_COLOR": "1"},
    )
    return result.stdout[:512].decode("utf-8", "replace").strip()


def compatibility(tool, version):
    if tool == "pi":
        return "supported" if version in ("0.85.1", "1.2.0", "1.3.0") else "unsupported"
    if tool == "magpie":
        if tuple(map(int, version.split("."))) < (0, 1, 5692):
            return "unsupported"
        if version in (VERSION, "0.1.6098"):
            return "supported"
    return "unknown"


def inspect(tool):
    row = dict(tool=tool, state="failed", compatibility="unknown",
               service="unknown" if tool == "magpie" else "on-demand",
               version="", automatic=False, platform=platform.system() + "/" + platform.machine())
    try:
        executable = resolve(tool)
        if executable is None:
            return {**row, "state": "missing", "automatic": tool == "magpie" and destination() is not None}
        output = read(executable, "--version")
        match = re.search(r"(?<![\d.])(\d{1,5}\.\d{1,5}\.\d{1,6})(?![\d.-])", output)
        if match:
            version = match[1]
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


def download(asset):
    if asset not in RELEASES:
        raise ValueError
    url = f"https://github.com/yetone/magpie-releases/releases/download/v{VERSION}/magpie-cli-{asset}"
    return urllib.request.build_opener(ReleaseRedirect()).open(url, timeout=10)


class Install:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = uuid4().hex
        self.phase = "starting"
        self.reason = ""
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
            if self.stopping:
                raise InterruptedError
            self.phase = phase
            self.received = received

    def run(self):
        reason = "destination"
        try:
            target = destination()
            build = release()
            if not target or not build or resolve("magpie"):
                raise ValueError
            asset, size, expected = build
            with self.lock:
                self.total = size
            digest = sha256()
            received = 0
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".mobe-") as stage:
                file = Path(stage) / "magpie"
                self.progress("downloading", 0)
                reason = "download"
                deadline = time.monotonic() + 600
                with download(asset) as stream, file.open("xb") as output:
                    while chunk := stream.read(128 * 1024):
                        received += len(chunk)
                        if received > size or time.monotonic() > deadline:
                            raise ValueError
                        output.write(chunk)
                        digest.update(chunk)
                        self.progress("downloading", received)
                self.progress("verifying", received)
                reason = "integrity"
                if received != size or digest.hexdigest() != expected:
                    raise ValueError
                reason = "destination"
                self.progress("publishing", received)
                if target != destination() or resolve("magpie"):
                    raise ValueError
                mark_executable(file)
                with self.lock:
                    if self.stopping:
                        raise InterruptedError
                    os.link(file, target)
                    self.phase = "installed"
        except Exception:
            with self.lock:
                if self.phase != "installed":
                    self.phase = "canceled" if self.stopping else "failed"
                    self.reason = "" if self.stopping else reason


_lock = threading.Lock()
_current = None


def handle(action, params):
    global _current
    if action == "tools.inspect":
        return inspect(params["tool"])
    with _lock:
        if action == "tools.install":
            if params.get("approve") is not True or params.get("tool") != "magpie":
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Explicit approval required.")
            if _current is None or _current.snapshot()["phase"] in TERMINAL:
                job = Install()
                threading.Thread(target=job.run, daemon=True, name="magpie-download").start()
                _current = job
        elif _current is None or _current.token != params["operationId"]:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Installation receipt unavailable.")
        elif action == "tools.cancel":
            _current.cancel()
        return _current.snapshot()
