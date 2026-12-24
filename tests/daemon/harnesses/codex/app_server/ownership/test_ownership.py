# Decision (2026-11-26): teardown never needs ``os.killpg`` or
# ``signal.SIGKILL``: ``_kill_group`` kills a leader's process group where
# ``os.killpg`` exists and the pid itself otherwise, with ``SIGKILL`` where it
# exists. The cases that exercise the POSIX process-group owner (a real group
# from ``spawn_owned_group``, a ``SIGSTOP``-ed server, a patched ``os.killpg``)
# keep their behaviour unchanged; whether they are skipped on Windows is not
# decided here.
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import signal
import threading
from pathlib import Path
import pytest
from mobe.core.edge.adapters.harness.codex import (
    _spawn_managed_codex,
    _OwnedProcessGroup,
    _process_birth_identity,
)
from mobe.core.runtime.harness.streaming import StreamingTurnProcess
from tests.support.actor_hosts import new_actor_host

from ..support import (
    _FakeWindowsProcessGroup,
    _fake_windows_process_group,
    assert_owned_group_gone,
    spawn_owned_group,
)

KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def _kill_group(pid: int) -> None:
    """Teardown kill of a group leader's process group, or of the pid itself where there are no process groups."""

    killpg = getattr(os, "killpg", None)
    with contextlib.suppress(ProcessLookupError):
        if killpg is None:
            os.kill(pid, KILL)
        else:
            killpg(pid, KILL)


def test_windows_codex_spawn_requires_and_uses_a_job_owned_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_windows_process_group(monkeypatch)
    group = _FakeWindowsProcessGroup(label="Codex app-server")

    asyncio.run(_spawn_managed_codex(("codex", "app-server"), group))

    assert group.spawned == (("codex", "app-server"), {})

    fallback_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def fake_exec(*args: object, **kwargs: object) -> object:
        fallback_calls.append((args, kwargs))
        return "fallback-proc"

    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process.asyncio.create_subprocess_exec",
        fake_exec,
    )
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process.spawn_kwargs",
        lambda: {"creationflags": 512},
        raising=False,
    )
    result = asyncio.run(
        _spawn_managed_codex(("codex", "app-server"), _OwnedProcessGroup())
    )
    assert result == "fallback-proc"
    assert fallback_calls == [(("codex", "app-server"), {"creationflags": 512})]


def test_interactive_app_server_spawns_and_stops_via_manysys_seams(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import mobe.core.edge.adapters.harness.codex.app_server as app_server_module

    _fake_windows_process_group(monkeypatch)
    popen_calls: list[dict[str, object]] = []
    terminated_trees: list[tuple[object, int | None]] = []

    class FakePopen:
        pid = 7788

        def __init__(self, _argv: object, **kwargs: object) -> None:
            popen_calls.append(kwargs)
            socket_path.write_text("", encoding="utf-8")
            self._polled = 0

        def poll(self) -> int | None:
            self._polled += 1
            return 0 if self._polled > 2 else None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

        def kill(self) -> None:
            return None

    socket_path = tmp_path / "app.sock"
    monkeypatch.setattr(
        app_server_module,
        "spawn_kwargs",
        lambda: {"creationflags": 512},
        raising=False,
    )
    monkeypatch.setattr(
        app_server_module,
        "terminate_process_tree",
        lambda proc, grp, **kw: terminated_trees.append((proc, grp)),
        raising=False,
    )
    monkeypatch.setattr(app_server_module.subprocess, "Popen", FakePopen)

    class FakeConnection:
        closed = False

        def close(self) -> None:
            self.closed = True

    def fake_connect(path: Path, timeout: float = 15.0) -> FakeConnection:
        del path, timeout
        return FakeConnection()

    socket_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(app_server_module, "open_app_server_connection", fake_connect)
    server = app_server_module.CodexInteractiveAppServer(socket_path, cwd=tmp_path)
    monkeypatch.setattr(server, "request", lambda *_a, **_k: {})
    monkeypatch.setattr(server, "notify", lambda *_a, **_k: None)
    socket_path.write_text("", encoding="utf-8")
    server.start()
    try:
        assert "start_new_session" not in popen_calls[0]
        assert popen_calls[0].get("creationflags") == 512
    finally:
        server.stop()
    assert len(terminated_trees) == 1
    assert terminated_trees[0][1] == 7788


def test_force_close_refuses_reused_process_group_identity(monkeypatch) -> None:
    owner = _OwnedProcessGroup()
    identities = iter(("birth-original", "birth-reused"))
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._process_birth_identity", lambda _pid: next(identities)
    )
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process.os.killpg",
        lambda pid, signum: signals.append((pid, signum)),
    )
    owner.register(4242)

    owner.signal(4242, signal.SIGKILL)

    assert signals == [(4242, 0)]


def test_stop_intent_before_register_rejects_and_cleans_entire_new_group(
    tmp_path: Path,
) -> None:
    owner = _OwnedProcessGroup()
    leader, child_pid = spawn_owned_group(tmp_path)
    try:
        owner.force_close()

        with pytest.raises(ConnectionError, match="stopping"):
            owner.register(leader.pid)

        assert_owned_group_gone(leader, child_pid)
        assert owner.stopped()
    finally:
        _kill_group(leader.pid)


def test_stop_during_register_identity_query_is_sticky_and_cleans_new_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _OwnedProcessGroup()
    leader, child_pid = spawn_owned_group(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    original = _process_birth_identity

    def delayed_identity(pid: int) -> str | None:
        entered.set()
        assert release.wait(2.0)
        return original(pid)

    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process._process_birth_identity", delayed_identity)
    outcome: list[BaseException | None] = []

    def register() -> None:
        try:
            owner.register(leader.pid)
        except BaseException as error:  # noqa: BLE001 - cross-thread test seam
            outcome.append(error)
        else:
            outcome.append(None)

    register_thread = threading.Thread(target=register)
    register_thread.start()
    try:
        assert entered.wait(2.0)
        owner.force_close()
        release.set()
        register_thread.join(3.0)

        assert not register_thread.is_alive()
        assert len(outcome) == 1
        assert isinstance(outcome[0], ConnectionError)
        assert_owned_group_gone(leader, child_pid)
        assert owner.stopped()
    finally:
        release.set()
        register_thread.join(3.0)
        _kill_group(leader.pid)


def test_stop_after_identity_before_ownership_publish_rejects_register(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _OwnedProcessGroup()
    leader, child_pid = spawn_owned_group(tmp_path)
    original = _process_birth_identity

    def stop_after_identity(pid: int) -> str | None:
        identity = original(pid)
        owner.force_close()
        return identity

    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._process_birth_identity", stop_after_identity
    )
    try:
        with pytest.raises(ConnectionError, match="stopping"):
            owner.register(leader.pid)
        assert_owned_group_gone(leader, child_pid)
        assert owner.stopped()
    finally:
        _kill_group(leader.pid)


def test_repeated_force_close_completes_a_previously_incomplete_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _OwnedProcessGroup()
    alive = True
    destructive_signals = 0

    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._process_birth_identity", lambda _pid: "birth"
    )

    def killpg(_pid: int, signum: int) -> None:
        nonlocal alive, destructive_signals
        if signum == 0:
            if not alive:
                raise ProcessLookupError
            return
        destructive_signals += 1
        if destructive_signals >= 4:
            alive = False

    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.os.killpg", killpg)
    owner.register(4242)

    owner.force_close()
    assert not owner.stopped()
    owner.force_close()

    assert owner.stopped()
    assert destructive_signals == 4


def test_unreadable_rejected_generation_is_not_reported_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _OwnedProcessGroup()
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._process_birth_identity", lambda _pid: None
    )
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process.os.killpg",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError()),
    )

    with pytest.raises(ConnectionError, match="identity"):
        owner.register(4242)

    assert not owner.stopped()


@pytest.mark.parametrize("releases", [True, False])
def test_repeated_process_stop_finishes_an_incomplete_forced_cleanup(releases: bool) -> None:
    """The second forced stop is what frees the client; one that frees nothing still fails."""

    entered = threading.Event()
    release = threading.Event()
    released: list[bool] = []
    alive_when_forced: list[bool] = []

    class BlockedClient:
        async def __aenter__(self):
            entered.set()
            released.append(await asyncio.to_thread(release.wait, 30.0))
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def query(self, _prompt: str) -> None:
            return None

        async def receive_response(self):
            if False:
                yield None

        async def interrupt(self) -> None:
            return None

    def force_stop() -> None:
        alive_when_forced.append(process._thread.is_alive())
        if len(alive_when_forced) == 2 and releases:
            process._force_stop_join_seconds = process._stop_timeout_seconds = 2.0
            release.set()

    process = StreamingTurnProcess(
        harness="codex",
        label="test app-server",
        client_factory=BlockedClient,
        thread_name="test-repeat-stop",
        stop_timeout_seconds=0.01,
        force_stop=force_stop,
        force_stopped=lambda: len(alive_when_forced) >= 2,
        force_stop_join_seconds=0.1,
        actor_host=new_actor_host(),
    )
    try:
        assert entered.wait(2.0)
        with pytest.raises(RuntimeError, match="did not stop"):
            process.stop()
        assert released == []

        if releases:
            process.stop()
            assert released == [True]
            assert not process._thread.is_alive()
            assert process._turn_runtime_drained.is_set()
        else:
            with pytest.raises(RuntimeError, match="did not stop after forced cleanup"):
                process.stop()
            assert released == []
            assert process._thread.is_alive()
        assert alive_when_forced == [True, True]
    finally:
        release.set()
        process._thread.join(2.0)
        if not process._turn_runtime_drained.is_set():
            process._turn_runtime.drain(2.0)


def test_owned_group_force_close_reaps_a_session_leader() -> None:
    """A session of its own is drained whole by PID group even when it never cooperates."""
    group = _OwnedProcessGroup()
    worker = subprocess.Popen(
        [sys.executable, "-c", "import time\nwhile True:\n    time.sleep(0.05)\n"],
        start_new_session=True,
    )
    try:
        group.register(worker.pid)
        assert group.exists(worker.pid)
        group.force_close()
        # Reap the killed leader so the group holds no zombie remnant before
        # asserting it is drained.
        worker.wait(timeout=2.0)
        assert group.stopped()
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=2.0)
