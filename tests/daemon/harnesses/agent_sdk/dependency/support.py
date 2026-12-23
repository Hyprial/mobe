"""A fake uv with a controllable download, and a launcher that runs it (#2237).

The fake keeps its state in a control directory: every call is appended to
``calls``, an offline check blocks while ``stuck`` exists, a download blocks until ``release`` appears and then fills the cache
unless ``broken`` exists, whose text it fails with.  Run as the worker it reports readiness and stays.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.edge.adapters.harness import agent_sdk
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.kernel import HarnessLaunchSpec

WAIT_SECONDS = 20.0
CONNECTION_RESET = (
    "error: Failed to fetch: `https://user:secret@files.example/sdk.whl`\n"
    "  Caused by: connection reset"
)
DISK_FULL = (
    "Downloading claude-agent-sdk (5.7MiB)\n"
    "error: Failed to download `claude-agent-sdk==0.2.178`\n"
    "  cause: Failed to extract archive: claude_agent_sdk-0.2.178-py3-none-any.whl\n"
    "  cause: I/O operation failed during extraction\n"
    "  cause: failed to write to file `/small/cache/.tmppjFEm0/claude_agent_sdk/blob`:"
    " No space left on device (os error 28)"
)

_FAKE_UV = '''#!{python} -I
import json, os, pathlib, sys, time
control = pathlib.Path({control!r})
argv = sys.argv[1:]
cache = pathlib.Path(argv[argv.index("--cache-dir") + 1])
offline = "--offline" in argv
with open(control / "calls", "a") as stream:
    stream.write(json.dumps({{"argv": argv, "pid": os.getpid(), "env": dict(os.environ)}}) + "\\n")
while offline and (control / "stuck").exists():
    time.sleep(0.01)
if not (cache / "sdk").exists():
    if offline:
        sys.exit("error: not found in the cache")
    with open(control / "downloads", "a") as stream:
        stream.write(f"{{os.getpid()}}\\n")
    while not (control / "release").exists():
        time.sleep(0.01)
    if (control / "broken").exists():
        sys.exit((control / "broken").read_text())
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "sdk").touch()
if "-c" in argv:
    sys.exit(0)
print("ready", flush=True)
time.sleep(600)
'''


def wait_for(predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.01)


def process_is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class FakeUv:
    """One fake uv on ``PATH`` with its own cache and control directory."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.control = root / "control"
        self.cache = root / "home" / "state" / "xdg" / "cache" / "uv"
        self.control.mkdir(parents=True)
        binary = root / "bin" / "uv"
        binary.parent.mkdir()
        binary.write_text(_FAKE_UV.format(python=sys.executable, control=str(self.control)))
        binary.chmod(0o755)
        monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("HOME", str(root / "user"))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.delenv("MOBE_BUNDLED_SDK_BOOTSTRAP", raising=False)

    def calls(self) -> list[dict[str, object]]:
        log = self.control / "calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def preparations(self, *, offline: bool) -> list[dict[str, object]]:
        return [
            call
            for call in self.calls()
            if "-c" in call["argv"] and ("--offline" in call["argv"]) is offline
        ]

    def downloads(self) -> list[int]:
        log = self.control / "downloads"
        return [int(line) for line in log.read_text().split()] if log.exists() else []

    def finish_downloads(self, *, broken: bool = False, text: str = CONNECTION_RESET) -> None:
        marker = self.control / "broken"
        if broken:
            marker.write_text(text)
        else:
            marker.unlink(missing_ok=True)
        (self.control / "release").touch()

    def hold_checks(self) -> None:
        (self.control / "stuck").touch()

    def release_checks(self) -> None:
        (self.control / "stuck").unlink()

    def fill_cache(self) -> None:
        self.cache.mkdir(parents=True)
        (self.cache / "sdk").touch()

    def delete_cache(self) -> None:
        shutil.rmtree(self.cache)


class Worker:
    """A managed process that starts through the product's worker command."""

    spec: HarnessLaunchSpec
    others_running: int

    def __init__(self, cache: Path) -> None:
        self.command = agent_sdk.sdk_worker_command(cache_dir=cache)
        self._process = subprocess.Popen(
            self.command, stdout=subprocess.PIPE, start_new_session=True
        )
        self._stopped = False

    def wait_ready(self, *, timeout: float) -> bool:
        assert self._process.stdout is not None
        readable, _, _ = select.select([self._process.stdout], [], [], min(timeout, WAIT_SECONDS))
        return bool(readable) and self._process.stdout.readline() == b"ready\n"

    @property
    def running(self) -> bool:
        return not self._stopped and self._process.poll() is None

    @property
    def pid(self) -> int | None:
        return self._process.pid if self.running else None

    def stop(self) -> None:
        self._stopped = True
        if self._process.poll() is None:
            os.killpg(self._process.pid, signal.SIGKILL)
        self._process.wait(WAIT_SECONDS)
        if self._process.stdout is not None:
            self._process.stdout.close()


def claude(name: str) -> HarnessLaunchSpec:
    return HarnessLaunchSpec("claude", name, True)


def build_launcher(
    uv: FakeUv, launched: list[Worker], **launcher_options: object
) -> HarnessLauncher:
    def start_worker(spec: HarnessLaunchSpec) -> Worker:
        worker = Worker(uv.cache)
        worker.spec = spec
        worker.others_running = sum(other.running for other in launched if other.spec.name == spec.name)
        launched.append(worker)
        return worker

    return HarnessLauncher(
        agent_sdk_factory=start_worker,
        python_delivery_gate=lambda *_args, **_kwargs: ("admit", None),
        recorded_codex_versions=(),
        **launcher_options,
    )


def build_runtime(
    uv: FakeUv, store: DesiredStateStore | None, launched: list[Worker],
    *, start_timeout_seconds: float, **launcher_options: object,
) -> ManagedHarnessRuntime:
    return ManagedHarnessRuntime(
        build_launcher(uv, launched, **launcher_options),
        desired_state=store, start_timeout_seconds=start_timeout_seconds,
        restart_backoff_seconds=0.05,
    )


def states(store: DesiredStateStore) -> dict[str, str]:
    return {spec.name: spec.status for spec in store.load().harnesses}
