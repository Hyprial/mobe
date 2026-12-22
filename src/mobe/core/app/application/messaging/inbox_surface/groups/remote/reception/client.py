"""Applicant side of the restricted DM. Only the GUI host holds a display reference."""

from contextlib import contextmanager
import json
import re
from secrets import token_hex

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown
from mobe.kernel import canonical_user_uri, parse_agent_uri

from ....history.receipts import operator_binding
from .. import authority, seats
from . import dialog, grammar, originals
from .dialog import require
from .wire import conversation


@contextmanager
def store(app):
    with authority._store(app) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reception_outgoing (
            op TEXT PRIMARY KEY, slot TEXT NOT NULL, fingerprint TEXT NOT NULL,
            live INTEGER NOT NULL, phase TEXT NOT NULL, profile TEXT NOT NULL,
            receipt TEXT UNIQUE, reply TEXT, expires INTEGER, result TEXT
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS current_reception ON reception_outgoing(slot,live)")
        yield db


def _existing(db, op, fingerprint):
    row = db.execute("SELECT * FROM reception_outgoing WHERE op=?", (op,)).fetchone()
    if row:
        require(row["fingerprint"] == fingerprint)
        if not row["result"]:
            raise RecordOutcomeUnknown("unknown")
        return json.loads(row["result"])
    return None


def _require_resolved(db, binding):
    rows = db.execute("""SELECT profile FROM reception_outgoing WHERE slot=?
                      AND phase IN ('submitting','unknown')""", (dialog.slot(binding),))
    for row in rows:
        bound = json.loads(row["profile"])["binding"]
        if all(bound[key] == binding[key] for key in ("org", "device", "generation")):
            raise RecordOutcomeUnknown("unknown")


def _pending(db, binding, field, identifier):
    require(field in ("reply", "receipt") and dialog.identifier(identifier))
    row = db.execute(f"""SELECT * FROM reception_outgoing WHERE slot=? AND live=1 AND {field}=?
                      AND expires>?""", (dialog.slot(binding), identifier, authority._now())).fetchone()
    require(row and row["phase"] in ("prompt", "offered"))
    profile = json.loads(row["profile"])
    require(profile["binding"] == binding)
    return row, profile


def _validate_turn(result, op, now):
    require(set(result) == {"phase", "originalAt", "reply", "expiresAt", "ref"}
            and result["phase"] in ("prompt", "offered", "canceled", "unavailable"))
    pending = result["phase"] in ("prompt", "offered")
    require(dialog.identifier(result["ref"]) if pending else result["ref"] is None)
    reply = result["reply"]
    require(isinstance(reply, dict) and set(reply) == {"text", "id", "at"} and dialog.identifier(reply["id"])
            and reply["id"] != op and isinstance(reply["text"], str) and 0 < len(reply["text"]) <= 2048
            and type(reply["at"]) is int and type(result["originalAt"]) is int
            and abs(now - result["originalAt"]) <= 30_000 and result["originalAt"] < reply["at"] <= now + 30_000
            and type(result["expiresAt"]) is int and result["expiresAt"] == reply["at"] + dialog.WINDOW
            and result["expiresAt"] > now)
    return reply


class Connection:
    def __init__(self, app, caller, org, agent):
        self.app, self.caller, self.org, self.agent = app, caller, org, agent
        groups = getattr(getattr(app, "_direct_messages", None), "groups", None)
        self.channel = getattr(groups, "reception", None)
        require(self.channel)
        self.route, self.bound = self._resolve()
        self.user = self.bound["user"]
        self.slot = dialog.slot(self.bound)

    def _resolve(self):
        app, agent = self.app, self.agent
        identity = operator_binding(app, self.caller)
        target = parse_agent_uri(agent)
        require(identity and self.org and target and target[0] != app.owner and target[1] != app.node_id)
        user, generation = identity
        matches = [r for r in seats.routes_for(app, required_org=self.org)
                   if r.org == self.org and r.local["owner"] == app.owner and r.local["deviceId"] == app.node_id
                   and user == canonical_user_uri(r.local["uid"]) and r.local["uid"] != r.peer["uid"]
                   and r.peer["deviceId"] == r.view["authorityDeviceId"]
                   and target[:2] == (r.peer["owner"], r.peer["deviceId"])]
        require(len(matches) == 1)
        route, = matches
        directory = app._published_chat_directory()
        require(directory["orgDirectoryStatus"].get(route.org) == "ok" and seats.owns(app, route, target[0])
                and peer._published(app, route, agent, incoming=True, targets=directory["targets"]))
        return route, dict(user=user, agent=agent, generation=generation, org=self.org, device=app.node_id,
                           pin=route.pin, seat=seats.binding(route), conversation=conversation(user, agent))

    def current(self):
        _, fresh = self._resolve()
        require(fresh == self.bound)

    def probe(self, profile=None):
        check = dict(client=profile["client"], ref=profile["ref"]) if profile else {}
        result = self.channel.ask(self.route, self.agent, "probe", check)
        require(set(result) == {"version"})
        version = result["version"]
        require(version is None or (isinstance(version, str) and re.fullmatch("[a-f0-9]{64}", version)))
        self.current()
        return version

    def displayed(self, document, reply):
        with store(self.app) as db:
            row, profile = _pending(db, self.bound, "reply", reply)
            require(row["receipt"] is None and profile["records"][-1]["cell"] == document)
        require(self.probe(profile) == profile["version"])
        originals.verify(self.app, self.user, self.agent, profile["records"])
        with store(self.app) as db:
            row, _ = _pending(db, self.bound, "reply", reply)
            require(row["receipt"] is None)
            token = token_hex(16)
            db.execute("UPDATE reception_outgoing SET receipt=? WHERE op=?", (token, row["op"]))
        return token

    def forget(self, reply, document=None):
        with store(self.app) as db:
            if document is not None:
                _, profile = _pending(db, self.bound, "reply", reply)
                require(profile["records"][-1]["cell"] == document)
            db.execute("""UPDATE reception_outgoing SET live=0, receipt=NULL
                       WHERE slot=? AND reply=? AND phase IN ('prompt','offered')""", (self.slot, reply))

    def confirm(self, text, op, ref):
        from .application import sender

        return sender.confirm(self, text, op, ref)

    def result(self, reply):
        from .application import sender

        return sender.result(self, reply)

    def talk(self, text, op, ref):
        require(dialog.identifier(op) and isinstance(text, str) and 0 < len(text) <= 220)
        fingerprint = seats._digest([self.bound, text, ref])
        with store(self.app) as db:
            existing = _existing(db, op, fingerprint)
            if existing:
                return existing
            _require_resolved(db, self.bound)
            prior = None
            if ref is not None:
                row, prior = _pending(db, self.bound, "receipt", ref)
            action, _ = grammar.parse(text, prompted=bool(prior and row["phase"] == "prompt"))
            require(action != "confirm" and (action != "cancel" or prior))
        if prior:
            originals.verify(self.app, self.user, self.agent, prior["records"])
        try:
            version = self.probe(prior)
        except RecordOutcomeUnknown:
            if prior:
                raise
            self.current()
            return {"phase": "ordinary"}
        if prior:
            require(version == prior["version"])
        if version is None:
            return {"phase": "ordinary"}
        client = prior["client"] if prior else token_hex(16)
        profile = dict(binding=self.bound, version=version, client=client)
        with store(self.app) as db:
            existing = _existing(db, op, fingerprint)
            if existing:
                return existing
            _require_resolved(db, self.bound)
            if prior:
                _pending(db, self.bound, "receipt", ref)
            db.execute("UPDATE reception_outgoing SET live=0, receipt=NULL WHERE slot=?", (self.slot,))
            db.execute("""INSERT INTO reception_outgoing(op,slot,fingerprint,live,phase,profile)
                       VALUES (?,?,?,1,'sending',?)""", (op, self.slot, fingerprint, authority._plain(profile)))
        packet = dict(id=op, text=text, at=authority._now(), version=version, client=client,
                      previous=prior["ref"] if prior else None)
        result = self.channel.ask(self.route, self.agent, "message", packet)
        self.current()
        reply = _validate_turn(result, op, authority._now())
        question = originals.record(self.app, self.user, self.agent, dict(text=text, id=op, at=result["originalAt"]))
        answer = originals.record(self.app, self.user, self.agent, reply, reply_to=op)
        profile.update(records=[question, answer], ref=result["ref"])
        originals.verify(self.app, self.user, self.agent, profile["records"])
        value = dict(phase=result["phase"], messageId=op, replyId=reply["id"], document=answer["cell"],
                     conversationId=self.bound["conversation"], expiresAt=result["expiresAt"])
        with store(self.app) as db:
            updated = db.execute("""UPDATE reception_outgoing SET phase=?, profile=?, reply=?, expires=?, result=?
                    WHERE op=? AND live=1 AND phase='sending'""",
                                 (value["phase"], authority._plain(profile), reply["id"], value["expiresAt"],
                                  authority._plain(value), op))
            require(updated.rowcount == 1)
        return value
