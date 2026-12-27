# Decision record (#2464, 2026-12-25):
# - States come from the supervisor's event stream, so reading one asks hc nothing. "Not running" needs a stream that
#   works, or no hc at all; anything else is "cannot tell".
# - hc refuses text for some seconds after a start, with kind "unavailable" and "still starting" in its message, and has
#   typed nothing then (measured). The kind alone does not say so, because hc also uses it after typing.
# - No answer from hc counts as "not ready" too, though the line may have been typed: it carries no message text, so a
#   second one does no harm, and a missing one leaves a message unread.
# - A notice is one look and then hc's own ``terminal.send`` (#2827). The look says: hc has a state and it is idle or
#   done, the input box is empty, the cursor is in it. If anything else or nothing is known, nothing is typed. Older
#   Codex and Pi show a question while hc has no state, and a typed line was a yes (measured).
# - ``if`` makes hc check "idle" again when it types. It cannot say "done"; then hc itself refuses only "blocked".
#   Limit: a program that was "done" and starts to work after the look still gets the line and Enter, during its turn.
# - hc waits while a person types: until the draft is sent or cleared, or 60 s after the last key (input.rs 82-89, 329-
#   371). _SEND_SECONDS is shorter, so a draft that was begun after the look makes hc give up and is not sent.
# - Limit: hc pastes, waits 200 ms and presses Enter (input.rs 464-467, 376-396). It checks nothing in between; keys of a
#   person are held back until Enter is out. A question that opens within these 200 ms gets the Enter.
"""The Agent terminal port over this home's private hc core."""

from mobe.core.runtime.ports import (
    AgentActivity, AgentBlocked, AgentNotReady, AgentTerminalError, AgentTerminalState, TerminalEvidence,
)

from .client import HcRpcError, HcTransportError
from .input_box import input_box_is_empty

_ACTIVITY = {
    "working": AgentActivity.WORKING, "idle": AgentActivity.IDLE, "done": AgentActivity.IDLE,
    "blocked": AgentActivity.BLOCKED, "error": AgentActivity.ERROR,
}
_FAILURES = (HcTransportError, RuntimeError, OSError)
_SEND_SECONDS = 15.0


def _send_into_an_empty_box(client, address, line):
    record, paint = client.terminal_screen(address)
    state = record.status.state if record.status is not None else None
    if state == "blocked":
        raise AgentBlocked("the program waits for a person")
    if _ACTIVITY.get(state) is not AgentActivity.IDLE or not input_box_is_empty(paint):
        raise AgentNotReady("the program is not idle with an empty input box")
    client.terminal_send(address, line, only_if="idle" if state == "idle" else None, timeout=_SEND_SECONDS)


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
        self._call(key, lambda client, address: _send_into_an_empty_box(client, address, line), ref)

    def screen(self, key, *, lines=0):
        return str(self._call(key, lambda client, address: client.terminal_read(address, lines=lines)).get("text", ""))

    def _call(self, key, request, ref=None):
        record = (self._supervisor.member_records() or {}).get(key)
        if record is None or ref not in (None, record.address):
            raise AgentNotReady("the Agent has no terminal that hc knows")
        try:
            return request(self._supervisor.require_client(), record.address)
        except _FAILURES as error:
            refusal = error if isinstance(error, HcRpcError) else error.__cause__
            if not isinstance(refusal, HcRpcError):
                raise AgentNotReady(str(error)) from error
            later = refusal.kind == "status_mismatch" or (
                refusal.kind == "unavailable" and "still starting" in refusal.message)
            kind = AgentBlocked if refusal.kind == "blocked" else AgentNotReady if later else AgentTerminalError
            raise kind(refusal.message) from error


__all__ = ["HcAgentTerminals"]
