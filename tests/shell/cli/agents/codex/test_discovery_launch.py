"""cli_codex_interactive: discovery launch scenarios."""

from __future__ import annotations
import threading
import time
from pathlib import Path
import pytest
from typer.testing import CliRunner
from mobe.core.edge.adapters.harness import codex

from .support import (
    THREAD_ID,
    candidate,
)
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


@pytest.mark.parametrize(
    ("listed", "loaded", "reads", "expected_mode", "expected_calls"),
    [
        ([candidate(Path("/tmp/codex-pr1"))], [], {}, "thread/list", ["thread/list"]),
        ([], [THREAD_ID], {THREAD_ID: candidate(Path("/tmp/codex-pr1"))}, "loaded/list + thread/read fallback", ["thread/list", "thread/loaded/list", "thread/read"]),
    ],
)
def test_codex_discovery_uses_the_three_level_fallback(
    listed: list[dict[str, object]],
    loaded: list[str],
    reads: dict[str, dict[str, object]],
    expected_mode: str,
    expected_calls: list[str],
) -> None:
    cwd = Path("/tmp/codex-pr1")
    server = codex.CodexInteractiveAppServer(Path("/tmp/codex-pr1.sock"), cwd=cwd)
    calls: list[str] = []

    def request(method: str, params: object = None) -> dict[str, object]:
        calls.append(method)
        if method == "thread/list":
            return {"data": listed}
        if method == "thread/loaded/list":
            return {"data": loaded}
        if method == "thread/read":
            thread_id = str((params or {}).get("threadId"))
            return {"thread": reads[thread_id]}
        raise AssertionError(method)

    server.request = request  # type: ignore[method-assign]
    assert server.discover_thread() == (THREAD_ID, expected_mode)
    assert calls == expected_calls


def test_rpc_lock_serializes_concurrent_requests_on_the_single_socket() -> None:
    """Two requests cannot share the app-server request/response stream.

    This is event-driven rather than timing-window based: the first fake-socket
    call blocks until either the second call enters the socket (the no-lock
    failure path) or the observed outer lock proves the second call is blocked
    (the production path).  Scheduler delay before the second call cannot make
    an unlocked run look serialized.
    """

    class ObservableRLock:
        def __init__(self) -> None:
            self._lock = threading.RLock()
            self.blocked = threading.Event()

        def __enter__(self) -> "ObservableRLock":
            if not self._lock.acquire(blocking=False):
                self.blocked.set()
                self._lock.acquire()
            return self

        def __exit__(self, *_args: object) -> None:
            self._lock.release()

    class CollisionSocket:
        def __init__(self) -> None:
            self.condition = threading.Condition()
            self.first_entered = threading.Event()
            self.second_entered = threading.Event()
            self.release_first = threading.Event()
            self.active = 0
            self.max_active = 0
            self.calls = 0

        def request(
            self, method: str, params: object, request_id: int
        ) -> dict[str, object]:
            with self.condition:
                self.calls += 1
                first = self.calls == 1
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                if first:
                    self.first_entered.set()
                else:
                    self.second_entered.set()
                    self.release_first.set()
            if first:
                # No deadline is part of the expected behavior: production
                # releases this from the lock-blocked proof; a missing lock is
                # released by the second socket entry itself.
                self.release_first.wait()
            with self.condition:
                self.active -= 1
            return {
                "id": request_id,
                "result": {"method": method, "requestId": request_id},
            }

    server = codex.CodexInteractiveAppServer(
        Path("/tmp/codex-lock.sock"), cwd=Path("/tmp")
    )
    fake = CollisionSocket()
    observed_lock = ObservableRLock()
    server._socket = fake  # type: ignore[assignment]
    server._rpc_lock = observed_lock  # type: ignore[assignment]
    failures: list[BaseException] = []
    results: list[dict[str, object]] = []

    def call(method: str) -> None:
        try:
            results.append(server.request(method, {}))
        except BaseException as error:  # noqa: BLE001 - collected thread boundary
            failures.append(error)

    first = threading.Thread(target=call, args=("thread/list",))
    second = threading.Thread(target=call, args=("thread/loaded/list",))
    first.start()
    assert fake.first_entered.wait(timeout=5.0)
    second.start()

    deadline = time.monotonic() + 5.0
    while (
        not observed_lock.blocked.is_set()
        and not fake.second_entered.is_set()
        and time.monotonic() < deadline
    ):
        time.sleep(0.001)
    assert observed_lock.blocked.is_set() or fake.second_entered.is_set(), (
        "second RPC neither entered the socket nor proved itself blocked on "
        "the outer lock"
    )
    fake.release_first.set()
    first.join(timeout=5.0)
    second.join(timeout=5.0)

    assert not first.is_alive()
    assert not second.is_alive()
    assert failures == []
    assert fake.max_active == 1, (
        "concurrent RPC calls overlapped on the single app-server request "
        f"stream (max_active={fake.max_active})"
    )
    assert sorted(int(response["requestId"]) for response in results) == [1, 2]


def test_codex_discovery_without_any_fallback_is_red() -> None:
    cwd = Path("/tmp/codex-pr1")
    server = codex.CodexInteractiveAppServer(Path("/tmp/codex-pr1.sock"), cwd=cwd)

    def request(method: str, params: object = None) -> dict[str, object]:
        if method == "thread/list":
            return {"data": []}
        if method == "thread/loaded/list":
            return {"data": []}
        raise AssertionError(method)

    server.request = request  # type: ignore[method-assign]
    with pytest.raises(ConnectionError, match="thread/list, loaded/list, or thread/read"):
        server.discover_thread()


def test_codex_discovery_falls_back_when_thread_list_is_unavailable() -> None:
    cwd = Path("/tmp/codex-pr1")
    server = codex.CodexInteractiveAppServer(Path("/tmp/codex-pr1.sock"), cwd=cwd)
    calls: list[str] = []

    def request(method: str, params: object = None) -> dict[str, object]:
        calls.append(method)
        if method == "thread/list":
            raise codex.CodexAppServerRpcError("method not found")
        if method == "thread/loaded/list":
            return {"data": [THREAD_ID]}
        if method == "thread/read":
            return {"thread": candidate(cwd)}
        raise AssertionError(method)

    server.request = request  # type: ignore[method-assign]
    assert server.discover_thread() == (
        THREAD_ID,
        "loaded/list + thread/read fallback",
    )
    assert calls == ["thread/list", "thread/loaded/list", "thread/read"]


@pytest.mark.usefixtures("terminal_agents")
@pytest.mark.parametrize("flag", ["--remote", "--remote-auth-token-env"])
def test_start_codex_rejects_mobe_owned_remote_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda method, params=None, **kwargs: calls.append(method) or {},
    )
    result = CliRunner().invoke(
        _cli_root_app,
        ["agent", "start", "codex", "--name", "codex-tui", "--cwd", str(tmp_path), "--", flag, "x"],
    )
    assert result.exit_code != 0
    assert "mobe owns" in " ".join(result.output.split())
    assert calls == []
