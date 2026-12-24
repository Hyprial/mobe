# mobe-unbounded-wait-allow: wait - asyncio.wait_for bounds the wait for the uv process
"""Download the Claude SDK once per daemon, outside the start limit (#2237).

A start that finds no cached SDK does not download it. It hands the download to
the one ``SdkDownload`` of the daemon and ends at once with
``SdkDownloadPending``; the actor starts the Agent again when the download has
ended. uv cannot resume a download, so nothing but this module may end one.

The download goes into the shared uv cache, which several uv processes may use
at once. An interrupted one leaves half unpacked packages in ``.tmp*`` at the
top of that cache, about 245 MB each time. The next daemon deletes them before
its first Agent starts, unless another uv holds the lock of the cache. The
``.tmp*`` in ``builds-v0`` are the environments of running Agents: never touch
them.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path

from mobe.core.runtime.ports.interface import SdkDownloadPending, SdkNotDownloadedError
from mobe.kernel import Logger, ProcessFileLock, create_owned_process_group, is_windows_owned_process_group, spawn_kwargs

from ..readiness import startup_stderr_tail

DOWNLOAD_LIMIT_SECONDS = 30 * 60.0
_END_SECONDS = 2.0
_DISK_FULL = re.compile(r"No space left on device|os error (?:28|112)\b")
_NETWORK = re.compile(r"Failed to (?:fetch|download)|error sending request|Could not connect|response body|timed out")


def _cache_of(command: tuple[str, ...]) -> str:
    return command[command.index("--cache-dir") + 1]


class _Run:
    """One download, from its thread's start to its outcome."""

    def __init__(self, command: tuple[str, ...], env: Mapping[str, str], logger: Logger | None) -> None:
        self.cache = _cache_of(command)
        self.failure: str | None = None
        self.ended: float | None = None
        self._group = create_owned_process_group(label="Claude SDK download")
        self._thread = threading.Thread(
            target=self._work, args=(command, dict(env), logger), name="mobe-sdk-download", daemon=True
        )
        self._thread.start()

    @property
    def running(self) -> bool:
        return self.ended is None

    def stop(self) -> None:
        threading.Thread(target=self._group.force_close, name="mobe-sdk-download-stop", daemon=True).start()
        self._thread.join(_END_SECONDS)

    def _work(self, command: tuple[str, ...], env: dict[str, str], logger: Logger | None) -> None:
        began, detail, reason, advice = time.monotonic(), "", None, "请查看日志后手动启动"
        try:
            code, detail = asyncio.run(self._uv(command, env))
            if code != 0:
                reason = "下载程序出错"
                if _NETWORK.search(detail):
                    reason, advice = "连不上下载源，或下载中断", "请检查网络后手动启动"
        except TimeoutError:
            reason, advice = "下载超时", "请检查网络后手动启动"
        except Exception as error:  # noqa: BLE001 - waiting starts need an outcome whatever ended the download
            reason, detail = "无法运行下载程序", f"{type(error).__name__}: {error}"
        if reason is not None:
            if _DISK_FULL.search(detail):
                reason, advice = "磁盘空间不足", "请清理磁盘后手动启动"
            self.failure = f"{SdkNotDownloadedError.MARK}：{reason}。{advice}"
        self.ended = time.monotonic()
        if logger is not None:
            with suppress(OSError):
                logger.info(
                    "worker.sdk_download", failure=reason, stderrTail=detail,
                    elapsedSeconds=round(self.ended - began, 3),
                )

    async def _uv(self, command: tuple[str, ...], env: dict[str, str]) -> tuple[int | None, str]:
        quiet, group = asyncio.subprocess.DEVNULL, self._group
        options = {"stdin": quiet, "stdout": quiet, "stderr": asyncio.subprocess.PIPE, "env": env}
        if is_windows_owned_process_group(group):
            process = await group.spawn(command, **options)
        else:
            process = await asyncio.create_subprocess_exec(*command, **spawn_kwargs(), **options)
        try:
            with suppress(ConnectionError):
                group.register(process.pid)
            _, errors = await asyncio.wait_for(process.communicate(), DOWNLOAD_LIMIT_SECONDS)
            return process.returncode, startup_stderr_tail(errors)
        finally:
            await asyncio.to_thread(group.force_close)
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), _END_SECONDS)


def _sweep(cache: Path) -> list[Path]:
    """Delete the leftovers in ``cache`` unless a uv uses it; return those that are still there."""

    left, lock = tuple(cache.glob(".tmp*")), ProcessFileLock(cache / ".lock")
    if not left or not lock.path.exists():
        return []
    try:
        lock.acquire(timeout=0.0)
    except (OSError, NotImplementedError):
        return []
    try:
        for path in left:
            shutil.rmtree(path, ignore_errors=True)
    finally:
        lock.release()
    return [path for path in left if path.exists()]


class SdkDownload:
    """The one download of a daemon that every start without the SDK waits for."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._run: _Run | None = None
        self._closed = self._swept = False

    @property
    def running(self) -> bool:
        run = self._run
        return run is not None and run.running

    def sweep(self, caches: Iterable[Path], logger: Logger | None) -> None:
        """Delete what interrupted downloads left, once and before the first Agent starts.

        What cannot be deleted, such as a file in use on Windows, is only logged.
        """

        with self._lock:
            if self._swept:
                return
            self._swept = True
            kept = [f"{path.parent.name}/{path.name}" for cache in caches for path in _sweep(cache)]
        if kept and logger is not None:
            with suppress(OSError):
                logger.info("worker.sdk_sweep", notDeleted=kept)

    def refusal(
        self, command: tuple[str, ...], *, env: Mapping[str, str], logger: Logger | None, began: float,
        reconnects: bool = False,
    ) -> Exception | None:
        """Why the start that found no SDK ends now; begins ``command``, the download, if none runs.

        ``began`` is when the start began to look. A download that ended after
        that answers this start too, so one failure never leads to a second
        download by a start that was only slower. An Agent that ``reconnects``
        never repeats a failed one. ``None`` means that this daemon has
        downloaded the SDK, so something else is wrong: the start goes on and
        shows it. All this holds for one cache directory: a download into
        another one, which replaces a damaged cache, is a new download.
        """

        with self._lock:
            run = self._run
            if self._closed:
                return ConnectionError("Claude SDK download is stopping")
            if run is not None and run.ended is not None:
                same = run.cache == _cache_of(command)
                if same and run.failure is None:
                    return SdkDownloadPending(run) if run.ended > began else None
                if same and (run.ended > began or reconnects):
                    return SdkNotDownloadedError(run.failure)
                self._run = None
            if self._run is None:
                self._run = _Run(command, env, logger)
            return SdkDownloadPending(self._run)

    def close(self) -> None:
        """End a running download with the daemon; no later one begins."""

        with self._lock:
            self._closed, run = True, self._run
        if run is not None and run.running:
            run.stop()
