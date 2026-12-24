"""Choose the package source a Claude SDK download uses (#2509).

The source becomes ``--default-index`` of the uv command and nothing else. The
environment stays as it is because the Agent inherits it. uv keeps a separate
cache part per index, so whatever is derived from the started command, such as
the check for a finished download, looks at the source it really used.

Each worker process downloads from one source. A download that is confirmed to
have failed is remembered for its cache in memory, and the next process uses
the other source: a reconnect if uv failed early, else the next start.

Agents that share a cache share the choice for a while. Two of them measuring
at once could pick different sources and download the SDK twice.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from mobe.kernel import Logger, package_source

_CACHE = "--cache-dir"
_INDEX = "--default-index"
_CHOICE_SECONDS = 600.0
_UNMEASURED_SECONDS = 10.0
_LOCK = threading.Lock()
_FAILED: dict[str, package_source.PackageSourceChoice] = {}
_CHOSEN: dict[str, tuple[package_source.PackageSourceChoice, float]] = {}
_FAILED_AT: dict[tuple[str, str], float] = {}

COMMAND_FIRST = "请先在"
START_AGAIN = "下次启动会换用另一个下载源，请再启动一次；或者先在"
CHECK_NETWORK = "官方源和镜像现在都用不了或太慢，请先检查网络，再在"


def _with_index(command: tuple[str, ...], index_url: str | None) -> tuple[str, ...]:
    return command if index_url is None else (*command[:2], _INDEX, index_url, *command[2:])


def _kept(env: Mapping[str, str]) -> bool:
    """Whether the Agent, the user of this daemon or the project it runs in configured uv.

    uv starts in the directory of this process. Without one uv fails by itself.
    """

    try:
        directory = Path.cwd()
    except OSError:
        return True
    return any(package_source.why_not_to_choose(item, directory) is not None for item in (env, os.environ))


def mirror_commands(
    command: tuple[str, ...], env: Mapping[str, str]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The same download from each mirror, to look for a copy made earlier."""

    if _CACHE not in command or _kept(env):
        return ()
    return tuple(
        (source.name, _with_index(command, source.index_url))
        for source in package_source.MIRROR_SOURCES
    )


def _choose(
    cache: str, env: Mapping[str, str], ends: float
) -> package_source.PackageSourceChoice | None:
    """The source for ``cache``: the recent choice, else a new one; ``None`` without time left."""

    if not _LOCK.acquire(timeout=max(0.0, ends - time.monotonic())):
        return None
    try:
        limit = min(ends - time.monotonic(), package_source.LIMIT_SECONDS)
        if limit <= 0:
            return None
        mirrors = package_source.MIRROR_SOURCES
        failed = _FAILED.pop(cache, None)
        recent, until = _CHOSEN.get(cache, (None, 0.0))
        if failed is None and recent is not None and time.monotonic() < until:
            return package_source.PackageSourceChoice(recent.source, "chosen recently")
        following = None
        if failed is None:
            choice = package_source.choose_package_source(env, mirrors=mirrors, limit=limit)
        else:
            following = package_source.next_package_source(env, failed, mirrors=mirrors, limit=limit)
            choice = following or package_source.PackageSourceChoice(
                package_source.OFFICIAL_SOURCE, "no other source"
            )
        settled = following is not None or choice.measured
        _CHOSEN[cache] = (choice, time.monotonic() + (_CHOICE_SECONDS if settled else _UNMEASURED_SECONDS))
        late = _FAILED.get(cache)
        if late is not None and late.source != choice.source:
            _FAILED.pop(cache, None)
        return choice
    finally:
        _LOCK.release()


def _without_measuring(command: tuple[str, ...]) -> tuple[str, ...]:
    """``command`` with the recent choice, which costs no time; the official source without one."""

    cache = command[command.index(_CACHE) + 1]
    recent, until = _CHOSEN.get(cache, (None, 0.0))
    if recent is None or cache in _FAILED or time.monotonic() >= until:
        return command
    return _with_index(command, recent.index_url)


async def choose_sdk_source(
    command: tuple[str, ...],
    *,
    env: Mapping[str, str],
    seconds: float,
    logger: Logger | None,
    stopped: Callable[[], bool] = lambda: False,
) -> tuple[str, ...]:
    """Return ``command`` with the source to download from, within ``seconds``.

    The choice blocks, so it has a thread of its own.  A stop or cancellation
    leaves that thread behind; it ends by itself and its result stays valid.
    """

    if _CACHE not in command or _kept(env):
        return command
    if seconds <= 0:
        return _without_measuring(command)
    found: concurrent.futures.Future[package_source.PackageSourceChoice | None] = concurrent.futures.Future()
    ends = time.monotonic() + seconds

    def choose() -> None:
        try:
            found.set_result(_choose(command[command.index(_CACHE) + 1], env, ends))
        except Exception as error:  # noqa: BLE001 - handed to the waiting start
            found.set_exception(error)

    worker = threading.Thread(target=choose, name="mobe-sdk-source", daemon=True)
    while not found.done():
        if stopped():
            raise ConnectionError("Claude Agent SDK start is stopping")
        if worker.ident is None:
            worker.start()
        await asyncio.sleep(0.02)
    if stopped():
        raise ConnectionError("Claude Agent SDK start is stopping")
    choice = found.result(timeout=0)
    if choice is None:
        return _without_measuring(command)
    if logger is not None:
        logger.info(
            "worker.sdk_source",
            source=choice.source.name,
            reason=choice.reason,
            elapsedSeconds=round(choice.seconds, 3),
        )
    return _with_index(command, choice.index_url)


def _source_of(command: tuple[str, ...]) -> package_source.PackageSource:
    index = command[command.index(_INDEX) + 1] if _INDEX in command else None
    return next(
        (source for source in package_source.MIRROR_SOURCES if source.index_url == index),
        package_source.OFFICIAL_SOURCE,
    )


def note_failed_download(command: tuple[str, ...], env: Mapping[str, str]) -> None:
    """Remember the source of ``command``; call it only if the SDK is confirmed missing.

    A late failure of a source that the cache has already left changes nothing.
    """

    if _CACHE not in command or "--offline" in command or _kept(env):
        return
    cache, source = command[command.index(_CACHE) + 1], _source_of(command)
    _FAILED_AT[cache, source.name] = time.monotonic()
    current = _CHOSEN.get(cache)
    if current is None or current[0].source == source:
        _FAILED[cache] = package_source.PackageSourceChoice(source, "used by a failed download")


def other_source(command: tuple[str, ...], env: Mapping[str, str]) -> tuple[str, ...] | None:
    """The same download from the source that follows a failure, or ``None`` if the user chose one.

    A start checks the copies of every source, so it finds what this downloads
    even when it would itself download from another one.
    """

    if _CACHE not in command or _kept(env):
        return None
    if _INDEX in command:
        at = command.index(_INDEX)
        return (*command[:at], *command[at + 2 :])
    mirrors = mirror_commands(command, env)
    return mirrors[0][1] if mirrors else None


def after_failed_download(
    command: tuple[str, ...], env: Mapping[str, str]
) -> tuple[tuple[str, ...], str]:
    """The download to offer the user after ``command`` failed, and what to say before it.

    The next start changes the source only if the other one may work: not if it
    failed as well lately, nor if the measurement before this download found no
    usable source.
    """

    other = other_source(command, env)
    if other is None:
        return command, COMMAND_FIRST
    cache, source = command[command.index(_CACHE) + 1], _source_of(other)
    failed_at = _FAILED_AT.get((cache, source.name))
    failed = failed_at is not None and time.monotonic() - failed_at < _CHOICE_SECONDS
    chosen = _CHOSEN.get(cache)
    unusable = (
        source != package_source.OFFICIAL_SOURCE
        and chosen is not None
        and chosen[0].source == package_source.OFFICIAL_SOURCE
        and not chosen[0].measured
    )
    return (command, CHECK_NETWORK) if failed or unusable else (other, START_AGAIN)
