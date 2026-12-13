"""Member-mode report doubles for Claude channel adapter tests.

Decisions (S9, docs/design/hc-terminal-backend-plan-2026-11-27.md):
- The channel speaks member mode only, so every adapter is built with a member
  report client; ``message.*`` still goes through the ordinary proxy.
- ``FakeMemberReports`` stands in where the relay's own semantics are not under
  test: it records each report and answers the handshake and turn reports from
  settable state or a script.
- ``MemberRelayRig`` serves the real ``MemberCarrierRelay`` over its private
  socket to a real ``MemberReportClient`` where they are (daemon epochs, the
  run ledger, completion receipts), mirroring
  ``tests/daemon/harnesses/interactive/member_channel/test_mcp_reports.py``.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from mobe.core.app.terminals.carrier import MemberCarrierBinding, MemberCarrierRelay
from mobe.core.edge.api.mcp.api import DaemonDisconnected
from mobe.core.edge.api.mcp.channel.member import MemberReportClient
from mobe.kernel import process_birth_identity

HELLO = "agent.member.carrier.hello"
TURN_STARTED = "agent.member.turn.started"
TURN_ENDED = "agent.member.turn.ended"
TURN_REFRESH = "agent.member.turn.refresh"


class FakeMemberReports:
    """Record member reports and answer them from state or a script.

    ``script[method]`` may be an exception to raise, a callable taking the
    params, or a dict answer; otherwise the handshake answers from
    ``daemon_epoch``/``ready``/``refresh_required`` and turn reports succeed.
    """

    def __init__(self, *, daemon_epoch: str = "epoch-1") -> None:
        self.daemon_epoch = daemon_epoch
        self.ready = True
        self.refresh_required = False
        self.script: dict[str, Any] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @property
    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]

    def of(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params in self.calls if name == method]

    async def report(
        self, adapter: Any, method: str, params: dict[str, Any], *, mutation: bool
    ) -> dict[str, Any]:
        self.calls.append((method, dict(params)))
        answer = self.script.get(method)
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return answer(params)
        if answer is not None:
            return dict(answer)
        if method == HELLO:
            return {
                "ok": True,
                "daemonEpoch": self.daemon_epoch,
                "ready": self.ready,
                "refreshRequired": self.refresh_required,
            }
        if method == TURN_REFRESH:
            return {"ok": True, "applied": True, "rejectionReason": None}
        if method == TURN_STARTED:
            return {"ok": True, "startedAtMs": 1}
        return {"ok": True}


class RecordingConnections:
    """Wrap a daemon connection factory: record each frame, lose scripted ones.

    ``fail[method] = n`` loses the next ``n`` attempts of ``method`` as a
    transport loss; the proxy's own reconnect retry counts as an attempt.
    """

    def __init__(self, inner: Any, frames: list[tuple[str, dict[str, Any]]], fail: dict[str, int]) -> None:
        self.inner = inner
        self.frames = frames
        self.fail = fail

    @asynccontextmanager
    async def connect(self):  # type: ignore[no-untyped-def]
        owner = self

        class Connection:
            async def request(
                self, method: str, params: dict[str, Any], *, request_id: str | None = None
            ) -> dict[str, Any]:
                owner.frames.append((method, dict(params)))
                if owner.fail.get(method, 0) > 0:
                    owner.fail[method] -= 1
                    raise DaemonDisconnected("scripted transport loss")
                async with owner.inner.connect() as connection:
                    return await connection.request(method, params, request_id=request_id)

        yield Connection()


class MemberRelayRig:
    """One member launch binding, its report client and its relay generations."""

    def __init__(
        self,
        directory: Path,
        *,
        actor: str,
        session_ref: str,
        member: str = "editor",
        launch_id: str = "launch-1",
    ) -> None:
        pid = os.getppid()
        identity = process_birth_identity(pid)
        assert identity is not None
        self.binding = MemberCarrierBinding(actor, member, launch_id, session_ref, pid, identity)
        self.current: MemberCarrierBinding | None = self.binding
        self.path = directory / "member.sock"
        token = secrets.token_hex(32)
        self._digest = hashlib.sha256(token.encode()).digest()
        self.client = MemberReportClient(member, self.path, token=token)

    def record(self, frames: list[tuple[str, dict[str, Any]]], fail: dict[str, int]) -> None:
        """Route the client's frames through a ``RecordingConnections``."""

        self.client._factory = RecordingConnections(self.client._factory, frames, fail)

    @contextmanager
    def serve(self, daemon_epoch: str, *, inbox: Any, drain_member_turns: Any = None):  # type: ignore[no-untyped-def]
        """Serve one relay generation; a new call is a daemon replacement."""

        with MemberCarrierRelay(
            self.path,
            self.binding,
            current=lambda: self.current,
            token_digest=self._digest,
            daemon_epoch=daemon_epoch,
            inbox=inbox,
            drain_member_turns=drain_member_turns or (lambda: None),
        ) as relay:
            yield relay
