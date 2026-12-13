"""Launch-bound producer for the member's private turn-report authority."""

from uuid import uuid4

from mobe import __version__
from mobe.kernel import CHANNEL_PROTOCOL_VERSION


class MemberTurnChannel:
    def __init__(self, binding, report_request, server):
        self.identity = {"actor": binding.actor, "member": binding.member,
                         "sessionRef": binding.session_ref, "producerEpoch": uuid4().hex}
        self.request = report_request
        self.server = server
        self.seq = 0
        self.epoch = None

    @staticmethod
    def capabilities(whole):
        return {"wholeSessionTurns": whole, "preparation": False,
                "permissionWait": False, "producerActivity": False}

    def hello(self, whole=False):
        reply = self.request("agent.member.carrier.hello", {
            **self.identity, "channelBuildVersion": __version__,
            "channelProtocolVersion": CHANNEL_PROTOCOL_VERSION,
            "capabilities": self.capabilities(whole),
        })
        if not reply.get("ready") or not reply.get("daemonEpoch"):
            raise ConnectionError("Member report handshake was not accepted")
        self.epoch = reply["daemonEpoch"]

    def verify_snapshot(self, thread):
        if not isinstance(thread, dict):
            raise ValueError("Missing native thread snapshot")
        if (thread.get("id") == self.identity["sessionRef"] and "turns" not in thread
                and thread.get("status") == {"type": "idle"}):
            return
        turns = thread.get("turns")
        if (thread.get("id") != self.identity["sessionRef"] or not isinstance(turns, list)
                or any(not isinstance(turn, dict) or not isinstance(turn.get("id"), str) or not 0 < len(turn["id"]) <= 128
                       or turn.get("status") not in ("inProgress", "completed", "failed", "interrupted")
                       for turn in turns)):
            raise ValueError("Unverified native thread snapshot")
        status = thread.get("status")
        if not isinstance(status, dict) or status.get("type") not in ("active", "idle"):
            raise ValueError("Missing native thread status")
        if status["type"] == "active" and not any(turn["status"] == "inProgress" for turn in turns):
            raise ValueError("Active native thread has no open turn identity")

    def refresh(self, whole, known):
        self.hello(whole)
        ids = known
        if whole:
            try:
                thread = self.server.read_thread_snapshot()
                self.verify_snapshot(thread)
                statuses = {turn["id"]: turn["status"] for turn in thread.get("turns", ())}
                ids = {turn for turn, status in statuses.items() if status == "inProgress"} | (known - statuses.keys())
                whole = known <= statuses.keys()
            except (ConnectionError, OSError, RuntimeError, ValueError):
                whole = False
        whole = whole and len(ids) <= 64
        turns = [{"reportId": report, "phase": "executing"} for report in sorted(ids)[:64]]
        self.seq += 1
        result = self._report("refresh", {"seq": self.seq, "schemaVersion": 1, "openRuns": turns,
                                          "capabilities": self.capabilities(whole)})
        if not result.get("applied"):
            raise ConnectionError("Member turn refresh was not applied")
        return {**result, "daemonEpoch": self.epoch}

    def _report(self, method, params):
        result = self.request(f"agent.member.turn.{method}", {
            **self.identity, "daemonEpoch": self.epoch, **params,
        })
        if result.get("ok") is not True:
            raise ConnectionError("Member turn report was not confirmed")
        return result

    def turn_started(self, report_id, *, delivery_id=""):
        self._report("started", {"reportId": report_id, **({"deliveryId": delivery_id} if delivery_id else {})})

    def turn_ended(self, report_id, *, status, delivery_id=""):
        self._report("ended", {"reportIds": [report_id], "status": status,
                               **({"deliveryId": delivery_id} if delivery_id else {})})
