"""Serialize a single question and its bounded follow-up on the creator's device.

Reserve each turn before appending either original. No transport, group lookup
or record operation runs while a reservation transaction is open. Publication
and the live seat are checked again before disclosing an answer.
"""

from contextlib import contextmanager
from dataclasses import asdict
import json
import re
from uuid import uuid4

from mobe.kernel import canonical_user_uri

from .. import authority, seats
from . import grammar, originals, scope
from .wire import conversation

WINDOW = 300_000


def require(condition):
    if not condition:
        raise PermissionError


def identifier(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value) is not None


@contextmanager
def store(app):
    with authority._store(app) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reception_dialog (
            slot TEXT PRIMARY KEY, ref TEXT UNIQUE NOT NULL, phase TEXT NOT NULL,
            expires INTEGER NOT NULL, profile TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS reception_turn (
            original TEXT PRIMARY KEY, peer TEXT NOT NULL, kind TEXT NOT NULL, at INTEGER NOT NULL
        )""")
        yield db


def _admit(app, route, kind, mid, limit):
    if kind == "confirm":
        kind = "message"
    peer = seats._digest([route.peer["uid"], route.peer["deviceId"]])
    now = authority._now()
    with store(app) as db:
        db.execute("DELETE FROM reception_turn WHERE at < ?", (now - WINDOW,))
        db.execute("DELETE FROM reception_dialog WHERE expires <= ?", (now,))
        count, = db.execute("""SELECT count(*) FROM reception_turn
            WHERE peer=? AND kind=? AND at>?""", (peer, kind, now - 60_000)).fetchone()
        require(count < limit)
        db.execute("INSERT INTO reception_turn VALUES (?,?,?,?)", (mid, peer, kind, now))


def binding(route, agent, client, version):
    user = canonical_user_uri(route.peer["uid"])
    return dict(user=user, agent=agent, client=client, version=version, pin=route.pin,
                org=route.org, device=route.peer["deviceId"], owner=route.local["owner"],
                seat=seats.binding(route), conversation=conversation(user, agent))


def slot(bound):
    return seats._digest([bound["agent"], bound["user"], bound["conversation"]])


def request_id(ref, records):
    return seats._digest(["reception.v1", ref, records[0]["id"], records[1]["id"]])[:32]


def active(db, bound, ref, phases):
    row = db.execute("SELECT * FROM reception_dialog WHERE slot=?", (slot(bound),)).fetchone()
    require(row and row["ref"] == ref and row["phase"] in phases and row["expires"] > authority._now())
    profile = json.loads(row["profile"])
    require(profile["binding"] == bound)
    return row, profile


def _reserve(app, bound, data):
    previous = data["previous"]
    prior = None
    now = authority._now()
    with store(app) as db:
        last = db.execute("SELECT profile FROM reception_dialog WHERE slot=?", (slot(bound),)).fetchone()
        at = max(now, json.loads(last["profile"])["issued"] + 1 if last else 0)
        if previous:
            row, prior = active(db, bound, previous, ("prompt", "offered"))
        action, title = grammar.parse(data["text"], prompted=bool(prior and row["phase"] == "prompt"))
        require(action != "confirm" and (action != "cancel" or prior))
        ref = uuid4().hex
        db.execute("INSERT OR REPLACE INTO reception_dialog VALUES (?,?,?,?,?)",
                   (slot(bound), ref, "recording", now + WINDOW, authority._plain(dict(binding=bound, issued=at))))
    return ref, prior, action, title, at


def _answer(app, log, route, bound, action, title):
    if action == "prompt":
        return "prompt", grammar.PROMPT, None
    if action == "cancel":
        return "canceled", "已取消本次核对，没有提交申请。", None
    try:
        target = scope.resolve(app, log, route, bound["agent"], title)
        text = grammar.restatement(route.org, bound["agent"], title, target.root, bound["owner"], target.org_name)
    except PermissionError:
        return "unavailable", grammar.UNAVAILABLE, None
    return "offered", text, asdict(target)


def _message(app, log, route, agent, data):
    require(set(data) == {"id", "text", "at", "client", "version", "previous"}
            and identifier(data["id"]) and identifier(data["client"])
            and (data["previous"] is None or identifier(data["previous"]))
            and type(data["at"]) is int and abs(authority._now() - data["at"]) <= 30_000
            and isinstance(data["text"], str) and 0 < len(data["text"]) <= 220)
    _admit(app, route, "message", data["id"], 12)
    version = scope.publication(app, log, route, agent)
    require(data["version"] == version)
    bound = binding(route, agent, data["client"], version)
    ref, prior, action, title, at = _reserve(app, bound, data)
    user = bound["user"]
    if prior:
        originals.verify(app, user, agent, prior["records"])
    question = originals.record(app, user, agent, dict(id=data["id"], at=at, text=data["text"]))
    text, = originals.verify(app, user, agent, [question])
    require(text == data["text"])
    phase, answer, target = _answer(app, log, route, bound, action, title)
    require(scope.publication(app, log, route, agent) == version)
    issued = max(authority._now(), at + 1)
    reply = dict(text=answer, id=uuid4().hex, at=issued)
    response = originals.record(app, user, agent, reply, reply_to=data["id"])
    records = [question, response]
    originals.verify(app, user, agent, records)
    expires = issued + WINDOW
    profile = dict(binding=bound, issued=issued, records=records, target=target,
            request=request_id(ref, records) if target else None)
    with store(app) as db:
        active(db, bound, ref, ("recording",))
        db.execute("UPDATE reception_dialog SET phase=?, expires=?, profile=? WHERE ref=?",
                   (phase, expires, authority._plain(profile), ref))
    return dict(phase=phase, reply=reply, originalAt=at, expiresAt=expires,
                ref=ref if phase in ("prompt", "offered") else None)


def receive(app, log, route, agent, action, data):
    from .application import intake

    require(isinstance(data, dict))
    if action == "probe":
        _admit(app, route, "probe", uuid4().hex, 48)
        try:
            version = scope.publication(app, log, route, agent)
            if data:
                require(set(data) == {"client", "ref"} and all(map(identifier, data.values())))
                bound = binding(route, agent, data["client"], version)
                with store(app) as db:
                    _, profile = active(db, bound, data["ref"], ("prompt", "offered"))
                target = profile["target"]
                if target is not None:
                    current = scope.resolve(app, log, route, agent, target["title"])
                    require(asdict(current) == target)
            return {"version": version}
        except PermissionError:
            return {"version": None}
    if action == "confirm":
        return intake.confirm(app, log, route, agent, data)
    if action == "result":
        _admit(app, route, "probe", uuid4().hex, 48)
        return intake.result(app, log, route, agent, data)
    require(action == "message")
    return _message(app, log, route, agent, data)
