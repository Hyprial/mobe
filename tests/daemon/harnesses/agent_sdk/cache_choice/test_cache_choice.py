"""A start takes the SDK from a cache that already has it, and downloads only without one (#2237).

0.5.6.2 kept one SDK copy per Agent; #1919 moved to one shared cache, which is
empty after an update. The starts here run the real uv against a loopback index
that counts every request.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.agent_sdk import sdk_cache
from tests.daemon.harnesses.agent_sdk.cache_choice.support import ExitedCheck, Index, Log, Rig, SlowToStop, write_wheel

pytestmark = pytest.mark.anyio


@pytest.fixture
def rig(tmp_path: Path):
    index = Index(write_wheel(tmp_path))
    try:
        yield Rig(tmp_path, index)
    finally:
        index.close()


async def _start(client) -> None:
    async with client:
        assert client.last_ready is not None


def _cached_file(rig: Rig, relative: str, *, shared: bool = False) -> Path:
    cache = rig.shared if shared else rig.own("a1")
    found = list(cache.glob(f"archive-v*/*/{relative}"))
    assert len(found) == 1
    return found[0]


def _remove_cached_file(rig: Rig, relative: str) -> list[Path]:
    found = list(rig.own("a1").glob(f"archive-v*/**/{relative}"))
    assert len(found) >= 2
    for path in found:
        path.unlink()
    return found


async def test_a_damaged_old_cache_falls_back_to_the_shared_one(rig: Rig) -> None:
    rig.fill()
    await _start(rig.client())
    rig.fill(shared=True)
    _remove_cached_file(rig, "claude_agent_sdk/__init__.py")

    client = rig.client()
    await _start(client)

    assert rig.log.sources == ["shared"]
    assert rig.index.requests == []
    assert client.command[client.command.index("--cache-dir") + 1] == str(rig.shared)
    assert "--offline" in client.command


async def test_a_damaged_old_cache_without_a_shared_one_is_downloaded_again(rig: Rig) -> None:
    rig.fill()
    await _start(rig.client())
    damaged = _remove_cached_file(rig, "claude_agent_sdk/__init__.py")

    client = rig.client()
    await _start(client)

    assert rig.log.sources == ["network"]
    assert rig.index.downloads == 1
    assert "--offline" not in client.command
    assert client.command[client.command.index("--cache-dir") + 1] == str(rig.shared)
    assert not any(path.exists() for path in damaged)
    assert _cached_file(rig, "claude_agent_sdk/__init__.py", shared=True).is_file()


async def test_a_truncated_claude_executable_makes_the_old_cache_unusable(rig: Rig) -> None:
    rig.fill()
    rig.fill(shared=True)
    _cached_file(rig, "claude_agent_sdk/_bundled/claude").write_bytes(b"")

    client = rig.client()
    await _start(client)

    assert rig.log.sources == ["shared"]
    assert rig.index.requests == []
    assert "--offline" in client.command


async def _choose(spawn, group: SlowToStop, log: Log) -> tuple[str, ...]:
    return await sdk_cache.choose_sdk_cache(
        ("uv", "run", "--cache-dir", "shared", "worker"),
        spawn=spawn, started=lambda process: None, group=group, env={}, logger=log,
    )


async def test_a_full_shared_cache_is_used_without_the_network(rig: Rig) -> None:
    rig.fill(shared=True)

    client = rig.client()
    await _start(client)

    assert rig.index.requests == []
    assert rig.log.sources == ["shared"]
    assert client.command[client.command.index("--cache-dir") + 1] == str(rig.shared)
    assert "--offline" in client.command


async def test_two_agents_start_from_their_own_old_caches_after_an_update(rig: Rig) -> None:
    for name in ("a1", "a2"):
        rig.fill(name)

    for name in ("a1", "a2"):
        client = rig.client(name)
        await _start(client)
        assert rig.index.requests == []
        assert rig.log.sources == ["agent"]
        assert "--cache-dir" not in client.command
        assert "--offline" in client.command

    assert not list(rig.shared.rglob("claude_agent_sdk*"))


async def test_an_old_cache_is_used_only_by_its_own_agent(rig: Rig) -> None:
    rig.fill("a1")

    await _start(rig.client("a2"))

    assert rig.log.sources == ["network"]
    assert rig.index.downloads == 1


async def test_without_a_cache_the_sdk_is_downloaded_into_the_shared_one(rig: Rig) -> None:
    client = rig.client()
    await _start(client)

    assert rig.log.sources == ["network"]
    assert "--offline" not in client.command
    assert rig.index.downloads == 1
    assert list(rig.shared.rglob("claude_agent_sdk"))

    await _start(rig.client("a2"))
    assert rig.log.sources == ["shared"]
    assert rig.index.downloads == 1


@pytest.mark.parametrize("lost", ["archive-v0", "simple-v*"])
async def test_an_incomplete_old_cache_is_not_used(rig: Rig, lost: str) -> None:
    rig.fill()
    removed = list(rig.own("a1").glob(lost)) + (
        list(rig.own("a1").glob("environments-v*")) if lost == "archive-v0" else []
    )
    assert removed
    for directory in removed:
        shutil.rmtree(directory)

    await _start(rig.client())

    assert rig.log.sources == ["network"]
    assert rig.index.downloads == 1


_HANG = "sleep 60 & wait"


def _hanging_uv(rig: Rig, own: str = _HANG) -> tuple[str, Path]:
    """A uv whose offline checks hang with a child of their own; every run records its process group.

    ``own`` replaces what an offline run with the Agent's own cache does.
    """

    runs = rig.root / "runs"
    slow = rig.root / "uv"
    slow.write_text(
        "#!/bin/sh\n"
        f'echo $$ >> "{runs}"\n'
        f'case " $* " in *" --offline "*" --cache-dir "*) {_HANG};; *" --offline "*) {own};; esac\n'
        f'exec "{rig.uv}" "$@"\n',
        encoding="utf-8",
    )
    slow.chmod(0o755)
    return str(slow), runs


def _assert_ended(runs: Path, count: int) -> None:
    groups = [int(line) for line in runs.read_text().split()]
    assert len(groups) == count
    for group in groups:
        with pytest.raises(ProcessLookupError):
            os.killpg(group, 0)


@pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")
@pytest.mark.parametrize(("own", "count"), [(_HANG, 2), ("sleep 1; exit 1", 3)], ids=["both-hang", "slow-then-hang"])
async def test_the_checks_together_delay_the_worker_by_one_limit_and_leave_no_process(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, own: str, count: int
) -> None:
    rig.fill(shared=True)
    uv, runs = _hanging_uv(rig, own)
    monkeypatch.setattr(sdk_cache, "OFFLINE_CHECK_SECONDS", 5.0)
    client = rig.client(uv=uv)
    spawn, spawned = client._spawn, []

    async def record(command: tuple[str, ...], **options: object):
        spawned.append((time.monotonic(), "--offline" in command))
        return await spawn(command, **options)

    monkeypatch.setattr(client, "_spawn", record)
    began = time.monotonic()
    await _start(client)

    worker_began, offline = spawned[-1]
    assert not offline
    assert worker_began - began <= sdk_cache.OFFLINE_CHECK_SECONDS + 0.5
    assert rig.log.sources == ["unchecked"]
    _assert_ended(runs, count)


@pytest.mark.parametrize(("code", "source"), [(0, "agent"), (1, "unchecked")], ids=["passed", "failed"])
async def test_cleanup_that_crosses_the_limit_is_finished_and_keeps_the_result(
    monkeypatch: pytest.MonkeyPatch, code: int, source: str
) -> None:
    monkeypatch.setattr(sdk_cache, "OFFLINE_CHECK_SECONDS", 2.5)
    group, log = SlowToStop(seconds=0.8), Log()
    spawned: list[tuple[str, ...]] = []

    async def spawn(command: tuple[str, ...], **options: object) -> ExitedCheck:
        spawned.append(command)
        return ExitedCheck(code)

    chosen = await _choose(spawn, group, log)

    assert group.seen_stopped
    assert log.sources == [source]
    assert ("--offline" in chosen) == (code == 0)
    assert len(spawned) == 1


@pytest.mark.parametrize("code", [-15, -9, 143, 137])
async def test_a_check_ended_by_a_signal_is_not_taken_for_a_missing_cache(code: int) -> None:
    group, log = SlowToStop(seconds=0.0), Log()
    spawned: list[tuple[str, ...]] = []

    async def spawn(command: tuple[str, ...], **options: object) -> ExitedCheck:
        spawned.append(command)
        return ExitedCheck(code)

    with pytest.raises(ConnectionError, match="ended from outside"):
        await _choose(spawn, group, log)

    assert len(spawned) == 1
    assert log.sources == []


async def test_nothing_is_started_while_the_last_check_is_still_ending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk_cache, "_REAP_SECONDS", 0.2)
    group, log = SlowToStop(seconds=0.6), Log()
    spawned: list[tuple[str, ...]] = []

    async def spawn(command: tuple[str, ...], **options: object) -> ExitedCheck:
        assert group.stopped()
        spawned.append(command)
        return ExitedCheck(0)

    for started in (1, 1):
        with pytest.raises(ConnectionError, match="has not ended yet"):
            await _choose(spawn, group, log)
        assert len(spawned) == started
    await asyncio.sleep(0.3)
    group.seconds = 0.0
    chosen = await _choose(spawn, group, log)

    assert "--offline" in chosen
    assert log.sources == ["agent"]


async def test_a_check_that_ends_before_it_is_registered_keeps_its_result() -> None:
    group, log = SlowToStop(seconds=0.0, refuses=True), Log()

    async def spawn(command: tuple[str, ...], **options: object) -> ExitedCheck:
        return ExitedCheck(0)

    await _choose(spawn, group, log)

    assert log.sources == ["agent"]


@pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")
async def test_an_old_cache_is_used_while_another_agent_holds_up_the_shared_one(rig: Rig) -> None:
    rig.fill()
    uv, runs = _hanging_uv(rig, own=":")

    began = time.monotonic()
    await _start(rig.client(uv=uv))

    assert rig.log.sources == ["agent"]
    assert rig.index.requests == []
    assert time.monotonic() - began < 10
    _assert_ended(runs, 2)


@pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")
async def test_a_stop_during_the_check_leaves_no_process(rig: Rig) -> None:
    uv, runs = _hanging_uv(rig)
    client = rig.client(uv=uv)
    start = asyncio.create_task(client.__aenter__())
    async with asyncio.timeout(10):
        while not runs.exists() or client._process_group.liveness().pid is None:
            await asyncio.sleep(0.01)

    began = time.monotonic()
    await asyncio.to_thread(client._process_group.force_close)
    with pytest.raises(ConnectionError, match="stopping"):
        await start

    assert time.monotonic() - began < 3
    assert client._process_group.stopped()
    assert rig.index.requests == []
    assert rig.log.sources == []
    _assert_ended(runs, 1)


async def test_the_bundled_sdk_is_started_without_a_check(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entry = tmp_path / "bundled.py"
    entry.write_text("print('{\"type\":\"ready\"}', flush=True); input()\n", encoding="utf-8")
    monkeypatch.setenv("MOBE_BUNDLED_SDK_BOOTSTRAP", str(entry))

    client = rig.client()
    await _start(client)

    assert client.command == (sys.executable, "-I", "-S", "-B", str(entry))
    assert rig.log.sources == []
