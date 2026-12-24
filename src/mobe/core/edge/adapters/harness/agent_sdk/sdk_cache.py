# mobe-unbounded-wait-allow: wait - asyncio.timeout_at and asyncio.wait_for bound both waits for the check process
"""Choose the uv cache that a Claude Agent start reads the SDK from (#2237).

0.5.6.2 kept one SDK copy per Agent. #1919 moved to one cache shared by a
MOBE_HOME, which is empty after an update, so the first start had to download
the whole SDK inside the start limit. A start now uses the Agent's own old
cache if it is complete, else the shared one, else it downloads as before.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import signal
import subprocess
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path

from mobe.core.runtime.ports.interface import SdkNotDownloadedError
from mobe.kernel import Logger, OwnedProcessGroup, hidden_subprocess_kwargs

OFFLINE_CHECK_SECONDS = 20.0
_REAP_SECONDS = 1.0
MISSING_CHECK_SECONDS = 2.0
_POSIX_UV_CONFIG_FILES = (Path("/etc/xdg/uv/uv.toml"), Path("/etc/uv/uv.toml"))
_ENDED_FROM_OUTSIDE = frozenset({-15, -9, 128 + 15, 128 + 9})
_VERIFY_SDK = """\
import csv
import importlib.metadata
import pathlib
import sys

distribution = importlib.metadata.distribution("claude-agent-sdk")
if distribution.version != sys.argv[1]:
    raise SystemExit("the cached Claude SDK has the wrong version")
files = list(distribution.files or [])
raw = distribution.read_text("RECORD")
if not files or raw is None:
    raise SystemExit("the cached Claude SDK has no RECORD")
present = {str(record) for record in files}
for name, _, _ in csv.reader(raw.splitlines()):
    if name not in present:
        raise SystemExit("a file from the Claude SDK RECORD is missing")
for record in files:
    path = pathlib.Path(record.locate())
    if not path.is_file():
        raise SystemExit("a file from the Claude SDK RECORD is missing")
    if record.size is not None and path.stat().st_size != record.size:
        raise SystemExit("a file from the Claude SDK RECORD has the wrong size")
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


async def choose_sdk_cache(
    command: tuple[str, ...],
    *,
    spawn: Callable[..., Awaitable[asyncio.subprocess.Process]],
    started: Callable[[asyncio.subprocess.Process], None],
    group: OwnedProcessGroup,
    env: Mapping[str, str],
    logger: Logger | None,
) -> tuple[str, ...]:
    """Return the command to start: offline from a complete cache, else unchanged.

    ``OFFLINE_CHECK_SECONDS`` covers the whole choice, both checks and their
    cleanup, because it counts against the 60 s start limit: in the worst case
    the real start keeps 40 s. The end of it is kept for the cleanup of a
    check: the checks must end before that, and no further check begins then.
    A check that passed in time keeps its result. Checks normally take well
    under a second. In #1919 starts with a full cache took 12 and 21 s on a slow
    disk; a much shorter limit would take a full cache there for a missing one
    and download again.
    """

    choices = offline_commands(command)
    if not choices:
        return command
    began = time.monotonic()
    source = "network"
    loop = asyncio.get_running_loop()
    checks_end = loop.time() + OFFLINE_CHECK_SECONDS - 2 * _REAP_SECONDS
    for name, candidate in choices:
        await settled(group)
        if loop.time() >= checks_end:
            break
        if await _starts_offline(
            candidate, spawn=spawn, started=started, group=group, env=env, checks_end=checks_end
        ):
            source, command = name, candidate
            break
    await settled(group)
    if logger is not None:
        elapsed = round(time.monotonic() - began, 3)
        logger.info("worker.sdk_cache", source=source, elapsedSeconds=elapsed)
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


async def _starts_offline(
    command: tuple[str, ...],
    *,
    spawn: Callable[..., Awaitable[asyncio.subprocess.Process]],
    started: Callable[[asyncio.subprocess.Process], None],
    group: OwnedProcessGroup,
    env: Mapping[str, str],
    checks_end: float,
) -> bool:
    """Whether uv can build the environment of ``command`` without network.

    uv builds the environment of the real start and checks the SDK's RECORD in
    it instead of running the worker. The same uv options give the check and the
    worker the same hardlinked or copied files. Missing files, a wrong size, or
    a wrong version mean "not available"; any other error of the check means
    the same, and a real fault is reported by the start that follows. No SDK
    module is imported and no hash is calculated. ``checks_end`` (loop time)
    limits the start of the check and the wait for it, not its cleanup. The check belongs to the worker's process
    group, so a stop ends it as well. The group refuses a check that is over
    before it is registered; its exit code still counts.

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
        async with asyncio.timeout_at(checks_end):
            try:
                process = await spawn(
                    _check_command(command), stdin=quiet, stdout=quiet, stderr=quiet, env=env
                )
            except Exception:  # noqa: BLE001 - every failed check falls back to today's start
                return False
            try:
                group.register(process.pid)
            except ConnectionError:
                pass
            else:
                started(process)
            code = await process.wait()
    except TimeoutError:
        return False
    finally:
        if process is not None:
            group.signal(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=_REAP_SECONDS)
    if code in _ENDED_FROM_OUTSIDE and not group.stop_requested:
        raise ConnectionError("the check for a cached Claude SDK was ended from outside")
    return code == 0


def sdk_is_missing(command: tuple[str, ...], env: Mapping[str, str]) -> bool:
    """Whether the shared cache is confirmed not to hold the SDK that ``command`` downloads.

    Call it after the download has ended: a check waits for uv's lock on it.
    The first run leaves the SDK out; only if that works does a failure of the
    second mean a missing SDK. A timeout or an error confirms nothing.
    """

    offline = (*dict(offline_commands(command))["shared"][:-1], "--version")
    at = offline.index("--with")
    ends = time.monotonic() + MISSING_CHECK_SECONDS

    def code(argv: tuple[str, ...]) -> int:
        return subprocess.run(
            argv, env=dict(env), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=max(0.01, ends - time.monotonic()), **hidden_subprocess_kwargs(),
        ).returncode

    try:
        return code((*offline[:at], *offline[at + 2 :])) == 0 and code(offline) > 0
    except (OSError, subprocess.SubprocessError):
        return False


def _download_config_args(command: tuple[str, ...], *, windows: bool) -> tuple[str, ...]:
    """Pin the system configuration visible to the worker, not to the terminal.

    The worker does not inherit XDG_CONFIG_DIRS, so uv searches its POSIX
    defaults. On Windows uv looks below SYSTEMDRIVE, which the worker also
    does not inherit. The shell's user or project config may choose another index.
    """
    if any(
        value in ("--config-file", "--no-config") or value.startswith("--config-file=")
        for value in command[1:-1]
    ):
        return ()
    if not windows:
        for path in _POSIX_UV_CONFIG_FILES:
            with suppress(OSError):
                if path.is_file():
                    return ("--config-file", str(path))
    return ("--no-config",)


def sdk_not_downloaded_text(command: tuple[str, ...], *, windows: bool) -> str:
    """What failed and what to do, with ``--version`` in place of the worker of the real command.

    PowerShell runs a quoted program only after ``&``; typographic quotes also
    end its single-quoted strings.
    """

    argv = (command[0], *_download_config_args(command, windows=windows), *command[1:-1], "--version")
    line = shlex.join(argv)
    if windows:
        line = "& " + " ".join("'" + re.sub("(['‘’‚‛])", r"\1\1", item) + "'" for item in argv)
    return (
        f"{SdkNotDownloadedError.MARK}，所以这个 Agent 没有启动。请先在{'PowerShell' if windows else '终端'}"
        f"运行下面的命令（需要联网），命令完成后再启动这个 Agent：\n{line}"
    )
