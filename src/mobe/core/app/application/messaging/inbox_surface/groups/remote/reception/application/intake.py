"""The authority records a confirmation, then accepts a distinct sealed request.

Only the applicant knows the receipt returned after the exact confirmation
was stored. Eligibility and evidence are checked outside SQLite. The final
transaction compares the reservation and the root again before inserting.
"""

from dataclasses import asdict
import hashlib
import json
from secrets import token_hex
import sqlite3

from ... import admission, authority, seats
from ...channel import FAILURES
from .. import dialog, grammar, originals, scope
from ..dialog import identifier, require


def _same_target(app, log, route, profile):
    bound = profile["binding"]
    target = profile["target"]
    require(dialog.binding(route, bound["agent"], bound["client"], bound["version"]) == bound)
    current = scope.resolve(app, log, route, bound["agent"], target["title"])
    require(target == asdict(current) and scope.publication(app, log, route, bound["agent"]) == bound["version"])


def _check_fields(data, fields):
    require(isinstance(data, dict) and set(data) == fields and all(
        identifier(data[key]) for key in fields & {"id", "ref", "request", "ack", "client", "confirmation"}
    ))


def confirm(app, log, route, agent, data):
    _check_fields(data, {"id", "text", "at", "client", "version", "ref", "request"})
    require(data["text"] in grammar.CONFIRM and type(data["at"]) is int
            and abs(authority._now() - data["at"]) <= 30_000)
    dialog._admit(app, route, "confirm", data["id"], 12)
    bound = dialog.binding(route, agent, data["client"], data["version"])
    ref = data["ref"]
    with dialog.store(app) as db:
        row, profile = dialog.active(db, bound, ref, ("offered",))
        require(profile["request"] == data["request"])
        db.execute("UPDATE reception_dialog SET phase='confirming' WHERE ref=?", (ref,))
    _same_target(app, log, route, profile)
    records = profile["records"]
    originals.verify(app, bound["user"], agent, records)
    at = max(profile["issued"] + 1, authority._now())
    require(at < row["expires"])
    item = originals.record(app, bound["user"], agent, dict(id=data["id"], text=data["text"], at=at))
    records.append(item)
    require(originals.verify(app, bound["user"], agent, records)[2] == data["text"])
    _same_target(app, log, route, profile)
    ack = token_hex(16)
    profile.update(confirmation=data["id"], ack=ack)
    with dialog.store(app) as db:
        dialog.active(db, bound, ref, ("confirming",))
        db.execute("UPDATE reception_dialog SET phase='confirmed',profile=? WHERE ref=?",
                   (authority._plain(profile), ref))
    return dict(id=data["id"], at=at, root=profile["target"]["root"], ack=ack, request=profile["request"])


def _identity(route, agent, data):
    return seats._digest([route.pin, seats.binding(route), route.peer["deviceId"], route.peer["uid"],
                          agent, data["request"], data["client"], data["ref"], data["confirmation"]])


def _accepted(db, request):
    row = db.execute("SELECT * FROM approvals WHERE request=?", (request,)).fetchone()
    return (row, json.loads(row["profile"]).get("reception")) if row else (None, None)


def _match(db, data, digest):
    row, proof = _accepted(db, data["request"])
    if not row:
        return False
    require(proof and proof["delivery"] == digest)
    return True


def _load(db, route, root, data):
    ref = data["ref"]
    row = db.execute("""SELECT * FROM reception_dialog
                     WHERE ref=? AND phase='confirmed' AND expires>?""", (ref, authority._now())).fetchone()
    require(row)
    profile = json.loads(row["profile"])
    bound = profile["binding"]
    require(profile["request"] == data["request"] and profile["confirmation"] == data["confirmation"]
            and profile["ack"] == data["ack"] and profile["target"]["root"] == root
            and dialog.binding(route, data["agent"], data["client"], bound["version"]) == bound)
    return profile


def _accept(app, log, route, root, data):
    _check_fields(data, {"agent", "request", "ref", "client", "ack", "confirmation"})
    agent = data["agent"]
    require(isinstance(agent, str))
    identity = _identity(route, agent, data)
    digest = seats._digest([identity, root, data["ack"]])
    with dialog.store(app) as db:
        if _match(db, data, digest):
            return True
        profile = _load(db, route, root, data)
    _same_target(app, log, route, profile)
    bound = profile["binding"]
    texts = originals.verify(app, bound["user"], agent, profile["records"])
    require(len(texts) == 3 and texts[2] in grammar.CONFIRM)
    issued = authority._now()
    title = profile["target"]["title"]
    msg = authority._message(root, title, data["request"], bound["user"], agent, bound["device"], issued)
    proof = admission.peer_receipt(route, root, dict(
        title=title, request=data["request"], recipient=agent, conversation=msg.conversation_id,
        digest=hashlib.sha256(msg.payload).hexdigest(),
    ))
    pending, _, read, _ = authority._inspect(app, log, proof, issued)
    dm = dict(identity=identity, delivery=digest, target=profile["target"], version=bound["version"])
    saved = authority._plain(dict(asdict(pending), reception=dm))
    with dialog.store(app) as db:
        if _match(db, data, digest):
            return True
        require(_load(db, route, root, data) == profile and log.read_status(root) == read)
        db.execute("INSERT INTO approvals VALUES (?,?,?,?,?,'pending',NULL)",
                   (proof.request, root, authority._plain(asdict(proof)), issued, saved))
        db.execute("UPDATE reception_dialog SET phase='submitted' WHERE ref=?", (data["ref"],))
    return True


def accept(exchange, route, root, data):
    try:
        return _accept(exchange.app, exchange.local(), route, root, data)
    except (*FAILURES, sqlite3.Error):
        return False


def recheck(app, log, proof, dm):
    """Resolve the same registered member and the same live entry at both review boundaries."""
    routes = [r for r in seats.routes_for(app) if r.pin == proof.pin and r.peer["deviceId"] == proof.device]
    require(len(routes) == 1)
    route, = routes
    target = scope.resolve(app, log, route, proof.recipient, proof.title)
    require(target.root == proof.root and asdict(target) == dm["target"]
            and scope.publication(app, log, route, proof.recipient) == dm["version"])
    live = scope.live_entry(app, proof.recipient)
    require(live and live[1] == target.session)
    return live[0]


def result(app, log, route, agent, data):
    _check_fields(data, {"request", "client", "ref", "confirmation"})
    identity = _identity(route, agent, data)
    with authority._store(app) as db:
        row, proof = _accepted(db, data["request"])
        if not row or not proof or proof["identity"] != identity:
            return {"phase": "unknown"}
        phase = row["phase"]
        if phase == "approved":
            read = log.read_status(row["root"])
            require(not read.pending and not read.group_id)
            phase = authority._witness(db, row, read)
    if phase == "approved" and authority._now() >= row["decision"] + 60_000:
        phase = "expired"
    if phase == "consumed":
        return {"phase": phase, "groupId": row["root"]}
    return {"phase": phase}
