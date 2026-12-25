"""Real isolated daemons and in-process HTTP request apps.

Decision (2026-11-26): ``signal_group`` stops a fixture process through the
process group it leads where ``os.killpg`` exists (``SIGKILL`` for a hard stop)
and through ``terminate``/``kill`` of the process itself otherwise, so the
fixture teardown does not depend on POSIX process groups.

Decision (#2155, 2026-12-25): if setup or call failed, read and print up to
64 KiB from the end of each of ``daemon.log`` and ``state/logs/daemon.jsonl``
before removing the test root. These logs help diagnose a ``DAEMON_ERROR``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

import pytest

from mobe.gui.request.request_http.config import DEFAULT_BUDGETS, RequestHttpConfig, _budgets
from mobe.gui.request.request_http.server import RequestHttpServer
from mobe.kernel import daemon_request_once
from tests.conftest import _TEST_FAILED_STASH
from tests.shell.request_http.support import raw_request, request as asgi_request
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import UNIT_USER_ID, transport_choice


def signal_group(process: subprocess.Popen[Any], *, hard: bool) -> None:
    """Stop ``process`` through the group it leads where groups exist; ``terminate``/``kill`` it otherwise."""

    killpg = getattr(os, "killpg", None)
    if killpg is None:
        if hard:
            process.kill()
        else:
            process.terminate()
        return
    killpg(os.getpgid(process.pid), getattr(signal, "SIGKILL", signal.SIGTERM) if hard else signal.SIGTERM)


OWNER ="h01-owner"
NODE = "h01-node"
ACTOR = f"user:{OWNER}"


class HeaderMap(dict[str, str]):
    """HTTP header names are case-insensitive."""

    def __init__(self, items: Any) -> None:
        super().__init__((str(key).lower(), str(value)) for key, value in items)

    def __getitem__(self, key: str) -> str:
        return super().__getitem__(key.lower())

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and super().__contains__(key.lower())

    def get(self, key: str, default: str | None = None) -> str | None:
        return super().get(key.lower(), default)


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MOBE_", "HARNESS_"))
    }


@dataclass
class Isolation:
    root: Path
    home: Path
    state: Path
    user: Path
    env: dict[str, str]

    @property
    def socket_path(self) -> Path:
        return self.state / "daemon.sock"


def show_daemon_logs(root: Path, request: pytest.FixtureRequest) -> None:
    """Print log tails only after a setup or call failure.

    Read up to 64 KiB each from ``daemon.log`` and ``state/logs/daemon.jsonl``,
    naming any read error.
    """

    if not request.node.stash.get(_TEST_FAILED_STASH, False):
        return
    for path in (root / "daemon.log", root / "state" / "logs" / "daemon.jsonl"):
        try:
            with path.open("rb") as log:
                log.seek(max(0, path.stat().st_size - 65_536))
                text = log.read(65_536).decode("ascii", "backslashreplace")
        except OSError as error:
            text = type(error).__name__
        print(f"--- end of {path.name}", text, sep="\n")


@pytest.fixture
def isolation(request: pytest.FixtureRequest) -> Isolation:
    root = Path(tempfile.mkdtemp(prefix="h01-", dir=mobe_test_tmp_root()))
    request.addfinalizer(lambda: shutil.rmtree(root, ignore_errors=True))
    request.addfinalizer(lambda: show_daemon_logs(root, request))
    home = root / "home"
    state = root / "state"
    user = root / "user"
    for directory in (home, state, user):
        directory.mkdir(mode=0o700)
    (home / "settings.json").write_text(json.dumps({"version": 1, "owner": OWNER}), encoding="utf-8")
    env = _clean_env()
    env.update(
        {
            "HOME": str(user),
            "MOBE_HOME": str(home),
            "HARNESS_STATE_DIR": str(state),
            "MOBE_NETWORK_ISOLATED": "1",
            "MOBE_SERVICE_AUTOINSTALL": "0",
            "MOBE_ZENOH_LISTEN": "",
            "MOBE_ZENOH_CONNECT": "",
            "MOBE_PEER_DISCOVERY": "0",
            "MOBE_OWNER": OWNER,
            "MOBE_USER_ID": UNIT_USER_ID,
            "MOBE_NODE_ID": NODE,
            "MOBE_SENDER_AUTH_MODE": "observe",
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
            **transport_choice(),
        }
    )
    env.pop("HARNESS_SOCKET_PATH", None)
    return Isolation(root, home, state, user, env)


class DaemonProcess:
    def __init__(
        self,
        isolation: Isolation,
        *,
        pythonpath: Path | None = None,
        module: str = "mobe.cli",
    ) -> None:
        self.isolation = isolation
        self.pythonpath = pythonpath
        self.module = module
        self.process: subprocess.Popen[str] | None = None
        self.log_path = isolation.root / "daemon.log"

    def start(self) -> None:
        log = self.log_path.open("w", encoding="utf-8")
        env = dict(self.isolation.env)
        if self.pythonpath is not None:
            inherited = env.get("PYTHONPATH")
            parts = [str(self.pythonpath)]
            if inherited:
                parts.append(inherited)
            env["PYTHONPATH"] = os.pathsep.join(parts)
        self.process = subprocess.Popen(
            [sys.executable, "-m", self.module, "daemon", "run"],
            cwd=self.isolation.root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        self._wait_ready(log)

    def _wait_ready(self, log: Any) -> None:
        deadline = time.monotonic() + 60
        socket_path = self.isolation.socket_path
        while time.monotonic() < deadline:
            assert self.process is not None
            if self.process.poll() is not None:
                log.close()
                raise AssertionError(
                    f"daemon exited {self.process.returncode}:\n"
                    + self.log_path.read_text(encoding="utf-8", errors="replace")
                )
            if socket_path.exists():
                try:
                    ping = daemon_request_once("ping", {}, socket_path=socket_path, timeout=1)
                except Exception:
                    time.sleep(0.05)
                    continue
                if ping.get("running") is True and ping.get("restorePending") is not True:
                    return
            time.sleep(0.05)
        self.stop()
        raise AssertionError(
            "daemon did not become ready:\n"
            + self.log_path.read_text(encoding="utf-8", errors="replace")
        )

    def stop(self) -> None:
        process = self.process
        self.process = None
        if process is None or process.poll() is not None:
            return
        try:
            signal_group(process, hard=False)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            signal_group(process, hard=True)
            process.wait(timeout=10)
        deadline = time.monotonic() + 10
        while self.isolation.socket_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)

    def restart(self) -> str:
        before = str(self._ping()["epoch"])
        self.stop()
        self.start()
        after = str(self._ping()["epoch"])
        assert after != before
        return after

    def _ping(self) -> dict[str, Any]:
        return daemon_request_once(
            "ping", {}, socket_path=self.isolation.socket_path, timeout=5
        )


@dataclass
class HttpEntry:
    server: RequestHttpServer

    @property
    def token(self) -> str:
        return self.server.token

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        token: str | None = None,
        timeout: float = 15,
    ) -> tuple[int, dict[str, str], Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        sent = {"Authorization": f"Bearer {self.token if token is None else token}"}
        if method == "POST":
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        response = asgi_request(self.server, method, path, headers=sent, content=data, timeout=timeout)
        return response.status_code, HeaderMap(response.headers.items()), json.loads(response.content or b"null")

    def raw(self, packet: bytes, *, timeout: float = 5) -> tuple[int, bytes]:
        return raw_request(self.server, packet, timeout=timeout)


def operator_config(isolation: Isolation, *, request_timeout: float | None = None) -> RequestHttpConfig:
    budgets = _budgets(DEFAULT_BUDGETS)
    if request_timeout is not None:
        budgets = replace(budgets, request_timeout=request_timeout)
    return RequestHttpConfig(
        socket_path=isolation.socket_path,
        owner=OWNER,
        actor=ACTOR,
        allowed_hosts=("127.0.0.1", "localhost"),
        budgets=budgets,
    )


@pytest.fixture
def daemon(isolation: Isolation) -> DaemonProcess:
    process = DaemonProcess(isolation)
    process.start()
    try:
        yield process
    finally:
        process.stop()


@contextmanager
def running_http(isolation: Isolation, *, request_timeout: float | None = None):
    server = RequestHttpServer(operator_config(isolation, request_timeout=request_timeout))
    server.start()
    try:
        http = HttpEntry(server)
        status, _, ready = http.request("GET", "/readyz")
        assert status == 200, ready
        yield http
    finally:
        server.shutdown()


@pytest.fixture
def http_server(isolation: Isolation, daemon: DaemonProcess) -> Any:
    with running_http(isolation) as http:
        yield http
