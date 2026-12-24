# Decision record (#2464, 2026-12-25):
# - States come from the supervisor's event stream, so reading one asks hc nothing. "Not running" needs a stream that
#   works, or no hc at all; anything else is "cannot tell".
# - hc refuses text for some seconds after a start, with kind "unavailable" and "still starting" in its message, and has
#   typed nothing then (measured). The kind alone does not say so, because hc also uses it after typing.
# - No answer from hc counts as "not ready" too, though the line may have been typed: it carries no message text, so a
#   second one does no harm, and a missing one leaves a message unread.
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
            raise AgentTerminalError("hc did not answer")
        try:
            for row in rows:
                if row.evidence is TerminalEvidence.LIVE:
                    self._supervisor.stop_member_terminal(row)
        except _FAILURES as error:
            raise AgentTerminalError(str(error)) from error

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

    def notice(self, key, line):
        self._call(key, lambda client, address: client.terminal_send(address, line))

    def screen(self, key, *, lines=0):
        return str(self._call(key, lambda client, address: client.terminal_read(address, lines=lines)).get("text", ""))

    def _call(self, key, request):
        record = (self._supervisor.member_records() or {}).get(key)
        if record is None:
            raise AgentNotReady("the Agent has no terminal that hc knows")
        try:
            return request(self._supervisor.require_client(), record.address)
        except _FAILURES as error:
            refusal = error if isinstance(error, HcRpcError) else error.__cause__
            if not isinstance(refusal, HcRpcError):
                raise AgentNotReady(str(error)) from error
            starting = refusal.kind == "unavailable" and "still starting" in refusal.message
            kind = AgentBlocked if refusal.kind == "blocked" else AgentNotReady if starting else AgentTerminalError
            raise kind(refusal.message) from error


__all__ = ["HcAgentTerminals"]
