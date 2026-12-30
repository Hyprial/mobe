"""Member-mode report doubles for Claude channel adapter tests.

The channel speaks member mode only, so every adapter is built with a member
report client; ``message.*`` still goes through the ordinary proxy.
``FakeMemberReports`` records each report and answers the handshake and turn
reports from settable state or a script.
"""

from __future__ import annotations

from typing import Any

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
