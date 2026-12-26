# Decision record (test_foreign_local_ipc, 2026-12-24):
# - Exercises connect_foreign_local_ipc across public kernel exports, lazy
#   post-install import isolation, W020 portability scanning, live POSIX
#   AF_UNIX byte-stream sockets (including peer-UID ownership checks, backlog
#   retry, and deadline enforcement). The Windows side is in
#   test_windows_pipe_connect, test_windows_pipe_stream and test_win32_adapter.
"""Unit and seam tests for ``connect_foreign_local_ipc``."""

from __future__ import annotations

import errno
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
from typing import Any

import pytest

import mobe.kernel as kernel_module
from mobe.kernel import (
    ForeignLocalIpcOwnerError,
    LocalIpcStream,
    connect_foreign_local_ipc,
    interface as kernel_interface,
    manysys,
)
from mobe.kernel.impl.manysys import ipc as manysys_ipc
from mobe.kernel.impl.manysys.ipc import foreign as foreign_pkg
from mobe.kernel.impl.manysys.ipc.foreign import posix as foreign_posix
from tests.kernel.ipc.local_ipc.foreign.fake_pipe_api import FakeClock
from tests.support.runtime._tmp import mobe_test_tmp_root

_ROOT = Path(__file__).resolve().parents[5]
_PORTABILITY_SCRIPT = _ROOT / "scripts" / "ci" / "check_windows_portability.py"


@pytest.fixture
def short_ipc_dir():
    root = Path(tempfile.mkdtemp(prefix="mobe-fipc-", dir=mobe_test_tmp_root()))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_public_surface_exports_connect_foreign_local_ipc() -> None:
    assert "connect_foreign_local_ipc" in manysys_ipc.__all__
    assert "connect_foreign_local_ipc" in manysys.__all__
    assert "connect_foreign_local_ipc" in kernel_interface.__all__
    assert "connect_foreign_local_ipc" in kernel_module.__all__
    assert kernel_module.connect_foreign_local_ipc is kernel_interface.connect_foreign_local_ipc
    assert kernel_module.connect_foreign_local_ipc is manysys.connect_foreign_local_ipc
    assert manysys.connect_foreign_local_ipc is manysys_ipc.connect_foreign_local_ipc
    for name in ("ForeignLocalIpcOwnerError", "hc_holder_pipe_present"):
        assert name in kernel_interface.__all__ and name in kernel_module.__all__
        assert getattr(kernel_module, name) is getattr(kernel_interface, name)


def test_importing_kernel_does_not_eagerly_load_foreign_or_windows_pipe() -> None:
    code = (
        "import sys\n"
        "import mobe.kernel\n"
        "for mod in (\n"
        "    'mobe.kernel.impl.manysys.ipc.foreign',\n"
        "    'mobe.kernel.impl.manysys.ipc.foreign.win32_api',\n"
        "    'mobe.kernel.impl.manysys.ipc.windows_pipe',\n"
        "):\n"
        "    assert mod not in sys.modules, f'{mod} imported eagerly'\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr


def test_windows_portability_gate_accepts_connect_foreign_local_ipc_in_daemon() -> None:
    spec = importlib.util.spec_from_file_location(
        "_portability_gate_check", _PORTABILITY_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    sample = (
        "from pathlib import Path\n"
        "from mobe.kernel import connect_foreign_local_ipc\n"
        "def dial(endpoint: Path) -> object:\n"
        "    return connect_foreign_local_ipc(endpoint, 5.0)\n"
    )
    findings = gate.scan_source(sample, "src/mobe/core/app/terminals/client/rpc.py")
    assert findings == []


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_connects_to_raw_foreign_unix_socket_and_streams_lines(
    short_ipc_dir: Path,
) -> None:
    sock_path = short_ipc_dir / "hc.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    server.listen(4)
    received: list[dict[str, Any]] = []

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            buf = bytearray()
            while b"\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            req = json.loads(buf.split(b"\n", 1)[0])
            received.append(req)
            reply = {
                "jsonrpc": "2.0",
                "id": req["id"],
                "result": {"generation": 1, "version": "0.1.22", "framed": False},
            }
            event = {
                "jsonrpc": "2.0",
                "method": "heartbeat",
                "params": {"seq": 7},
            }
            conn.sendall(
                json.dumps(reply).encode("utf-8")
                + b"\n"
                + json.dumps(event).encode("utf-8")
                + b"\n"
            )

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        with connect_foreign_local_ipc(sock_path, 2.0) as stream:
            assert isinstance(stream, LocalIpcStream)
            stream.sendall(
                b'{"jsonrpc":"2.0","id":1,"method":"hello","params":{"generation":1,"framed":false}}\n'
            )
            payload = bytearray()
            while payload.count(b"\n") < 2:
                chunk = stream.recv(4096)
                assert chunk
                payload.extend(chunk)
            lines = [json.loads(line) for line in payload.splitlines()]
            assert lines[0]["result"]["version"] == "0.1.22"
            assert lines[1]["method"] == "heartbeat"
            assert received[0]["method"] == "hello"
    finally:
        server.close()
        worker.join(2.0)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_rejects_foreign_socket_owned_by_another_uid_and_closes_client(
    short_ipc_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock_path = short_ipc_dir / "foreign.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(2)
    try:
        monkeypatch.setattr(
            foreign_posix, "read_peer_uid", lambda _sock: os.geteuid() + 1
        )
        with pytest.raises(ForeignLocalIpcOwnerError, match="another user"):
            connect_foreign_local_ipc(sock_path, 1.0)

        monkeypatch.setattr(foreign_posix, "read_peer_uid", lambda _sock: None)
        with pytest.raises(PermissionError, match="unavailable"):
            connect_foreign_local_ipc(sock_path, 1.0)

        def unreadable(_sock: object) -> int | None:
            raise OSError("bad peercred")

        monkeypatch.setattr(foreign_posix, "read_peer_uid", unreadable)
        with pytest.raises(PermissionError, match="verify"):
            connect_foreign_local_ipc(sock_path, 1.0)
    finally:
        server.close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_backlog_retry_honours_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_sockets: list[bool] = []
    attempts = 0

    class _BusySocket:
        def __init__(self, *_args: object) -> None:
            self.timeouts: list[float | None] = []

        def settimeout(self, value: float | None) -> None:
            self.timeouts.append(value)

        def connect(self, _address: str) -> None:
            nonlocal attempts
            attempts += 1
            raise OSError(errno.EAGAIN, "backlog full")

        def close(self) -> None:
            closed_sockets.append(True)

    clock = FakeClock()
    monkeypatch.setattr(
        foreign_posix,
        "socket",
        types.SimpleNamespace(
            socket=_BusySocket,
            AF_UNIX=socket.AF_UNIX,
            SOCK_STREAM=socket.SOCK_STREAM,
        ),
    )
    with pytest.raises(TimeoutError):
        foreign_posix.connect_posix_foreign_socket(
            Path("busy.sock"), 0.035, clock=clock
        )
    assert attempts >= 3
    assert sum(clock.sleeps) == pytest.approx(0.035)
    assert closed_sockets == [True]


@pytest.mark.parametrize("bad_timeout", [-0.1, float("nan"), float("inf"), True, False])
def test_rejects_invalid_timeout_values(bad_timeout: Any) -> None:
    with pytest.raises(ValueError, match="timeout"):
        foreign_pkg.connect_foreign_local_ipc(
            Path(r"\\.\pipe\herdr-core-user-mobe-0123456789ab.sock"),
            bad_timeout,
        )


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
@pytest.mark.parametrize(("budget", "blocking"), [(1.0, True), (0.0, False)])
def test_posix_stream_blocks_even_when_connecting_used_the_whole_budget(
    monkeypatch: pytest.MonkeyPatch, budget: float, blocking: bool
) -> None:
    clock = FakeClock()
    timeouts: list[float] = []

    class _SlowSocket:
        def __init__(self, *_args: object) -> None:
            self.settimeout = timeouts.append

        def connect(self, _address: str) -> None:
            clock.now += 1.0

        def close(self) -> None:
            raise AssertionError("an accepted connection must stay open")

    monkeypatch.setattr(
        foreign_posix,
        "socket",
        types.SimpleNamespace(
            socket=_SlowSocket,
            AF_UNIX=socket.AF_UNIX,
            SOCK_STREAM=socket.SOCK_STREAM,
        ),
    )
    monkeypatch.setattr(foreign_posix, "_verify_posix_server_uid", lambda _client: None)
    foreign_posix.connect_posix_foreign_socket(Path("slow.sock"), budget, clock=clock)
    assert timeouts[0] == budget
    assert (0 < timeouts[-1] < 0.1) if blocking else timeouts[-1] == 0.0
