# mobe-unbounded-wait-allow: wait - asyncio.timeout_at and asyncio.wait_for bound both waits for the check process
"""Choose the uv cache that a Claude Agent start reads the SDK from (#2237).

0.5.6.2 kept one SDK copy per Agent. #1919 moved to one cache shared by a
MOBE_HOME, which is empty after an update, so the first start had to download
the whole SDK inside the start limit. A start now uses the Agent's own old
cache if it is complete, else the shared one. Without either the daemon
downloads it into the shared one before the next start.
"""

from __future__ import annotations

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path

from mobe.kernel import Logger, OwnedProcessGroup

from .sdk_download import SdkDownload

CHECK_SECONDS = {"agent": 14.0, "shared": 22.0}
_REAP_SECONDS = 1.0
_ENDED_FROM_OUTSIDE = frozenset({-15, -9, 128 + 15, 128 + 9})
_DAMAGED = 97
_MAX_SHARED_CACHES = 3
_VERIFY_SDK = """\
import csv
import importlib.metadata
import pathlib
import sys

def damaged(version):
    distribution = importlib.metadata.distribution("claude-agent-sdk")
    files = list(distribution.files or [])
    raw = distribution.read_text("RECORD")
    if distribution.version != version or not files or raw is None:
        return True
    present = {str(record) for record in files}
    if any(row[0] not in present for row in csv.reader(raw.splitlines())):
        return True
    for record in files:
        path = pathlib.Path(record.locate())
        if not path.is_file() or record.size not in (None, path.stat().st_size):
            return True
    return False

try:
    found = damaged(sys.argv[1])
except Exception:
    found = True
raise SystemExit(97 if found else 0)
"""


def _check_command(command: tuple[str, ...]) -> tuple[str, ...]:
    """Check the files of the isolated environment that the same uv command builds."""

    package = next((value for value in command if value.startswith("claude-agent-sdk==")), None)
    if package is None:
        return (*command[:-1], "--version")
    return (*command[:-1], "-c", _VERIFY_SDK, package.partition("==")[2])


def offline_commands(command: tuple[str, ...]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The starts without network: from the Agent's own cache, then from the shared one.

    uv locks a package in a cache while it downloads it, and an offline start
    waits for that lock. The Agent's own cache comes first, because a download
    of another Agent into the shared cache must not hold up a start that needs
    no download.

    0.5.6.2 passed no ``--cache-dir`` and uv took the cache of the Agent's own
    environment. The same command without the option finds it on every
    platform. Without ``--offline`` uv still asks the index and fails when the
    network is down. A command without a shared cache has no other choice.
    """

    if "--cache-dir" not in command:
        return ()
    at = command.index("--cache-dir")
    shared = (*command[:2], "--offline", *command[2:])
    return ("agent", (*shared[: at + 1], *shared[at + 3 :])), ("shared", shared)


def _shared_caches(command: tuple[str, ...]) -> list[Path]:
    """The directories that can be the shared cache of ``command``, oldest first."""

    first = Path(command[command.index("--cache-dir") + 1])
    return [first, *(first.with_name(f"{first.name}-{n}") for n in range(2, _MAX_SHARED_CACHES + 1))]


def _in_shared_cache(command: tuple[str, ...], *, damaged: Path | None = None) -> tuple[str, ...]:
    """``command`` with the newest shared cache, or with the one after ``damaged``.

    ``command`` names the first of these directories. Two starts that find the
    same one damaged choose the same replacement.

    uv does not repair an unpacked package whose files were changed: measured
    with 0.13.8, ``--refresh``, ``--reinstall`` and ``uv cache clean`` all keep
    the damaged files. Another cache directory is the only thing that makes it
    download the package again and keep it. The damaged one stays, because running
    Agents may use its files. The number of directories is limited in case a
    sound SDK is ever taken for a damaged one.
    """

    at = command.index("--cache-dir") + 1
    caches = _shared_caches(command)
    if damaged is None:
        number = max(n for n, cache in enumerate(caches) if n == 0 or cache.is_dir())
    else:
        number = min(caches.index(damaged) + 1, _MAX_SHARED_CACHES - 1)
    return (*command[:at], str(caches[number]), *command[at + 1 :])


async def choose_sdk_cache(
    command: tuple[str, ...],
    *,
    spawn: Callable[..., Awaitable[asyncio.subprocess.Process]],
    started: Callable[[asyncio.subprocess.Process], None],
    group: OwnedProcessGroup,
    env: Mapping[str, str],
    logger: Logger | None,
    failed: set[tuple[str, ...]] | None = None,
    download: SdkDownload | None = None,
    reconnects: bool = False,
) -> tuple[str, ...]:
    """Return the command to start: offline from a complete cache, else with the network.

    Each check has its own limit in ``CHECK_SECONDS``: one that hangs says
    nothing about the other cache. Both count against the 60 s start limit; if
    both hang, the real start keeps 20 s after their cleanup. Checks normally
    take well under a second. In #1919 starts with a full shared cache took 12
    and 21 s on a slow disk, so its check gets more than that.

    ``failed`` holds the offline commands with which this Agent process has
    already failed before it was ready. They are not used again until a start
    with the network was tried, because a file can be damaged at its full size.
    A shared cache that a check found damaged is replaced, not used again.

    uv may lock the shared cache during a download, so it is not checked then,
    and a check that a download overtook without a result waits for it as well.
    A start ends with the refusal of ``download`` only if a check confirmed that
    the shared cache, which the download fills, lacks a sound SDK. A check
    without a result and a copy that was skipped confirm nothing: the start goes
    on, as it does when the daemon has already downloaded the SDK.
    """

    if "--cache-dir" not in command:
        return command
    if download is not None:
        await asyncio.to_thread(download.sweep, _shared_caches(command), logger)
    first, at = command, command.index("--cache-dir") + 1
    command = shared = _in_shared_cache(first)
    failed = set() if failed is None else failed
    began = time.monotonic()
    source, lacking, refusal = "network", False, None
    loop = asyncio.get_running_loop()
    for name, candidate in offline_commands(shared):
        if name == "shared" and download is not None and download.running:
            lacking = True
            break
        if candidate in failed:
            continue
        await settled(group)
        code = await _offline_exit_code(
            candidate, spawn=spawn, started=started, group=group, env=env,
            check_ends=loop.time() + CHECK_SECONDS[name],
        )
        if code == 0:
            source, command = name, candidate
            break
        lacking = name == "shared" and (code is not None or download is not None and download.running)
        if lacking and code == _DAMAGED:
            command = _in_shared_cache(first, damaged=Path(shared[at]))
    await settled(group)
    if source == "network":
        if lacking and download is not None:
            refusal = download.refusal(
                (*command[:-1], "--version"), env=env, logger=logger, began=began, reconnects=reconnects
            )
        if refusal is None:
            failed.clear()
    if logger is not None:
        elapsed = round(time.monotonic() - began, 3)
        logger.info("worker.sdk_cache", source=source, elapsedSeconds=elapsed)
    if refusal is not None:
        raise refusal
    return command


async def settled(group: OwnedProcessGroup) -> None:
    """Make sure that the next process can be started and owned by ``group``.

    The group owns one process at a time: a process started before the last one
    is gone would be refused on Windows and would replace its owner on POSIX. A
    group that is still busy, or that was told to stop, ends this start with an
    error; the first one is retried like any failed start.
    """

    deadline = time.monotonic() + _REAP_SECONDS
    while not group.stop_requested and not group.stopped():
        if time.monotonic() >= deadline:
            raise ConnectionError("the last Claude SDK process has not ended yet")
        await asyncio.sleep(0.01)
    if group.stop_requested:
        raise ConnectionError("Claude SDK process is stopping")


async def _offline_exit_code(
    command: tuple[str, ...],
    *,
    spawn: Callable[..., Awaitable[asyncio.subprocess.Process]],
    started: Callable[[asyncio.subprocess.Process], None],
    group: OwnedProcessGroup,
    env: Mapping[str, str],
    check_ends: float,
) -> int | None:
    """The exit code of a check that uv can build the environment of ``command`` without network.

    uv builds the environment of the real start and checks the SDK's RECORD in
    it instead of running the worker. The same uv options give the check and the
    worker the same hardlinked or copied files. Missing files, a wrong size, or
    a wrong version give ``_DAMAGED``. Another code or ``None`` only says that
    this cache cannot be used now; a real fault is reported by the start that
    follows. No SDK module is imported and no hash is calculated.
    ``check_ends`` (loop time) limits the start of the check and the wait for
    it, not its cleanup. The check belongs to the worker's process group, so a
    stop ends it as well. The group refuses a check that is over before it is
    registered; its exit code still counts.

    ``started`` puts a registered check in the custody of the daemon, whose
    final cleanup ends only what it knows; its error ends this start. That
    cleanup sends SIGTERM, then SIGKILL, and does not tell the group. uv reports
    a signal that ended its child as 128 + signal. A check that ended this way
    says nothing about the cache, and a process started after it could outlive
    the daemon, so it ends this start too, which is retried like any failed one.
    """

    quiet = asyncio.subprocess.DEVNULL
    process = None
    try:
        async with asyncio.timeout_at(check_ends):
            try:
                process = await spawn(
                    _check_command(command), stdin=quiet, stdout=quiet, stderr=quiet, env=env
                )
            except Exception:  # noqa: BLE001 - every failed check falls back to today's start
                return None
            try:
                group.register(process.pid)
            except ConnectionError:
                pass
            else:
                started(process)
            code = await process.wait()
    except TimeoutError:
        return None
    finally:
        if process is not None:
            group.signal(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=_REAP_SECONDS)
    if code in _ENDED_FROM_OUTSIDE and not group.stop_requested:
        raise ConnectionError("the check for a cached Claude SDK was ended from outside")
    return code
