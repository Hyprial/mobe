# mobe-unbounded-wait-allow: wait - every process.wait is bounded by asyncio.wait_for and every condition wait by its remaining time
"""Prepare the pinned Claude Agent SDK before a worker start is timed (#2237).

``uv run --with claude-agent-sdk==X`` downloads about 140 MB when its cache is
empty.  Inside the start timeout that download is killed and begins again at
byte zero, once per Agent.  One :class:`AgentSdkDependency` per daemon owns the
download instead: every caller shares it, and a start that finds it unfinished
is deferred rather than failed.

uv keeps a separate cache part per package index, and an Agent with its own
runtime context does not see the user's ``uv.toml`` while an older one does.
The preparation therefore uses the private configuration directory first and
the user's only when that one fails and the user has a ``uv.toml``.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

from mobe.core.edge.adapters.harness import agent_sdk
from mobe.core.runtime.ports.interface import (
    NO_PROXY_ENVIRONMENT_NAMES,
    PROXY_ENVIRONMENT_NAMES,
    derived_proxy_environment,
    summarize_stderr,
)
from mobe.kernel import (
    OwnedProcessGroup,
    capped_exponential,
    create_owned_process_group,
    is_windows_owned_process_group,
    spawn_kwargs,
)

CHECK_LIMIT_SECONDS = 15.0
AUTOMATIC_CHECK_WAIT_SECONDS = 5.0
DOWNLOAD_LIMIT_SECONDS = 30 * 60.0
RETRY_BASE_SECONDS = 5.0
RETRY_CAP_SECONDS = 60.0
DOWNLOAD_WAITERS = 2
CLOSE_LIMIT_SECONDS = 2.0

_IMPORT_PROGRAM = ("-c", "import claude_agent_sdk")
_STDERR_TAIL_BYTES = 16 * 1024
_REASON_CHARACTERS = 300
_URL_USERINFO = re.compile(r"(?<=://)[^/\s@]+@")
_CHILD_ENVIRONMENT_NAMES = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "SYSTEMROOT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    *PROXY_ENVIRONMENT_NAMES,
    *NO_PROXY_ENVIRONMENT_NAMES,
)

_UNKNOWN = "unknown"
_CHECKING = "checking"
_DOWNLOADING = "downloading"
_FAILED = "failed"
_READY = "ready"


class DependencyLog(Protocol):
    """The daemon's structured log entry point."""

    def __call__(self, level: str, component: str, event: str, /, **fields: object) -> None: ...


class AgentSdkDependencyPending(RuntimeError):
    """The start did not begin: its dependency is still being prepared.

    The message is for an Agent that is started again without the user;
    ``first_start_message`` is for one nobody starts again.
    """

    start_precondition_failure = True
    start_deferred = True

    def __init__(self, message: str, first_start_message: str | None = None) -> None:
        super().__init__(message)
        self.first_start_message = first_start_message or message


class AgentSdkDependency:
    """Single owner of the SDK download for one uv cache directory.

    Work happens on one background thread per attempt.  An attempt starts only
    when a caller asks for the dependency, so a daemon without a Claude Agent
    never downloads anything.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        log: DependencyLog,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        check_limit_seconds: float = CHECK_LIMIT_SECONDS,
        automatic_check_wait_seconds: float = AUTOMATIC_CHECK_WAIT_SECONDS,
        download_limit_seconds: float = DOWNLOAD_LIMIT_SECONDS,
        retry_base_seconds: float = RETRY_BASE_SECONDS,
    ) -> None:
        self._cache_dir = cache_dir
        self._log = log
        self._environ = os.environ if environ is None else environ
        self._clock = clock
        self._check_limit = check_limit_seconds
        self._automatic_check_wait = automatic_check_wait_seconds
        self._check_started = 0.0
        self._download_limit = download_limit_seconds
        self._retry_base = retry_base_seconds
        self._changed = threading.Condition()
        self._phase = _UNKNOWN
        self._failures = 0
        self._retry_at = 0.0
        self._reason = ""
        self._closed = False
        self._download_waiters = 0
        self._group: OwnedProcessGroup | None = None
        self._thread: threading.Thread | None = None

    @classmethod
    def for_home(cls, mobe_home: Path, *, log: DependencyLog) -> AgentSdkDependency:
        """The owner of the cache every Claude worker of this home reads."""

        return cls(mobe_home / "state" / "xdg" / "cache" / "uv", log=log)

    def prepare(self, wait_seconds: float) -> bool:
        """Return once the SDK is importable offline; tell whether that took a wait.

        A start somebody waits for passes ``wait_seconds``: it awaits the whole
        local check and then the download for at most that long.  An automatic
        start passes zero: it awaits the check only until a few seconds after
        the check began, however many starts share it.  Each waiting start holds
        a thread every other start needs, so only ``DOWNLOAD_WAITERS`` starts
        await a download together and a further one does not wait at all.
        :class:`AgentSdkDependencyPending` then says what the start is waiting
        for while the work continues.
        """

        if self._environ.get("MOBE_BUNDLED_SDK_BOOTSTRAP") is not None:
            return False
        started = self._clock()
        with self._changed:
            if self._phase == _READY:
                if self._cache_dir.is_dir():
                    return False
                self._phase = _UNKNOWN
            if not self._closed and (
                self._phase == _UNKNOWN
                or (self._phase == _FAILED and started >= self._retry_at)
            ):
                self._begin_attempt()
            while not self._closed and self._phase == _CHECKING:
                if wait_seconds > 0:
                    until = started + max(
                        wait_seconds, self._check_limit + CLOSE_LIMIT_SECONDS
                    )
                else:
                    until = self._check_started + self._automatic_check_wait
                remaining = until - self._clock()
                if remaining <= 0:
                    break
                self._changed.wait(remaining)
            if wait_seconds > 0 and self._download_waiters < DOWNLOAD_WAITERS:
                self._await_download(started + wait_seconds)
            if self._phase == _READY:
                return True
            raise self._pending()

    def _await_download(self, until: float) -> None:
        """Await the running download until ``until``; the caller holds the condition."""

        self._download_waiters += 1
        try:
            while not self._closed and self._phase == _DOWNLOADING:
                remaining = until - self._clock()
                if remaining <= 0:
                    return
                self._changed.wait(remaining)
        finally:
            self._download_waiters -= 1

    def close(self, timeout: float = CLOSE_LIMIT_SECONDS) -> bool:
        """Stop the running child and wake every waiting start; idempotent.

        Returns within ``timeout``, at most two seconds, and tells whether the
        preparation has ended.  The child is stopped on its own thread because
        ending a process group takes a time the caller may not have.
        """

        deadline = time.monotonic() + min(max(0.0, timeout), CLOSE_LIMIT_SECONDS)
        with self._changed:
            self._closed = True
            group, thread = self._group, self._thread
            self._changed.notify_all()
        if thread is None or not thread.is_alive():
            return True
        if group is not None:
            threading.Thread(
                target=group.force_close, name="mobe-agent-sdk-dependency-stop", daemon=True
            ).start()
        thread.join(max(0.0, deadline - time.monotonic()))
        return not thread.is_alive()

    def _pending(self) -> AgentSdkDependencyPending:
        name = f"claude-agent-sdk {agent_sdk.AGENT_SDK_VERSION}"
        if self._closed:
            return AgentSdkDependencyPending(f"daemon 正在停止，依赖 {name} 的准备已中断")
        if self._phase == _FAILED:
            pause = max(1, math.ceil(self._retry_at - self._clock()))
            failed = f"下载依赖 {name} 失败"
            return AgentSdkDependencyPending(
                f"{failed}，{pause} 秒后重试：{self._reason}",
                f"{failed}，请在 {pause} 秒后再次启动：{self._reason}",
            )
        step = "检查" if self._phase == _CHECKING else "下载"
        return AgentSdkDependencyPending(
            f"正在{step}依赖 {name}，完成后自动启动",
            f"正在{step}依赖 {name}，{step}在后台继续，完成后请再次启动",
        )

    def _command(self, *, offline: bool) -> tuple[str, ...]:
        return agent_sdk.sdk_worker_command(
            cache_dir=self._cache_dir, program=_IMPORT_PROGRAM, offline=offline
        )

    def _environments(self) -> tuple[dict[str, str], ...]:
        base = {
            name: self._environ[name]
            for name in _CHILD_ENVIRONMENT_NAMES
            if name in self._environ
        }
        base.update(derived_proxy_environment(self._environ))
        private = self._cache_dir.parent.parent / "config"
        configured = self._environ.get("XDG_CONFIG_HOME")
        home = self._environ.get("HOME")
        user = Path(configured) if configured else Path(home) / ".config" if home else None
        homes = (
            (private, user)
            if user is not None and (user / "uv" / "uv.toml").is_file()
            else (private,)
        )
        return tuple({**base, "XDG_CONFIG_HOME": str(config)} for config in homes)

    def _begin_attempt(self) -> None:
        """Start one attempt; the caller holds the condition.

        The commands are built here so that a missing uv stays an ordinary
        start failure of the caller.
        """

        check = self._command(offline=True) if self._phase == _UNKNOWN else None
        download = self._command(offline=False)
        thread = threading.Thread(
            target=self._attempt,
            args=(check, download, self._environments()),
            name="mobe-agent-sdk-dependency",
            daemon=True,
        )
        thread.start()
        self._phase = _DOWNLOADING if check is None else _CHECKING
        self._check_started = self._clock()
        self._thread = thread

    def _attempt(
        self,
        check: tuple[str, ...] | None,
        download: tuple[str, ...],
        environments: tuple[dict[str, str], ...],
    ) -> None:
        """Run one attempt; whatever ends it, the callers get an outcome."""

        try:
            self._run_attempt(check, download, environments)
        except BaseException as error:
            with self._changed:
                if self._phase not in (_CHECKING, _DOWNLOADING):
                    raise
                reason = _error_reason(error)
                pause = self._settle(reason)
            self._log("warn", "daemon", "daemon.agent_sdk.download_failed",
                      version=agent_sdk.AGENT_SDK_VERSION, reason=reason,
                      retryAfterSeconds=pause)

    def _run_attempt(
        self,
        check: tuple[str, ...] | None,
        download: tuple[str, ...],
        environments: tuple[dict[str, str], ...],
    ) -> None:
        if check is not None:
            if self._first_success(check, environments, self._check_limit) is None:
                self._settle(None)
                return
            with self._changed:
                self._phase = _DOWNLOADING
                self._changed.notify_all()
        if self._closed:
            return
        version = agent_sdk.AGENT_SDK_VERSION
        started = self._clock()
        self._log("info", "daemon", "daemon.agent_sdk.download_started", version=version)
        reason = self._first_success(download, environments, self._download_limit)
        elapsed_ms = int((self._clock() - started) * 1000)
        pause = self._settle(reason)
        if self._closed:
            self._log("info", "daemon", "daemon.agent_sdk.download_stopped",
                      version=version, elapsedMs=elapsed_ms)
        elif reason is None:
            self._log("info", "daemon", "daemon.agent_sdk.download_finished",
                      version=version, elapsedMs=elapsed_ms)
        else:
            self._log("warn", "daemon", "daemon.agent_sdk.download_failed",
                      version=version, elapsedMs=elapsed_ms, reason=reason,
                      retryAfterSeconds=pause)

    def _settle(self, reason: str | None) -> float:
        with self._changed:
            pause = 0.0
            if reason is None:
                self._phase = _READY
                self._failures = 0
            else:
                pause = capped_exponential(self._retry_base, RETRY_CAP_SECONDS, self._failures)
                self._failures += 1
                self._retry_at = self._clock() + pause
                self._reason = reason
                self._phase = _FAILED
            self._group = None
            self._changed.notify_all()
            return pause

    def _first_success(
        self,
        command: tuple[str, ...],
        environments: tuple[dict[str, str], ...],
        limit: float,
    ) -> str | None:
        """Run ``command`` per configuration until one succeeds; else say why not.

        ``limit`` bounds all configurations together: a later one gets only the
        time the earlier ones left.
        """

        reason: str | None = None
        deadline = time.monotonic() + limit
        for environment in environments:
            remaining = deadline - time.monotonic()
            if reason is not None and remaining <= 0:
                break
            with self._changed:
                if self._closed:
                    return "stopped"
                group = create_owned_process_group(label="Claude SDK dependency")
                self._group = group
            try:
                failure = asyncio.run(self._run_child(command, environment, group, remaining))
            except TimeoutError:
                failure = f"{limit:g} 秒内没有完成"
            except Exception as error:
                failure = _error_reason(error)
            if failure is None:
                return None
            reason = reason or failure
        return reason

    async def _run_child(
        self,
        command: tuple[str, ...],
        environment: dict[str, str],
        group: OwnedProcessGroup,
        limit: float,
    ) -> str | None:
        options = {
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.DEVNULL,
            "stderr": asyncio.subprocess.PIPE,
            "env": environment,
        }
        if is_windows_owned_process_group(group):
            process = await group.spawn(command, **options)
        else:
            process = await asyncio.create_subprocess_exec(
                *command, **spawn_kwargs(), **options
            )
        tail = bytearray()
        try:
            if process.returncode is None or is_windows_owned_process_group(group):
                group.register(process.pid)
            async with asyncio.timeout(limit):
                while chunk := await process.stderr.read(4096):
                    tail.extend(chunk)
                    del tail[:-_STDERR_TAIL_BYTES]
                status = await asyncio.wait_for(process.wait(), timeout=limit)
        finally:
            await asyncio.to_thread(group.force_close)
            await asyncio.wait_for(process.wait(), timeout=CLOSE_LIMIT_SECONDS)
            group.release_if_gone(process.pid)
        if status == 0:
            return None
        return _short_reason(bytes(tail)) or f"uv 退出码 {status}"


def _error_reason(error: BaseException) -> str:
    return _short_reason(f"{type(error).__name__}: {error}".encode())


def _short_reason(stderr: bytes) -> str:
    """One bounded line without credentials, taken from the end of ``stderr``."""

    text = _URL_USERINFO.sub("", stderr.decode("utf-8", errors="replace"))
    line = " ".join(summarize_stderr(text, max_lines=6, max_bytes=2048).split())
    return line if len(line) <= _REASON_CHARACTERS else f"…{line[-_REASON_CHARACTERS:]}"


__all__ = ["AgentSdkDependency", "AgentSdkDependencyPending"]
