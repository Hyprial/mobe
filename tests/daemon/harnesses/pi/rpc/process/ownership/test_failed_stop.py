"""A Pi or Agy stop tells the truth about a child that a stop could not end (#2742).

The child is real and ignores SIGTERM; ``Popen.kill`` does nothing here, because a test
cannot make a child that survives SIGKILL.  The event loop ends with the failed stop and
leaves its pidfd of the child open (Python closes it only when the loop sees the exit), so
the fixture closes that one.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.harness.agy.acp_client import AgyAcpClient
from mobe.core.edge.adapters.harness.agy.process import AgyAcpProcess
from mobe.core.edge.adapters.harness.pi.rpc_process import PiRpcProcess
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agy.conftest import FAKE_ACP, agy_spec

_FAKE_PI = Path(__file__).resolve().parents[6] / "fixtures" / "harnesses" / "fake_pi_rpc.py"
_STUBBORN = """
import runpy, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except BaseException:
    pass
time.sleep(60)
"""


def _state(pid: int) -> str:
    """``gone``, ``Z`` for an ended child nobody has reaped, or its running state."""

    listed = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return listed.stdout.strip()[:1] or "gone"


class _Stubborn:
    def __init__(self, harness: str, tmp_path: Path) -> None:
        command = (sys.executable, "-c", _STUBBORN, str(_FAKE_PI if harness == "pi" else FAKE_ACP))
        if harness == "pi":
            self.process = PiRpcProcess(
                HarnessLaunchSpec(harness="pi", name="worker", headless=True, cwd=str(tmp_path)),
                command=command, env={**os.environ, "FAKE_PI_MODE": "settled"},
                actor_host_fallback=standalone_actor_host_registry,
            )
        else:
            self.process = AgyAcpProcess(
                agy_spec(cwd=str(tmp_path)), command=command, env={"FAKE_ACP_MODE": "normal"},
                actor_host_fallback=standalone_actor_host_registry,
            )
        assert self.process.wait_ready(timeout=15)
        self.pid = self.process.pid
        assert self.pid is not None

    def lives(self) -> bool:
        return _state(self.pid) not in {"gone", "Z"}

    def stop_fails(self) -> None:
        with pytest.raises(RuntimeError, match="did not stop"):
            self.process.stop()

    def end(self) -> None:
        os.kill(self.pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while self.lives():
            assert time.monotonic() < deadline
            time.sleep(0.01)


def _pidfds() -> set[int]:
    found = set()
    for link in Path("/proc/self/fd").glob("*"):
        try:
            if "[pidfd" in os.readlink(link):
                found.add(int(link.name))
        except OSError:
            continue
    return found


@pytest.fixture(params=["pi", "agy"])
def stubborn(request, tmp_path, monkeypatch):
    before = _pidfds()
    monkeypatch.setattr(subprocess.Popen, "kill", lambda _self: None)
    child = _Stubborn(request.param, tmp_path)
    yield child
    if child.lives():
        child.end()
    child.process.stop()
    for descriptor in _pidfds() - before:
        os.close(descriptor)


def test_a_stop_fails_as_long_as_the_child_lives(stubborn) -> None:
    for _ in range(3):
        stubborn.stop_fails()
        assert stubborn.lives()


def test_the_next_stop_confirms_a_child_that_ended_by_itself(stubborn) -> None:
    stubborn.stop_fails()
    stubborn.end()
    stubborn.process.stop()
    stubborn.process.stop()
    assert _state(stubborn.pid) == "gone"


def test_a_pid_that_cannot_be_read_is_not_the_end(stubborn, monkeypatch) -> None:
    stubborn.stop_fails()
    monkeypatch.setattr(type(stubborn.process), "pid", None)
    for _ in range(2):
        stubborn.stop_fails()
        assert stubborn.lives()


def test_repeated_stops_leave_no_further_pidfd_open(stubborn) -> None:
    stubborn.stop_fails()
    opened = len(_pidfds())
    for _ in range(19):
        stubborn.stop_fails()
    assert stubborn.lives() and len(_pidfds()) == opened


def _raise(*_args):
    raise OSError("injected")


@pytest.mark.parametrize("transport", [
    None,
    SimpleNamespace(get_extra_info=_raise),
    SimpleNamespace(get_extra_info=lambda _name: None),
    SimpleNamespace(get_extra_info=lambda _name: SimpleNamespace(poll=_raise)),
], ids=["no-transport", "info-fails", "no-child", "poll-fails"])
def test_an_exit_that_cannot_be_asked_for_is_not_confirmed(transport) -> None:
    from mobe.core.runtime.harness.streaming.protocol import ended_after_loop

    loop = SimpleNamespace(is_closed=lambda: True)
    assert ended_after_loop(SimpleNamespace(_loop=loop, _transport=transport)) is False


@pytest.mark.anyio
async def test_agy_starts_no_second_child_after_a_cancel_while_the_first_lives(tmp_path, monkeypatch) -> None:
    client = AgyAcpClient(
        agy_spec(cwd=str(tmp_path)), command=(sys.executable, "-c", _STUBBORN, str(FAKE_ACP)),
        env={"FAKE_ACP_MODE": "late_chunk_after_cancel"},
    )

    async def collect() -> list[object]:
        return [item async for item in client.receive_response()]

    with monkeypatch.context() as fault:
        fault.setattr(subprocess.Popen, "kill", lambda _self: None)
        await client.__aenter__()
        first = client.pid
        try:
            await client.query("turn1")
            answer = asyncio.create_task(collect())
            await asyncio.sleep(0.05)
            await client.interrupt()
            await answer
            for _ in range(2):
                with pytest.raises(ConnectionError, match="previous agy ACP process has not ended"):
                    await client.query("turn2")
                assert client.pid == first and _state(first) not in {"gone", "Z"}
                assert not client.force_stopped()
        finally:
            os.kill(first, signal.SIGKILL)
    deadline = time.monotonic() + 5
    while not client.force_stopped():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)
    await client.query("turn2")
    try:
        assert client.pid != first
        assert (await collect())[-1].result == "echo:turn2"
    finally:
        await client.__aexit__()
