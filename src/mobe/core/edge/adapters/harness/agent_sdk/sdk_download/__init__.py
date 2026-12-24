"""Download the Claude SDK once per daemon, outside the start limit (#2237).

A start that finds no cached SDK does not download it. It hands the download to
the one ``SdkDownload`` of the daemon and ends at once with
``SdkDownloadPending``; the actor starts the Agent again when the download has
ended. uv cannot resume a download, so nothing but this module may end one.

Each download has a cache directory of its own next to the shared cache and
marks it when uv has verified the SDK in it; starts read it offline. The Python
environment of a running Agent lies in that directory, so a finished copy is
never deleted while the daemon runs: a newer one only takes its mark away. The
next daemon deletes what has no mark before its first Agent starts. A download
that fails deletes its own directory at once. The shared cache, where other uv
processes may be writing, is never cleaned.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from mobe.core.runtime.ports.interface import SdkDownloadPending, SdkNotDownloadedError
from mobe.kernel import Logger, create_owned_process_group, is_windows_owned_process_group, spawn_kwargs

from ..readiness import startup_stderr_tail

DOWNLOAD_LIMIT_SECONDS = 30 * 60.0
_END_SECONDS = 2.0
_COMPLETE = ".mobe-complete"
_DISK_FULL = re.compile(r"No space left on device|os error (?:28|112)\b")
_NETWORK = re.compile(r"Failed to (?:fetch|download)|error sending request|Could not connect|response body|timed out")


def _copies(command: tuple[str, ...]) -> tuple[Path, ...]:
    root = Path(command[command.index("--cache-dir") + 1]).with_name("uv-sdk")
    try:
        return tuple(sorted(path for path in root.iterdir() if path.is_dir()))
    except OSError:
        return ()


def downloaded_copies(command: tuple[str, ...]) -> tuple[Path, ...]:
    """The finished downloads next to the shared cache of ``command``; normally one."""

    return tuple(path for path in _copies(command) if (path / _COMPLETE).is_file())


class _Run:
    """One download, from its thread's start to the removal of what it leaves."""

    def __init__(self, command: tuple[str, ...], env: Mapping[str, str], logger: Logger | None) -> None:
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
        at = command.index("--cache-dir") + 1
        target = Path(command[at]).with_name("uv-sdk") / uuid.uuid4().hex
        try:
            finished = downloaded_copies(command)
            target.mkdir(parents=True)
            code, detail = asyncio.run(self._uv((*command[:at], str(target), *command[at + 1 :]), env))
            if code == 0:
                (target / _COMPLETE).touch()
                for old in finished:
                    with suppress(OSError):
                        (old / _COMPLETE).unlink()
            elif _NETWORK.search(detail):
                reason, advice = "连不上下载源，或下载中断", "请检查网络后手动启动"
            else:
                reason = "下载程序出错"
        except TimeoutError:
            reason, advice = "下载超时", "请检查网络后手动启动"
        except Exception as error:  # noqa: BLE001 - waiting starts need an outcome whatever ended the download
            reason, detail = "无法运行下载程序", f"{type(error).__name__}: {error}"
        if reason is not None:
            shutil.rmtree(target, ignore_errors=True)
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


class SdkDownload:
    """The one download of a daemon that every start without the SDK waits for."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._run: _Run | None = None
        self._closed = self._swept = False

    def sweep(self, command: tuple[str, ...]) -> None:
        """Delete what earlier daemons left without a mark, once and before the first Agent starts."""

        with self._lock:
            if not self._swept:
                self._swept = True
                for left in set(_copies(command)) - set(downloaded_copies(command)):
                    shutil.rmtree(left, ignore_errors=True)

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
        shows it.
        """

        with self._lock:
            run = self._run
            if self._closed:
                return ConnectionError("Claude SDK download is stopping")
            if run is not None and run.ended is not None:
                if run.failure is None:
                    return SdkDownloadPending(run) if run.ended > began else None
                if run.ended > began or reconnects:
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
