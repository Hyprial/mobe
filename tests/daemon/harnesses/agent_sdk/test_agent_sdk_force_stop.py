"""Card 104164aa (a): the Claude SDK harness force-stops its worker group.

A worker whose graceful stop protocol cannot complete -- it is still resolving
its ``uv`` environment, or ignores the ``stop`` op -- must be reaped by PID
group instead of leaving the wrapper alive-but-unstoppable.  Without a
force-stop hook ``StreamingTurnProcess.stop`` raises after its join timeout,
which the lifecycle remove effect turns into an unbounded re-drive (the hang
this card reproduces).
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk_module
from mobe.kernel import HarnessLaunchSpec, OwnedProcessGroup
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess, IsolatedAgentSdkClient
from mobe.core.edge.adapters.harness.codex.process import PROCESS_FORCE_JOIN_SECONDS, _OwnedProcessGroup
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher

# Emits the ready handshake, then exits cleanly when told to stop -- the normal
# path, used to prove the client owns and registers its worker group without
# leaking the asyncio subprocess pipes.
_READY_WORKER = (
    "import sys, json\n"
    "sys.stdout.write(json.dumps({'type': 'ready'}) + '\\n')\n"
    "sys.stdout.flush()\n"
    "for line in sys.stdin:\n"
    "    if json.loads(line).get('op') == 'stop':\n"
    "        break\n"
)


class _IdleClient:
    """In-memory TurnClient that connects instantly and never spawns a worker."""

    async def __aenter__(self) -> "_IdleClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        return None

    async def receive_response(self) -> AsyncIterator[object]:
        if False:
            yield None

    async def interrupt(self) -> None:
        return None


def _spec() -> HarnessLaunchSpec:
    return HarnessLaunchSpec(harness="claude", name="cc", headless=True, cwd="/work")


def test_claude_wrapper_wires_force_stop_to_its_process_group() -> None:
    proc = ClaudeAgentSdkProcess(_spec(), client_factory=_IdleClient, actor_host_fallback=standalone_actor_host_registry)
    try:
        assert isinstance(proc._process_group, OwnedProcessGroup)
        assert proc._process_group._label == "Claude SDK"
        assert proc._force_stop == proc._process_group.force_close
        assert proc._force_stopped == proc._process_group.stopped
        assert proc._force_stop_join_seconds == PROCESS_FORCE_JOIN_SECONDS
    finally:
        proc.stop()


@pytest.mark.anyio
async def test_sdk_client_uses_job_group_and_portable_spawn_without_windows_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals: list[tuple[int, int]] = []
    released: list[int] = []

    class FakeJobGroup(OwnedProcessGroup):
        def __init__(self) -> None:
            super().__init__(label="Claude SDK")
            self.spawned = False

        async def spawn(self, command: tuple[str, ...], **options: object):
            self.spawned = True
            return await asyncio.create_subprocess_exec(
                *command, start_new_session=True, **options
            )

        def register(self, pid: int) -> None:
            self._pid = pid

        def exists(self, pid: int) -> bool:
            return self._pid == pid

        def signal(self, pid: int, signum: int) -> None:
            signals.append((pid, int(signum)))
            self._pid = None

        def release_if_gone(self, pid: int) -> None:
            released.append(pid)

    job_group = FakeJobGroup()
    monkeypatch.setattr(
        agent_sdk_module,
        "is_windows_owned_process_group",
        lambda group: group is job_group,
    )
    client = IsolatedAgentSdkClient(
        _spec(),
        worker_command=(sys.executable, "-c", _READY_WORKER),
        startup_timeout_seconds=5.0,
        process_group=job_group,
    )
    async with client:
        observed_pid = client.pid
        assert observed_pid is not None
        assert job_group.spawned is True
    assert signals == [(observed_pid, 9)]
    assert released == [observed_pid]

    fallback_client = IsolatedAgentSdkClient(
        _spec(),
        worker_command=(sys.executable, "-c", _READY_WORKER),
        startup_timeout_seconds=5.0,
        process_group=_OwnedProcessGroup(),
    )
    class _WindowsOs:
        name = "nt"

        def __getattr__(self, attr: str) -> object:
            return getattr(__import__("os"), attr)

    monkeypatch.setattr(agent_sdk_module, "os", _WindowsOs())
    async with fallback_client:
        assert fallback_client.pid is not None


def test_sdk_launcher_propagates_the_original_creation_error(monkeypatch) -> None:
    monkeypatch.setattr(agent_sdk_module, "sdk_worker_command", lambda **_: (sys.executable, "-c", _READY_WORKER))
    launcher = HarnessLauncher(
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    failure = RuntimeError("creation observer failed")
    observed = []

    def observe(process) -> None:
        observed.append((process, process.pid))
        raise failure

    try:
        with pytest.raises(RuntimeError) as caught:
            launcher.start_with_observer(_spec(), observe)
        assert caught.value is failure
        (process, pid), = observed
        assert pid is not None
        assert process.pid is None
        assert process.running is False
        assert process._process_group.stopped()
    finally:
        for process, _ in observed:
            if process.running:
                process.stop()


@pytest.mark.anyio
async def test_sdk_client_reaps_its_worker_if_creation_observation_fails() -> None:
    group = _OwnedProcessGroup()
    failure = RuntimeError("creation observer failed")

    def observe() -> None:
        nonlocal spawned
        spawned = client._process
        raise failure

    spawned = None
    client = IsolatedAgentSdkClient(
        _spec(),
        worker_command=(sys.executable, "-c", _READY_WORKER),
        startup_timeout_seconds=5.0,
        process_group=group,
        on_created=observe,
    )
    try:
        with pytest.raises(RuntimeError) as caught:
            async with client:
                pytest.fail("creation failed")
        assert caught.value is failure
        assert spawned is not None and spawned.returncode is not None
        assert group.stopped()
    finally:
        await client._close_process()


@pytest.mark.anyio
async def test_isolated_client_registers_its_own_worker_group() -> None:
    group = _OwnedProcessGroup()
    client = IsolatedAgentSdkClient(
        _spec(),
        worker_command=(sys.executable, "-c", _READY_WORKER),
        startup_timeout_seconds=5.0,
        process_group=group,
    )
    async with client:
        pid = client.pid
        assert pid is not None
        # Spawned with start_new_session, ownership published on entry: the
        # worker sits in its own group, killable by PGID without the daemon.
        assert group.exists(pid)
    # The graceful exit reaps the worker and releases custody.
    assert group.stopped()


def test_owned_group_force_close_reaps_a_session_leader() -> None:
    # The force path the Claude harness now relies on: a worker in its own
    # session is drained whole by PID group even when it never cooperates.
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
