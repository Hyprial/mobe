"""Codex managed process-group authority and launch constants.

Decision record (2026-11-19, PTY connector removal): the interactive
connector class was deleted with the PTY launch path; managed codex workers start
through the app-server process in ``client.py`` and interactive codex
sessions are started by the CLI.

Decision record (W2B-3 manysys sweep, 2026-11-21):
- Eliminated business-layer os.name / sys.platform branches, raw signal.SIGKILL
  references, and the explicit Windows launch refusal in _spawn_managed_codex.
- Process-group construction, child spawning, and
  escalation signals now delegate to mobe.kernel / manysys capabilities.
"""
from __future__ import annotations


import asyncio
import json
import os as os
import signal
import sys as sys
from collections.abc import Mapping
from dataclasses import dataclass

from mobe.core.runtime.ports.interface import (
    PROCESS_FORCE_JOIN_SECONDS as PROCESS_FORCE_JOIN_SECONDS,
    ProgressObservation,
    SteerRejected,
    SteerUnknown,
    summarize_stderr,
)
from mobe.kernel import (
    PROCESS_FORCE_KILL_SECONDS,
    OwnedProcessGroup,
    create_owned_process_group,
    darwin_group_has_live_members,
    is_windows_owned_process_group,
    linux_group_has_live_members,
    parse_linux_process_stat,
    process_birth_identity,
    spawn_kwargs,
)

STREAM_LIMIT_BYTES = 8 * 1024 * 1024

STDERR_TAIL_BYTES = 16 * 1024

MAX_PENDING_REQUESTS = 1024

PROCESS_EXIT_GRACE_SECONDS = 0.5

PROCESS_GROUP_TERM_SECONDS = 0.5

PROCESS_GROUP_KILL_SECONDS = 0.5

PROCESS_IO_DRAIN_SECONDS = 0.25

PROCESS_STOP_TIMEOUT_SECONDS = 3.0


class CodexAppServerRpcError(RuntimeError):
    """An error response returned by Codex app-server."""

    def __init__(
        self, message: str, *, code: int | None = None, data: object = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data

@dataclass(slots=True)
class _CodexSession:
    thread_id: str | None = None
    server_request_methods: list[str] | None = None

@dataclass(frozen=True, slots=True)
class _CodexTurnOutcome:
    result: str
    is_error: bool = False

def _bounded(text: object, *, fallback: str) -> str:
    value = str(text).strip() if text is not None else ""
    if not value:
        value = fallback
    return value if len(value) <= 200 else f"{value[:197]}..."

def _notification_turn_id(params: dict[str, object]) -> str | None:
    value = params.get("turnId")
    if isinstance(value, str):
        return value
    turn = params.get("turn")
    if isinstance(turn, dict) and isinstance(turn.get("id"), str):
        return turn["id"]
    return None

def _codex_item_summary(item: dict[str, object], *, started: bool) -> tuple[str, str | None, dict[str, object]]:
    item_type = _bounded(item.get("type"), fallback="item")
    tool_name: str | None = None
    if item_type == "mcpToolCall":
        server = item.get("server")
        tool = item.get("tool")
        tool_name = ".".join(
            part
            for part in (
                server if isinstance(server, str) else "",
                tool if isinstance(tool, str) else "",
            )
            if part
        ) or item_type
    elif item_type in {"dynamicToolCall", "collabAgentToolCall"}:
        tool = item.get("tool")
        tool_name = tool if isinstance(tool, str) and tool else item_type
    elif item_type in {"commandExecution", "webSearch"}:
        tool_name = item_type

    if started:
        if tool_name is not None:
            summary = f"calling {tool_name}"
        elif item_type == "reasoning":
            summary = "reasoning started"
        elif item_type == "contextCompaction":
            summary = "context compaction started"
        else:
            summary = f"{item_type} started"
    else:
        status = item.get("status")
        suffix = f" ({status})" if isinstance(status, str) and status else ""
        if tool_name is not None:
            summary = f"{tool_name} finished{suffix}"
        elif item_type == "reasoning":
            summary = "reasoning finished"
        elif item_type == "contextCompaction":
            summary = "context compaction finished"
        else:
            summary = f"{item_type} finished{suffix}"

    detail: dict[str, object] = {"itemType": item_type}
    for key in ("status", "durationMs", "exitCode"):
        value = item.get(key)
        if isinstance(value, str | int):
            detail[key] = value
    return _bounded(summary, fallback=item_type), tool_name, detail

def _codex_progress_observation(
    message: dict[str, object], *, thread_id: str, turn_id: str
) -> ProgressObservation | None:
    """Map Codex lifecycle notifications; every delta stream is out of scope."""

    method = message.get("method")
    params = message.get("params")
    if not isinstance(method, str) or not isinstance(params, dict):
        return None
    if params.get("threadId") != thread_id:
        return None
    if _notification_turn_id(params) != turn_id:
        return None

    if method == "turn/started":
        return ProgressObservation(
            phase="turn-start", summary="Codex turn started"
        )
    if method == "turn/completed":
        turn = params.get("turn")
        status = turn.get("status") if isinstance(turn, dict) else None
        return ProgressObservation(
            phase="turn-end",
            summary=(
                "Codex turn completed"
                if status == "completed"
                else f"Codex turn ended ({_bounded(status, fallback='unknown')})"
            ),
            terminal=True,
        )
    if method == "turn/plan/updated":
        plan = params.get("plan")
        steps = [item for item in plan if isinstance(item, dict)] if isinstance(plan, list) else []
        completed = sum(1 for item in steps if item.get("status") == "completed")
        current = next(
            (
                item.get("step")
                for item in steps
                if item.get("status") == "inProgress"
                and isinstance(item.get("step"), str)
            ),
            None,
        )
        return ProgressObservation(
            phase="message-segment",
            summary=(
                f"plan updated ({completed}/{len(steps)} complete)"
                + (f": {current}" if isinstance(current, str) else "")
            ),
            detail={
                "totalSteps": len(steps),
                "completedSteps": completed,
                **({"currentStep": current} if isinstance(current, str) else {}),
            },
        )
    if method in {"item/started", "item/completed"}:
        item = params.get("item")
        if not isinstance(item, dict):
            return None
        started = method == "item/started"
        summary, tool_name, detail = _codex_item_summary(item, started=started)
        item_type = item.get("type")
        if tool_name is not None:
            phase = "tool-call" if started else "tool-result"
        elif item_type == "reasoning":
            phase = "thinking"
        elif item_type == "contextCompaction":
            phase = "compaction"
        else:
            phase = "message-segment"
        return ProgressObservation(
            phase=phase,
            summary=summary,
            tool_call_id=(
                item.get("id") if isinstance(item.get("id"), str) else None
            ),
            tool_name=tool_name,
            detail=detail,
        )
    # Explicit route-B exclusions include item/agentMessage/delta,
    # item/reasoning/*Delta, item/plan/delta, and command/file output deltas.
    return None

_parse_linux_process_stat = parse_linux_process_stat

_process_birth_identity = process_birth_identity

_linux_group_has_live_members = linux_group_has_live_members

_darwin_group_has_live_members = darwin_group_has_live_members

class _OwnedProcessGroup(OwnedProcessGroup):
    """Compatibility surface for existing Codex callers and test seams."""

    def __init__(self) -> None:
        super().__init__(label="Codex app-server")

    @staticmethod
    def _process_birth_identity(pid: int) -> str | None:
        return _process_birth_identity(pid)

    @staticmethod
    def _linux_group_has_live_members(process_group_id: int) -> bool | None:
        return _linux_group_has_live_members(process_group_id)

    @staticmethod
    def _darwin_group_has_live_members(process_group_id: int) -> bool | None:
        return _darwin_group_has_live_members(process_group_id)

def _managed_process_group() -> OwnedProcessGroup:
    group = create_owned_process_group(label="Codex app-server")
    if type(group).__name__ == "OwnedProcessGroup":
        return _OwnedProcessGroup()
    return group

async def _spawn_managed_codex(command, process_group, **options):
    if is_windows_owned_process_group(process_group):
        return await process_group.spawn(command, **options)
    return await asyncio.create_subprocess_exec(
        *command, **spawn_kwargs(), **options
    )

#: The ordinary per-request deadline for a managed app-server RPC (initialize,
#: notifications, turn control).  Promoted to a named constant because the
#: startup budget below composes from it.
REQUEST_TIMEOUT_SECONDS_DEFAULT = 15.0

def _thread_id(result: object) -> str:
    thread = result.get("thread") if isinstance(result, dict) else None
    thread_id = thread.get("id") if isinstance(thread, dict) else None
    if not isinstance(thread_id, str) or not thread_id:
        raise ConnectionError("Codex app-server did not return a thread ID")
    return thread_id

"""CodexAppServerClient shutdown and force-close behaviors follow: the
client-side process-lifecycle tail, kept beside the process constants it uses.
"""

class _ClientCloseMixin:
        async def _drain_stderr(self) -> None:
            assert self._process is not None and self._process.stderr is not None
            while chunk := await self._process.stderr.read(4096):
                self._stderr_tail.extend(chunk)
                if len(self._stderr_tail) > STDERR_TAIL_BYTES:
                    del self._stderr_tail[: len(self._stderr_tail) - STDERR_TAIL_BYTES]

        async def _watch_process_exit(self) -> None:
            process = self._process
            if process is None:
                return
            returncode = await process.wait()
            if self._stderr_task is not None:
                await self._stderr_task
            if self._logger is not None:
                self._write_exit_log(process, returncode)

        def _write_exit_log(
            self, process: asyncio.subprocess.Process, returncode: int | None
        ) -> None:
            if self._logger is None or self._exit_logged or returncode is None:
                return
            self._exit_logged = True
            event = "worker.stopped" if self._expected_stop else "worker.exited"
            self._logger.log(
                "info" if self._expected_stop else "error",
                event,
                pid=process.pid,
                returnCode=returncode,
                stderrTail=summarize_stderr(bytes(self._stderr_tail)),
            )

        async def _close_process(self) -> None:
            await self._close_host_process()

        async def _close_host_process(self) -> None:
            process = self._process
            if process is None:
                return
            process_group_id = self._process_group_id
            if process.stdin is not None:
                process.stdin.close()
            if process.returncode is None:
                try:
                    await asyncio.wait_for(
                        process.wait(), timeout=PROCESS_EXIT_GRACE_SECONDS
                    )
                except TimeoutError:
                    pass
    
            kill_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
            if process_group_id is not None and self._process_group.exists(process_group_id):
                self._process_group.signal(process_group_id, signal.SIGTERM)
                exited = await self._wait_for_process_group_exit(
                    process_group_id, timeout=PROCESS_GROUP_TERM_SECONDS
                )
                if not exited:
                    self._process_group.signal(process_group_id, kill_signal)
                    await self._wait_for_process_group_exit(
                        process_group_id, timeout=PROCESS_GROUP_KILL_SECONDS
                    )
    
            if process.returncode is None:
                if process_group_id is not None:
                    self._process_group.signal(process_group_id, kill_signal)
                try:
                    await asyncio.wait_for(
                        process.wait(), timeout=PROCESS_GROUP_KILL_SECONDS
                    )
                except TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(
                            process.wait(), timeout=PROCESS_GROUP_KILL_SECONDS
                        )
                    except TimeoutError:
                        pass
    
            io_tasks = [
                task
                for task in (self._reader_task, self._stderr_task, self._exit_task)
                if task is not None
            ]
            if io_tasks:
                _done, pending = await asyncio.wait(
                    io_tasks, timeout=PROCESS_IO_DRAIN_SECONDS
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*io_tasks, return_exceptions=True)
            self._write_exit_log(process, process.returncode)
            self._process = None
            if process_group_id is not None:
                self._process_group.release_if_gone(process_group_id)
            self._process_group_id = None
            self._reader_task = None
            self._stderr_task = None
            self._exit_task = None

        async def _finish_rejected_process(
            self, process: asyncio.subprocess.Process
        ) -> None:
            try:
                await asyncio.wait_for(
                    process.wait(), timeout=PROCESS_FORCE_KILL_SECONDS
                )
            except TimeoutError:
                # Retry the entire PGID, never a leader-only kill.  If signalling
                # remains unavailable, retain the unresolved ownership marker so
                # forced-stop completion fails safe instead of claiming success.
                self._process_group._close_unregistered_group(process.pid)
                try:
                    await asyncio.wait_for(
                        process.wait(), timeout=PROCESS_FORCE_KILL_SECONDS
                    )
                except TimeoutError:
                    pass
            self._process_group.release_if_gone(process.pid)

        async def _finish_rejected_stderr(
            self, process: asyncio.subprocess.Process
        ) -> None:
            if process.stderr is None:
                return
            try:
                chunk = await asyncio.wait_for(
                    process.stderr.read(), timeout=PROCESS_IO_DRAIN_SECONDS
                )
            except TimeoutError:
                return
            self._stderr_tail.extend(chunk)
            if len(self._stderr_tail) > STDERR_TAIL_BYTES:
                del self._stderr_tail[: len(self._stderr_tail) - STDERR_TAIL_BYTES]

        async def _wait_for_process_group_exit(
            self, process_group_id: int, *, timeout: float
        ) -> bool:
            deadline = asyncio.get_running_loop().time() + timeout
            while self._process_group.exists(process_group_id):
                if asyncio.get_running_loop().time() >= deadline:
                    return False
                await asyncio.sleep(0.01)
            self._process_group.release_if_gone(process_group_id)
            return True


def encode_app_server_message(message: Mapping[str, object]) -> bytes:
    """One app-server message as UTF-8 JSON."""

    text = json.dumps(message, separators=(",", ":"), ensure_ascii=False)
    units = text.encode("utf-16-le", "surrogatepass")
    return units.decode("utf-16-le", "replace").encode("utf-8")


_CODEX_STEER_REJECT_MARKERS = (
    "no active turn",
    "not active",
    "no in-progress turn",
    "mismatch",
    "stale",
    "expectedturnid",
)


async def steer_codex_turn(
    client: object,
    prompt: str,
    *,
    thread_id: str,
    turn_id: str,
    timeout: float | None = None,
) -> str:
    """One codex ``turn/steer`` with the live-turn precondition."""

    try:
        result = await client.request(  # type: ignore[attr-defined]
            "turn/steer",
            {
                "threadId": thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": prompt}],
            },
            timeout=timeout,
        )
    except CodexAppServerRpcError as error:
        message = str(error).lower()
        if any(marker in message for marker in _CODEX_STEER_REJECT_MARKERS):
            raise SteerRejected(str(error)) from error
        raise SteerUnknown(
            f"codex turn/steer refusal not classifiable: {error}"
        ) from error
    except (ConnectionError, TimeoutError, OSError) as error:
        raise SteerUnknown(
            f"codex turn/steer outcome unprovable after transport failure: {error}"
        ) from error
    steered = result.get("turnId") if isinstance(result, dict) else None
    if not isinstance(steered, str) or not steered:
        raise SteerUnknown("codex turn/steer returned no turn id")
    if steered != turn_id:
        raise SteerUnknown(
            "codex turn/steer returned a different turn id; acceptance cannot"
            " be correlated with the expected turn"
        )
    return "steered"
