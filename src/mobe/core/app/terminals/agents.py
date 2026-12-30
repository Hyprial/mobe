# Decision record (#2464, 2026-12-25; updated 2026-12-30 for A11-P):
# - States come from the supervisor's hc event stream, so reading one asks hc nothing and never reads or parses the
#   terminal screen. "Not running" needs a stream that works, or no hc at all; anything else is "cannot tell".
# - A notice uses only the supervisor's hc status and hc's own ``terminal.send`` (#2827). No state from hc or a non-idle
#   state raises ``AgentNotReady`` (``blocked`` raises ``AgentBlocked``), so nothing is typed before hc reports idle/done.
# - ``if: "idle"`` makes hc check "idle" atomically when it types; hc 0.1.22 does not accept "done" in ``if``, so for
#   "done" hc itself enforces ``blocked`` refusal and draft holding (60 s while a person types).
# - hc refuses text briefly after a start with kind "unavailable" and "still starting" in its message; no answer from hc
#   also maps to ``AgentNotReady``. Durable unread remains in the inbox regardless of whether a notice was typed.
"""The Agent terminal port over this home's private hc core."""

from mobe.core.runtime.ports import (
    AgentActivity, AgentBlocked, AgentNotReady, AgentTerminalError, AgentTerminalState, TerminalEvidence,
)

from .client import HcRpcError, HcTransportError

_ACTIVITY = {
    "working": AgentActivity.WORKING, "idle": AgentActivity.IDLE, "done": AgentActivity.IDLE,
    "blocked": AgentActivity.BLOCKED, "error": AgentActivity.ERROR,
}
_FAILURES = (HcTransportError, RuntimeError, OSError)
_SEND_SECONDS = 15.0


def _send_notice(client, record, line):
    state = record.status.state if record.status is not None else None
    if state == "blocked":
        raise AgentBlocked("the program waits for a person")
    if _ACTIVITY.get(state) is not AgentActivity.IDLE:
        raise AgentNotReady("the program is not idle")
    client.terminal_send(record.address, line, only_if="idle" if state == "idle" else None, timeout=_SEND_SECONDS)


class HcAgentTerminals:
    def __init__(self, supervisor):
        self._supervisor = supervisor

    def start(self, key, command):
        try:
            self._supervisor.ensure_running_and_run_terminal(
                command.argv, agent_id=key.agent_id, member=key.member, role=key.role, spec_digest="",
                cwd=command.cwd, env=command.env)
        except _FAILURES as error:
            raise AgentTerminalError(str(error)) from error

    def stop(self, key):
        rows = self._supervisor.member_snapshot(key)
        if rows is None:
            raise AgentTerminalError("Cannot confirm member terminal state: hc did not answer")
        if any(row.evidence is TerminalEvidence.UNKNOWN for row in rows):
            raise AgentTerminalError("Cannot confirm member terminal state before stop")
        try:
            for row in rows:
                if row.evidence is TerminalEvidence.LIVE:
                    self._supervisor.stop_member_terminal(row)
        except HcRpcError as error:
            raise AgentTerminalError(f"hc refused member terminal stop ({error.kind}): {error}") from error
        except _FAILURES as error:
            raise AgentTerminalError(f"Cannot confirm member terminal stop: {error}") from error

    def state(self, key):
        records = self._supervisor.member_records()
        if records is None:
            absent = self._supervisor.core_absent()
            return AgentTerminalState(AgentActivity.STOPPED if absent else AgentActivity.UNKNOWN)
        record = records.get(key)
        if record is None or record.state in ("finished", "lost"):
            return AgentTerminalState(AgentActivity.STOPPED)
        if record.state != "live":
            return AgentTerminalState(AgentActivity.UNKNOWN)
        status = record.status
        if status is None:
            return AgentTerminalState(AgentActivity.STARTING)
        return AgentTerminalState(_ACTIVITY.get(status.state, AgentActivity.UNKNOWN), record.status_ms,
                                  status.msg or status.kind)

    def subscribe(self, changed):
        def tell(address):
            for key, record in (self._supervisor.member_records() or {}).items():
                if address in (None, record.address):
                    changed(key, self.state(key))

        return self._supervisor.watch(tell)

    def notice(self, key, line, *, ref=None):
        self._call(key, lambda client, record: _send_notice(client, record, line), ref)

    def screen(self, key, *, lines=0):
        return str(self._call(key, lambda client, record: client.terminal_read(record.address, lines=lines)).get("text", ""))

    def _call(self, key, request, ref=None):
        record = (self._supervisor.member_records() or {}).get(key)
        if record is None or ref not in (None, record.address):
            raise AgentNotReady("the Agent has no terminal that hc knows")
        try:
            return request(self._supervisor.require_client(), record)
        except _FAILURES as error:
            refusal = error if isinstance(error, HcRpcError) else error.__cause__
            if not isinstance(refusal, HcRpcError):
                raise AgentNotReady(str(error)) from error
            later = refusal.kind == "status_mismatch" or (
                refusal.kind == "unavailable" and "still starting" in refusal.message)
            kind = AgentBlocked if refusal.kind == "blocked" else AgentNotReady if later else AgentTerminalError
            raise kind(refusal.message) from error


__all__ = ["HcAgentTerminals"]
