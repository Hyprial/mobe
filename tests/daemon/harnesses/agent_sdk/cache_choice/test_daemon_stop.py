"""A daemon that stops during a Claude Agent start leaves no process of that start behind (#2237).

The final cleanup of the daemon ends the processes in its custody. The checks
for a cached SDK run before the worker, so they must be in custody too, and a
check that was ended from outside must not be followed by another process.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess
from mobe.core.runtime.harness.actor import ProcessIoPort
from mobe.kernel import process_birth_identity
from mobe.kernel.impl.contracts.ports import PortAdmission
from tests.daemon.harnesses.agent_sdk.cache_choice.support import Index, Rig, write_wheel

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")


@pytest.fixture
def rig(tmp_path: Path):
    index = Index(write_wheel(tmp_path))
    try:
        yield Rig(tmp_path, index)
    finally:
        index.close()


def _uv(rig: Rig, check: str) -> tuple[str, Path]:
    """A uv whose offline runs do ``check`` and whose other runs are a ready worker; each run records its pid."""

    runs, script = rig.root / "runs", rig.root / "uv"
    runs.touch()
    worker = rig.root / "ready.py"
    worker.write_text("import sys\nprint('{\"type\":\"ready\"}', flush=True)\nsys.stdin.readline()\n", encoding="utf-8")
    script.write_text(
        f'#!/bin/sh\ncase " $* " in *" --offline "*) echo "check $$" >> "{runs}"; {check};; esac\n'
        f'echo "worker $$" >> "{runs}"\nsleep 0.3\nexec "{sys.executable}" "{worker}"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return str(script), runs


def _runs(runs: Path, kind: str = "") -> list[int]:
    return [int(line.split()[1]) for line in runs.read_text().splitlines() if line.startswith(kind)]


def _alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _until(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


class _Start:
    """One start through the real process port and the real custody of a daemon."""

    def __init__(self, rig: Rig, uv: str, actor_host) -> None:
        self.recorded: list[int | None] = []
        self.completions: list[object] = []
        self.process: ClaudeAgentSdkProcess | None = None
        self.custody = OrphanProcessAuthority(
            rig.root / "orphans.json", identity_reader=process_birth_identity, actor_host=actor_host
        )
        start = self

        class Process(ClaudeAgentSdkProcess):
            def _build_client(self):
                return rig.client(uv=uv, on_created=self._observe_worker_creation, process_group=self._process_group)

        class Launcher:
            def start_with_observer(self, spec, on_created):
                def created(process) -> None:
                    on_created(process)
                    start.recorded.append(process.pid)

                process = start.process = Process(spec, actor_host=actor_host, on_created=created)
                process.wait_ready(timeout=20)
                return process

        self.port = ProcessIoPort(
            Launcher(),
            emit=lambda event: (PortAdmission.ACCEPTED, 0),
            delivery_failed=lambda event, error: None,
            generation_reader=lambda: 0,
            identity_reader=process_birth_identity,
            orphan_processes=self.custody,
            process_owner_factory=own_process,
            actor_host=actor_host,
        )
        self.port._handoff = lambda completion, receipt: self.completions.append(completion) or True
        self.port.start("correlation", "claude:a1", 0, 0, rig.client().spec)

    def entries(self) -> list[int | None]:
        return [entry.pid for _, entry, _ in self.custody._registry.final_cleanup_candidates()]

    def close(self) -> None:
        if self.process is not None:
            self.process.stop()
            self.process._startup_settled.set()
        assert self.port.close(time.monotonic() + 5)
        assert self.custody.close(5)


def test_a_daemon_stop_during_a_check_leaves_no_process(rig: Rig, actor_host) -> None:
    uv, runs = _uv(rig, "sleep 60 & wait")
    start = _Start(rig, uv, actor_host)
    try:
        assert _until(lambda: _runs(runs, "check"))
        time.sleep(0.2)

        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            start.custody.final_cleanup(0.3)
        assert start.custody.close(5)

        assert _until(lambda: not any(map(_alive, _runs(runs))), 3), "a process outlived the daemon stop"
        assert _runs(runs, "worker") == []
    finally:
        start.close()
        for pid in filter(_alive, _runs(runs)):
            os.killpg(pid, signal.SIGKILL)


def test_custody_follows_the_start_from_the_checks_to_the_worker(rig: Rig, actor_host) -> None:
    uv, runs = _uv(rig, "sleep 0.3; exit 1")
    start = _Start(rig, uv, actor_host)
    try:
        assert _until(lambda: start.completions, 20)

        (completion,), (worker,) = start.completions, _runs(runs, "worker")
        assert completion.error is None
        assert len(_runs(runs, "check")) == 2
        assert start.recorded == _runs(runs)
        assert completion.pid == worker
        assert start.entries() == [worker]
    finally:
        start.close()
        for pid in filter(_alive, _runs(runs)):
            os.killpg(pid, signal.SIGKILL)


@pytest.mark.anyio
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL])
async def test_nothing_is_started_after_a_check_that_was_ended_from_outside(rig: Rig, signum: int) -> None:
    uv, runs = _uv(rig, "sleep 60 & wait")
    client = rig.client(uv=uv)
    start = asyncio.create_task(client.__aenter__())
    try:
        assert await asyncio.to_thread(_until, lambda: client._process_group.liveness().pid is not None)
        assert await asyncio.to_thread(_until, lambda: _runs(runs))
        os.killpg(_runs(runs)[0], signum)

        await asyncio.to_thread(_until, lambda: start.done() or len(_runs(runs)) > 1)
        assert len(_runs(runs)) == 1, "another process was started"
        with pytest.raises(ConnectionError, match="ended from outside"):
            await start
        assert rig.log.sources == []
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)
        for pid in filter(_alive, _runs(runs)):
            os.killpg(pid, signal.SIGKILL)


@pytest.mark.anyio
async def test_a_check_that_custody_refuses_is_ended_and_ends_the_start(rig: Rig) -> None:
    uv, runs = _uv(rig, "sleep 60 & wait")

    def refuse() -> None:
        raise RuntimeError("custody is closed")

    with pytest.raises(RuntimeError, match="custody is closed"):
        await rig.client(uv=uv, on_created=refuse).__aenter__()

    assert _runs(runs, "worker") == []
    assert await asyncio.to_thread(_until, lambda: not any(map(_alive, _runs(runs))), 3)
