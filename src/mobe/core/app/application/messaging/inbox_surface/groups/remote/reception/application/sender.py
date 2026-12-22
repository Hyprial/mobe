"""Submit only after the authenticated device has stored the confirmation."""

import json
import sqlite3

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import is_group_id_segment

from ... import authority, seats
from ...channel import FAILURES
from .. import client, dialog, grammar, originals
from ..dialog import identifier, require


def _reserve(link, op, ref, fingerprint, profile, reply):
    with client.store(link.app) as db:
        existing = client._existing(db, op, fingerprint)
        if existing:
            return existing
        row, _ = client._pending(db, link.bound, "receipt", ref)
        require(row["phase"] == "offered" and row["reply"] == reply)
        db.execute("UPDATE reception_outgoing SET live=0,receipt=NULL WHERE op=?", (row["op"],))
        db.execute("""INSERT INTO reception_outgoing(op,slot,fingerprint,live,phase,profile,reply,expires)
                   VALUES (?,?,?,1,'submitting',?,?,?)""",
                   (op, link.slot, fingerprint, authority._plain(profile), reply, row["expires"]))


def _send(link, op, text, profile, expires):
    require(authority._now() < expires)
    packet = dict(id=op, text=text, at=authority._now(), client=profile["client"],
                  version=profile["version"], ref=profile["ref"], request=profile["request"])
    ack = link.channel.query_peer(link.route, link.agent, "confirm", packet)
    require(set(ack) == {"id", "at", "root", "ack", "request"} and ack["id"] == op
            and type(ack["at"]) is int and abs(authority._now() - ack["at"]) <= 30_000
            and ack["request"] == profile["request"] and identifier(ack["ack"])
            and isinstance(ack["root"], str) and is_group_id_segment(ack["root"])
            and profile["records"][1]["at"] < ack["at"] < expires)
    link.current()
    item = originals.record(link.app, link.user, link.agent, dict(id=op, text=text, at=ack["at"]))
    originals.verify(link.app, link.user, link.agent, [*profile["records"], item])
    require(authority._now() < expires)
    link.current()
    applied = link.app._direct_messages.groups.channel.send(link.route, ack["root"], "reception-apply", {
        "request": profile["request"], "ref": profile["ref"], "client": profile["client"],
        "agent": link.agent, "ack": ack["ack"], "confirmation": op,
    }, unknown_on_missing=True)
    return "pending" if applied else "unknown"


def confirm(link, text, op, ref):
    require(text in grammar.CONFIRM and identifier(op) and identifier(ref))
    fingerprint = seats._digest(["confirm", link.bound, text, ref])
    with client.store(link.app) as db:
        existing = client._existing(db, op, fingerprint)
        if existing:
            return existing
        row, profile = client._pending(db, link.bound, "receipt", ref)
        require(row["phase"] == "offered")
    require(link.probe(profile) == profile["version"])
    originals.verify(link.app, link.user, link.agent, profile["records"])
    profile["request"] = dialog.request_id(profile["ref"], profile["records"])
    replay = _reserve(link, op, ref, fingerprint, profile, row["reply"])
    if replay:
        return replay
    try:
        phase = _send(link, op, text, profile, row["expires"])
    except (*FAILURES, sqlite3.Error):
        phase = "unknown"
    value = dict(phase=phase, messageId=op, conversationId=link.bound["conversation"],
                 document=profile["records"][0]["cell"], replyId=row["reply"])
    with client.store(link.app) as db:
        db.execute("""UPDATE reception_outgoing SET live=0,
                      phase=CASE WHEN phase='submitting' THEN ? ELSE phase END, result=?
                      WHERE op=? AND result IS NULL""", (phase, authority._plain(value), op))
    return value


def result(link, reply):
    require(identifier(reply))
    with client.store(link.app) as db:
        row = db.execute("""SELECT op,profile,phase FROM reception_outgoing WHERE slot=? AND reply=?
                         AND phase IN ('submitting','unknown','pending','verified')""", (link.slot, reply)).fetchone()
    require(row)
    profile = json.loads(row["profile"])
    require(profile["binding"] == link.bound)
    try:
        result = link.channel.query_peer(link.route, link.agent, "result", dict(
            request=profile["request"], client=profile["client"], ref=profile["ref"], confirmation=row["op"],
        ))
        link.current()
        if result.get("phase") == "consumed":
            require(set(result) == {"phase", "groupId"} and isinstance(result["groupId"], str)
                    and is_group_id_segment(result["groupId"]))
        else:
            require(set(result) == {"phase"} and result["phase"] in (
                "unknown", "pending", "approved", "revoked", "expired",
            ))
        if result["phase"] != "unknown" and row["phase"] in ("submitting", "unknown"):
            with client.store(link.app) as db:
                db.execute("""UPDATE reception_outgoing SET phase='verified',live=0
                              WHERE op=? AND phase IN ('submitting','unknown')""", (row["op"],))
        return result
    except (RecordUnavailable, OSError):
        return {"phase": "unknown"}
