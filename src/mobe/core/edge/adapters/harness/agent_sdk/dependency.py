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

Attempts belong to a round: at most three, with a pause before the second and
the third, and all of it within two hours.  A failure that is certainly not the
network's ends the round at once.  After the end nothing uses the network until
a start by the user renews the round.  A round begins with its first download;
the check of the cache before it uses no network.  A caller may have to record
something before a download runs for it: it passes ``before_download``.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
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
    create_owned_process_group,
    is_windows_owned_process_group,
    spawn_kwargs,
)

CHECK_LIMIT_SECONDS = 15.0
AUTOMATIC_CHECK_WAIT_SECONDS = 5.0
DOWNLOAD_LIMIT_SECONDS = 30 * 60.0
RETRY_PAUSES_SECONDS = (30.0, 120.0)
ROUND_LIMIT_SECONDS = 2 * 60 * 60.0
DOWNLOAD_WAITERS = 2
CLOSE_LIMIT_SECONDS = 2.0

_IMPORT_PROGRAM = ("-c", "import claude_agent_sdk")
_STDERR_TAIL_BYTES = 16 * 1024
_REASON_CHARACTERS = 300
_URL_USERINFO = re.compile(r"(?<=://)[^/\s@]+@")
_URL = re.compile(
    r"\b([A-Za-z][A-Za-z0-9+.-]*://)(\[[0-9A-Fa-f:.]+\]|[^\s/:?#`'\"<>)]+)"
    r"(?:[^\s`'\"<>]*[^\s`'\"<>)\],;.])?"
)
_HOME = re.compile(
    r"(?<![\w.-])(?:/home/[^/\s:`'\"]+|/Users/[^/\s:`'\"]+|/root(?![\w.-])"
    r"|[A-Za-z]:[\\/]+Users[\\/]+(?:[^\\/:*?\"<>|\r\n]+(?=[\\/])|[^\\/\s:`'\"]+))"
)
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

_LAST_ERROR = re.compile(r"(?:\A|\n)error: (?!.*\nerror: )", re.DOTALL)
_CAUSE = r"\n\s*(?:cause|Caused by): "
_UNKNOWN_REASON = "未知原因"
_TIME_LIMIT_REASON = "下载超时"
_KNOWN_ERRORS = (
    (
        "磁盘空间不足",
        True,
        re.compile(
            r"No space left on device \(os error 28\)"
            r"|Disk quota exceeded \(os error 122\)"
            r"|There is not enough space on the disk\. \(os error 112\)"
        ),
    ),
    (
        "没有权限",
        True,
        re.compile(
            r"(?<!tcp connect error\n  cause: )Permission denied \(os error 13\)"
            r"|Read-only file system \(os error 30\)"
            r"|Access is denied\. \(os error 5\)"
        ),
    ),
    ("证书校验失败", True, re.compile(_CAUSE + r"invalid peer certificate: ")),
    (
        "代理拒绝访问",
        True,
        re.compile(
            _CAUSE + r"(?:tunnel error: proxy authorization required"
            r"|HTTP status client error \(407 Proxy Authentication Required\))"
        ),
    ),
    (
        "网络错误",
        False,
        re.compile(
            r"(?:error|cause|Caused by): (?:Failed to fetch: "
            r"|error sending request|client error \(Connect\)|tcp connect error|dns error"
            r"|tunnel error: |HTTP status server error|request or response body error"
            r"|operation timed out|Failed to download distribution due to network timeout)"
        ),
    ),
)

_INTERRUPTED = "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动"

_UNKNOWN = "unknown"
_CHECKING = "checking"
_MISSING = "missing"
_DOWNLOADING = "downloading"
_FAILED = "failed"
_ENDED = "ended"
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

    def __init__(
        self,
        message: str,
        first_start_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.first_start_message = first_start_message or message


class AgentSdkDependencyFailed(RuntimeError):
    """The dependency is not coming: only a start by the user tries again.

    ``stored_reason`` is what a later daemon still shows for this failure;
    ``short_reason`` is only the fixed name of the cause.
    """

    start_precondition_failure = True
    permanent_start_failure = True

    def __init__(self, message: str, short_reason: str = _UNKNOWN_REASON) -> None:
        super().__init__(message)
        self.stored_reason = message
        self.short_reason = short_reason


@dataclass(frozen=True, slots=True)
class _Failure:
    """Why an attempt failed, and whether another one could end differently.

    ``reason`` is one of a few fixed texts: users see it and it may be stored,
    so nothing uv printed is part of it.  The log keeps ``detail``.
    """

    reason: str
    permanent: bool = False
    detail: str = ""


class AgentSdkDependency:
    """Single owner of the SDK download for one uv cache directory.

    Work happens on one background thread per attempt.  An attempt starts only
    when a caller asks for the dependency, so a daemon without a Claude Agent
    never downloads anything.  Every caller shares the running round with its
    remaining attempts and time.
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
        round_limit_seconds: float = ROUND_LIMIT_SECONDS,
    ) -> None:
        self._cache_dir = cache_dir
        self._log = log
        self._environ = os.environ if environ is None else environ
        self._homes = tuple(
            self._environ[name] for name in ("HOME", "USERPROFILE") if self._environ.get(name)
        )
        self._clock = clock
        self._check_limit = check_limit_seconds
        self._automatic_check_wait = automatic_check_wait_seconds
        self._check_started = 0.0
        self._download_limit = download_limit_seconds
        self._round_limit = round_limit_seconds
        self._changed = threading.Condition()
        self._phase = _UNKNOWN
        self._attempts = 0
        self._round_ends = 0.0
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

    def prepare(
        self,
        wait_seconds: float,
        before_download: Callable[[str], bool] | None = None,
    ) -> bool:
        """Return once the SDK is importable offline; tell whether that took a wait.

        A start somebody waits for passes ``wait_seconds``: it awaits the whole
        local check and then the download for at most that long.  An automatic
        start passes zero: it awaits the check only until a few seconds after
        the check began, however many starts share it.  Each waiting start holds
        a thread every other start needs, so only ``DOWNLOAD_WAITERS`` starts
        await a download together and a further one does not wait at all.
        :class:`AgentSdkDependencyPending` then says what the start is waiting
        for while the work continues, and :class:`AgentSdkDependencyFailed`
        that nothing continues.

        ``before_download`` is asked once when this caller depends on a
        download, whoever began it.  It gets the text for a user whose daemon
        ended before the start did.  While it answers ``False`` this caller
        begins no download.
        """

        if self._environ.get("MOBE_BUNDLED_SDK_BOOTSTRAP") is not None:
            return False
        started = self._clock()
        with self._changed:
            if self._phase == _READY:
                if self._cache_dir.is_dir():
                    return False
                self._phase = _UNKNOWN
            if not self._closed and self._phase == _UNKNOWN:
                self._begin_check()
            self._await_check(started, wait_seconds)
            self._end_expired_round()
            if self._phase == _READY:
                return True
            if self._closed or self._phase in (_CHECKING, _ENDED):
                raise self._not_ready()
        allowed = before_download is None or before_download(_INTERRUPTED)
        with self._changed:
            if allowed and not self._closed:
                self._end_expired_round()
                if self._phase == _MISSING or (
                    self._phase == _FAILED and started >= self._retry_at
                ):
                    self._begin_download()
                if wait_seconds > 0 and self._download_waiters < DOWNLOAD_WAITERS:
                    self._await_download(started + wait_seconds)
            if self._phase == _READY:
                return True
            raise self._not_ready()

    def _await_check(self, started: float, wait_seconds: float) -> None:
        """Await the running check; the caller holds the condition."""

        while not self._closed and self._phase == _CHECKING:
            if wait_seconds > 0:
                until = started + max(wait_seconds, self._check_limit + CLOSE_LIMIT_SECONDS)
            else:
                until = self._check_started + self._automatic_check_wait
            remaining = until - self._clock()
            if remaining <= 0:
                return
            self._changed.wait(remaining)

    def renew(self) -> None:
        """Let the next start begin a new round when the last one is over.

        Only a start by the user asks for this.  A running round is left alone:
        that start joins it.
        """

        with self._changed:
            self._end_expired_round()
            if self._phase == _ENDED:
                self._phase = _UNKNOWN

    def _end_expired_round(self) -> None:
        """End a round whose time ran out in a pause; the caller holds the condition."""

        if self._phase == _FAILED and self._clock() >= self._round_ends:
            self._phase = _ENDED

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

    def _not_ready(self) -> AgentSdkDependencyPending | AgentSdkDependencyFailed:
        name = f"claude-agent-sdk {agent_sdk.AGENT_SDK_VERSION}"
        if self._closed:
            return AgentSdkDependencyPending(f"daemon 正在停止，依赖 {name} 的准备已中断")
        if self._phase == _ENDED:
            return AgentSdkDependencyFailed(
                f"下载依赖 {name} 失败，请手动启动：{self._reason}", self._reason
            )
        if self._phase == _FAILED:
            pause = max(1, math.ceil(self._retry_at - self._clock()))
            tried = f"正在下载依赖 {name}，第 {self._attempts} 次未成功"
            return AgentSdkDependencyPending(
                f"{tried}，{pause} 秒后重试：{self._reason}",
                f"{tried}，请在 {pause} 秒后再次启动：{self._reason}",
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

    def _begin_check(self) -> None:
        """Look into the cache; the caller holds the condition.

        The command is built here so that a missing uv stays an ordinary start
        failure of the caller.
        """

        self._run(self._check, self._command(offline=True))
        self._phase = _CHECKING
        self._check_started = self._clock()

    def _begin_download(self) -> None:
        """Start one attempt, the first one with a new round; the caller holds the condition."""

        command = self._command(offline=False)
        if self._phase == _MISSING:
            self._attempts = 0
            self._round_ends = self._clock() + self._round_limit
        self._run(self._download, command)
        self._phase = _DOWNLOADING

    def _run(self, work: Callable[..., None], command: tuple[str, ...]) -> None:
        self._thread = threading.Thread(
            target=work,
            args=(command, self._environments()),
            name="mobe-agent-sdk-dependency",
            daemon=True,
        )
        self._thread.start()

    def _check(
        self, command: tuple[str, ...], environments: tuple[dict[str, str], ...]
    ) -> None:
        """Whatever ends the check, the callers get an outcome."""

        try:
            failure = self._first_success(command, environments, self._check_limit)
        except BaseException as error:
            failure = _error_failure(error, self._homes)
        with self._changed:
            self._phase = _READY if failure is None else _MISSING
            self._group = None
            self._changed.notify_all()

    def _download(
        self, command: tuple[str, ...], environments: tuple[dict[str, str], ...]
    ) -> None:
        """Run one attempt; whatever ends it, the callers get an outcome."""

        version = agent_sdk.AGENT_SDK_VERSION
        started = self._clock()
        failure: _Failure | None = None
        try:
            self._log("info", "daemon", "daemon.agent_sdk.download_started", version=version)
            limit = min(self._download_limit, max(0.0, self._round_ends - started))
            failure = self._first_success(command, environments, limit)
        except BaseException as error:
            failure = _error_failure(error, self._homes)
        pause = self._settle(failure)
        elapsed_ms = int((self._clock() - started) * 1000)
        if self._closed:
            self._log("info", "daemon", "daemon.agent_sdk.download_stopped",
                      version=version, elapsedMs=elapsed_ms)
        elif failure is None:
            self._log("info", "daemon", "daemon.agent_sdk.download_finished",
                      version=version, elapsedMs=elapsed_ms)
        else:
            self._log("warn", "daemon", "daemon.agent_sdk.download_failed",
                      version=version, elapsedMs=elapsed_ms,
                      reason=f"{failure.reason}：{failure.detail}", retryAfterSeconds=pause)

    def _settle(self, failure: _Failure | None) -> float | None:
        """Record the outcome of an attempt; the pause before the next one, if any."""

        with self._changed:
            pause = None
            if failure is None:
                self._phase = _READY
            else:
                now = self._clock()
                if not failure.permanent and self._attempts < len(RETRY_PAUSES_SECONDS):
                    pause = RETRY_PAUSES_SECONDS[self._attempts]
                    if now + pause >= self._round_ends:
                        pause = None
                self._attempts += 1
                self._retry_at = now + (pause or 0.0)
                self._reason = failure.reason
                self._phase = _ENDED if pause is None else _FAILED
            self._group = None
            self._changed.notify_all()
            return pause

    def _first_success(
        self,
        command: tuple[str, ...],
        environments: tuple[dict[str, str], ...],
        limit: float,
    ) -> _Failure | None:
        """Run ``command`` per configuration until one succeeds; else say why not.

        ``limit`` bounds all configurations together: a later one gets only the
        time the earlier ones left.  The failure is the first configuration's,
        and permanent only when every configuration failed permanently.
        """

        failures: list[_Failure] = []
        deadline = time.monotonic() + limit
        for environment in environments:
            remaining = deadline - time.monotonic()
            if failures and remaining <= 0:
                failures.append(_Failure(_TIME_LIMIT_REASON, detail=f"no end within {limit:g} s"))
                break
            with self._changed:
                if self._closed:
                    return _Failure(_UNKNOWN_REASON, detail="stopped")
                group = create_owned_process_group(label="Claude SDK dependency")
                self._group = group
            try:
                text = asyncio.run(self._run_child(command, environment, group, remaining))
                failure = None if text is None else _failure(text, self._homes)
            except TimeoutError:
                failure = _Failure(_TIME_LIMIT_REASON, detail=f"no end within {limit:g} s")
            except Exception as error:
                failure = _error_failure(error, self._homes)
            if failure is None:
                return None
            failures.append(failure)
        return replace(failures[0], permanent=all(item.permanent for item in failures))

    async def _run_child(
        self,
        command: tuple[str, ...],
        environment: dict[str, str],
        group: OwnedProcessGroup,
        limit: float,
    ) -> str | None:
        """Run one child; the end of its error output unless it succeeded."""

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
                await process.communicate()
                status = process.returncode
        finally:
            await asyncio.to_thread(group.force_close)
            await asyncio.wait_for(process.communicate(), timeout=CLOSE_LIMIT_SECONDS)
            group.release_if_gone(process.pid)
        if status == 0:
            return None
        return tail.decode("utf-8", errors="replace").strip() or f"uv 退出码 {status}"


def _failure(text: str, homes: tuple[str, ...] = ()) -> _Failure:
    """The failure uv described in ``text``, named only when it is certain.

    uv ends with ``error:`` and its causes, so a warning printed before that
    never decides.  Connecting can be denied as well, by a firewall that may
    change, which is not the denied access to a file meant here.
    """

    detail = _short_reason(text, homes)
    begin = _LAST_ERROR.search(text)
    if begin is not None:
        for reason, permanent, pattern in _KNOWN_ERRORS:
            if pattern.search(text, begin.start()):
                return _Failure(reason, permanent, detail)
    return _Failure(_UNKNOWN_REASON, detail=detail)


def _error_failure(error: BaseException, homes: tuple[str, ...] = ()) -> _Failure:
    return _Failure(
        _UNKNOWN_REASON, detail=_short_reason(f"{type(error).__name__}: {error}", homes)
    )


def _short_reason(text: str, homes: tuple[str, ...] = ()) -> str:
    """One bounded line for the log, taken from the end of ``text``.

    It has no credentials, of a URL only the host, and ``~`` for a home
    directory.  All that is done before the line is cut, so that no part of
    them is left at the cut.
    """

    text = _URL.sub(r"\1\2", _URL_USERINFO.sub("", text))
    for home in homes:
        if len(Path(home).parts) > 1:
            text = re.sub(re.escape(home.rstrip("\\/")) + r"(?![\w.-])", "~", text)
    text = _HOME.sub("~", text)
    line = " ".join(summarize_stderr(text, max_lines=6, max_bytes=2048).split())
    return line if len(line) <= _REASON_CHARACTERS else f"…{line[-_REASON_CHARACTERS:]}"


__all__ = ["AgentSdkDependency", "AgentSdkDependencyFailed", "AgentSdkDependencyPending"]
