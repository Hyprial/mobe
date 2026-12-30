"""Give a daemon that runs as its own process a fake hc core.

- Such a daemon installs and starts its private core itself. When the pinned executable is already in its home it does
  not download one, so a small program is put there that serves ``FakeHcServer`` on the socket the daemon names.
- The program of a terminal never runs. The daemon checks that the process of a terminal is there, so each terminal gets
  one that only sleeps. So a test can have a started Agent without a real hc and without a real harness.
- The program writes ``fake-core.pid`` next to its socket. A test asserts on it, so a run that used another core fails.
- The real command returns and leaves a core behind; this one stays and is the core. The daemon does not wait for it.
- It ends when the daemon stops it, on SIGTERM, or when its folder is gone, so it does not outlive the temporary home
  of a test. ``stop_fake_cores`` is for a test that must show that nothing is left.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
import signal
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from mobe.kernel import hc_core_socket_path
from tests.daemon.terminals.fake_hc.server import FakeHcServer

_ROOT = Path(__file__).resolve().parents[4]
_MARKER = "fake-core.pid"


def install_fake_hc(home: Path) -> None:
    """Put the fake core where the daemon of *home* expects its pinned hc; call it before the first Agent starts."""

    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    version = load_bundled_hc_lock().version
    executable = installed_hc_executable(version, home)
    executable.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    executable.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"sys.path[:0] = [{str(_ROOT)!r}, {str(_ROOT / 'src')!r}]\n"
        "from tests.daemon.terminals.fake_hc.core import serve\n"
        f"serve({version!r}, sys.argv[1:])\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)


def fake_core_pid(home: Path) -> int | None:
    marker = hc_core_socket_path(home).with_name(_MARKER)
    return int(marker.read_text(encoding="utf-8")) if marker.is_file() else None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    try:
        return stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return not stat.parent.parent.joinpath("self").exists()


def stop_fake_cores(root: Path, timeout: float = 5.0) -> None:
    """End every fake core whose home is below *root*, and fail when one stays; the daemons must be stopped first."""

    pids = [int(marker.read_text(encoding="utf-8")) for marker in root.rglob(_MARKER)]
    for pid in pids:
        if _alive(pid):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while left := [pid for pid in pids if _alive(pid)]:
        if time.monotonic() >= deadline:
            raise AssertionError(f"fake hc cores did not end: {left}")
        time.sleep(0.05)


class _Core(FakeHcServer):
    """The fake with one sleeping process for each terminal."""

    def __init__(self, endpoint: Path, **options: Any) -> None:
        self._sleepers: dict[str, subprocess.Popen[bytes]] = {}
        super().__init__(endpoint, **options)

    def _terminal_run(self, params: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            sleeper = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(600)"])
            self._next_pid = sleeper.pid
            try:
                wire = super()._terminal_run(params)
            except BaseException:
                sleeper.kill()
                sleeper.wait(timeout=5)
                raise
            self._sleepers[wire["address"]] = sleeper
        return wire

    def _finish(self, address: str, exit_code: int | None, signal: int | None, reason: str) -> None:
        self._end(address)
        super()._finish(address, exit_code, signal, reason)

    def _end(self, address: str) -> None:
        sleeper = self._sleepers.pop(address, None)
        if sleeper is not None:
            sleeper.kill()
            sleeper.wait(timeout=5)

    def close(self) -> None:
        super().close()
        for address in list(self._sleepers):
            self._end(address)


def serve(version: str, arguments: list[str]) -> None:
    if arguments != ["server", "start"]:
        raise SystemExit(f"the fake hc core only knows server start, not {arguments}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    endpoint = Path(os.environ["HC_SOCKET"])
    with _Core(endpoint, version=version, server_pid=os.getpid()) as server:
        endpoint.with_name(_MARKER).write_text(str(os.getpid()), encoding="utf-8")
        while not server.stopped and endpoint.parent.is_dir():
            time.sleep(0.1)
