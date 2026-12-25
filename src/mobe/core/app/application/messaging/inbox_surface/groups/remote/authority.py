"""Admission authority for sealed, explicitly confirmed applications.

Only GroupChannel can supply an authenticated request. The canonical private
message is released to its named receptionist after review. The group log is
the commit witness: an interrupted transaction reconciles its deterministic
entry before considering another execution. Never infer a route from an old DM.
Execution requires the fetched and pending original delivery in the local inbox.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import re
import sqlite3
import time

from mobe.core.domain.messaging.interface import DeliveryLifecycle, InboxMessage
from mobe.kernel import (
    canonical_user_uri, ipc_errors, is_group_id_segment, message_limits, parse_agent_uri,
)

from .. import requests
from ..delivery import _log
from ..members import member_id_of, owner_member_id
from . import admission, seats


def _now():
    return time.time_ns() // 1_000_000


@contextmanager
def _store(app):
    db = sqlite3.connect(app.state_dir / "group-admission.sqlite3", timeout=2, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS approvals (
            request TEXT PRIMARY KEY, root TEXT NOT NULL, proof TEXT NOT NULL,
            issued INTEGER NOT NULL, profile TEXT NOT NULL, phase TEXT NOT NULL, decision INTEGER
        )""")
        db.row_factory = sqlite3.Row
        yield db
        db.commit()
    finally:
        db.close()


def _plain(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _message(root, title, request, applicant, recipient, device, issued):
    if (not is_group_id_segment(root) or not re.fullmatch("[a-f0-9]{32}", request)
            or not isinstance(title, str) or not title.isprintable() or not 0 < len(title.strip()) <= 200
            or title.strip() != title or type(issued) is not int):
        raise ValueError("invalid group request")
    summary = "群聊入群申请已预批。请先读取正文，再用 harness_admit_member 执行一次。"
    text = (f"{summary}\nmessageId={request}\nconversationId={root}\n"
            "只使用本次收件的这两个参数。不要使用命令行或提权。执行后再回复结果。")
    return InboxMessage(
        message_id=request, conversation_id="admission-" + request, sender=applicant, recipient=recipient,
        payload=_plain({"message": text}).encode(), intent="request", origin_node=device, summary=summary,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=issued, idempotency_key="application:" + request,
    )


def _original(proof, issued):
    return _message(proof.root, proof.title, proof.request, proof.applicant, proof.recipient, proof.device, issued)


def _inspect(app, log, proof, issued):
    read = log.read_status(proof.root)
    matches = tuple(cid for cid in log.groups() if log.read_status(cid).state.title == proof.title)
    original = _original(proof, issued)
    current = admission.inspect_request(app, proof, original, read, matches=matches)
    return current, original, read, matches


def _witness(db, row, read):
    entry = requests._entry_id("group-admission", row["root"], row["request"])
    if any(e.entry_id == entry for e in read.entries):
        db.execute("UPDATE approvals SET phase='consumed' WHERE request=?", (row["request"],))
        return "consumed"
    return row["phase"]


def receive(exchange, route, root, data):
    if not isinstance(data, dict) or set(data) != {"title", "request", "recipient", "issued"}:
        return False
    issued = data["issued"]
    if type(issued) is not int or abs(_now() - issued) > 30_000:
        return False
    found = message_limits.overlong_field(
        message_ids={"request": data["request"]}, ids={"recipient": data["recipient"]}, names={"title": data["title"]},
    )
    if found is not None:
        _log(exchange.app, "warn", "group.application.refused",
             field=found.field, size=found.size, limit=found.limit)
        return False
    original = _message(root, data["title"], data["request"], canonical_user_uri(route.peer["uid"]),
                        data["recipient"], route.peer["deviceId"], issued)
    proof = admission.peer_receipt(route, root, {
        "title": data["title"], "request": data["request"], "recipient": data["recipient"],
        "conversation": original.conversation_id, "digest": hashlib.sha256(original.payload).hexdigest(),
    })
    with _store(exchange.app) as db:
        pending, _, _, _ = _inspect(exchange.app, exchange.local(), proof, issued)
        profile = _plain(asdict(pending))
        prior = db.execute("SELECT * FROM approvals WHERE request=?", (proof.request,)).fetchone()
        if prior:
            return prior["profile"] == profile and prior["issued"] == issued and prior["phase"] == "pending"
        db.execute("INSERT INTO approvals VALUES (?,?,?,?,?,'pending',NULL)",
                   (proof.request, root, _plain(asdict(proof)), issued, profile))
    return True


def _apply(app, exchange, params):
    root, title, recipient = (params[k] for k in ("conversationId", "title", "recipient"))
    message_limits.check_lengths(ids={"recipient": recipient}, names={"title": title})
    target = parse_agent_uri(recipient)
    if not target or params.get("confirm") is not True:
        _log(app, "warn", "group.application.dispatch", stage="confirmation_rejected")
        raise PermissionError
    routes = [r for r in seats.routes_for(app, required_org=params["org"]) if r.org == params["org"]
              and r.local["owner"] == app.owner and r.local["deviceId"] == app.node_id
              and r.peer["deviceId"] == r.view["authorityDeviceId"]
              and target[:2] == (r.peer["owner"], r.peer["deviceId"])]
    if len(routes) != 1:
        _log(app, "warn", "group.application.dispatch", stage="no_unique_route")
        raise PermissionError
    route, = routes
    issued = _now()
    msg = _message(root, title, params["request"], canonical_user_uri(route.local["uid"]),
                   recipient, app.node_id, issued)
    _log(app, "info", "group.application.dispatch", stage="send_attempt")
    if not exchange.channel.send(route, root, "application", {
        "title": title, "recipient": recipient, "issued": issued, "request": msg.message_id,
    }):
        _log(app, "warn", "group.application.dispatch", stage="unconfirmed")
        raise ipc_errors.DaemonUnavailableError("group application unconfirmed")
    _log(app, "info", "group.application.dispatch", stage="confirmed")
    return {"ok": True, "items": []}

def _review(app, exchange, params, manager):
    root, action = params["conversationId"], params["action"]
    log = exchange.local()
    items = []
    release = None
    with _store(app) as db:
        read = log.read_status(root)
        if read.pending or read.group_id or read.state.created_by != manager:
            raise PermissionError
        rows = db.execute("SELECT * FROM approvals WHERE root=? ORDER BY issued DESC", (root,)).fetchall()
        if action != "list":
            rows = [row for row in rows if row["request"] == params["request"]]
            if len(rows) != 1:
                raise PermissionError
        for row in rows:
            proof = admission.Receipt(**json.loads(row["proof"]))
            phase = _witness(db, row, read)
            reviewed = row["decision"]
            if phase == "approved" and _now() >= reviewed + 60_000:
                phase = "expired"
            profile = json.loads(row["profile"])
            if action == "approve":
                current, original, _, _ = _inspect(app, log, proof, row["issued"])
                if phase != "pending" or row["profile"] != _plain(asdict(current)):
                    raise PermissionError
                reviewed = _now()
                current.review(manager, revoke=False, at=reviewed)
                phase, release = "approved", original
            elif action == "revoke":
                if phase not in ("pending", "approved"):
                    raise PermissionError
                phase = "revoked"
            if phase != row["phase"]:
                db.execute("UPDATE approvals SET phase=?, decision=? WHERE request=?",
                           (phase, reviewed, proof.request))
            items.append({"request": proof.request, "applicant": profile["target"],
                          "recipient": proof.recipient, "title": proof.title, "state": phase,
                          "expiresAt": reviewed + 60_000 if reviewed else 0})
    if release is not None:
        result = app._local_delivery.deliver(release)
        if not result:
            raise ipc_errors.DaemonUnavailableError("receptionist delivery unconfirmed")
    return {"ok": True, "items": items}


def handle(app, params, trusted_origin):
    caller = app._history_caller("conversations.admission", params, trusted_origin)
    exchange = getattr(getattr(app, "_direct_messages", None), "groups", None)
    if not exchange:
        raise ipc_errors.DaemonUnavailableError("group channel unavailable")
    try:
        if (caller.via != "operator" or caller.on_behalf_of is not None
                or member_id_of(app, caller.subject) != owner_member_id(app)):
            if params.get("action") == "apply":
                _log(app, "warn", "group.application.dispatch", stage="caller_rejected")
            raise PermissionError
        if params["action"] == "apply":
            return _apply(app, exchange, params)
        if params["action"] not in {"approve", "list", "revoke"}:
            raise PermissionError
        return _review(app, exchange, params, owner_member_id(app))
    except (PermissionError, ValueError, KeyError, TypeError):
        raise requests._not_authorized() from None
    except sqlite3.Error:
        raise requests._unavailable() from None


def execute(app, params, trusted_origin):
    caller = app._history_caller("conversations.members.add", params, trusted_origin)
    actor = member_id_of(app, caller.subject)
    exchange = getattr(getattr(app, "_direct_messages", None), "groups", None)
    if caller.via != "session" or caller.on_behalf_of is not None or not actor or not exchange:
        raise requests._not_authorized()
    root = params["conversationId"]
    key = params["member"].removeprefix("application:")
    log = exchange.local()
    try:
        with _store(app) as db:
            row = db.execute("SELECT * FROM approvals WHERE request=? AND root=?", (key, root)).fetchone()
            if not row or row["phase"] != "approved" or _witness(db, row, log.read_status(root)) != "approved":
                raise PermissionError
            proof = admission.Receipt(**json.loads(row["proof"]))
            pending, original, read, matches = _inspect(app, log, proof, row["issued"])
            if _plain(asdict(pending)) != row["profile"]:
                raise PermissionError
            inbox = app._inbox
            current = next((msg for msg in inbox.pending_messages(proof.recipient)
                            if msg.message_id == key), None)
            if (current is None or not inbox.has_fetched(key)
                    or current.idempotency_key != original.idempotency_key
                    or current.created_at_ms != row["issued"]):
                raise PermissionError
            grant = pending.review(pending.manager, revoke=False, at=row["decision"])
            _, entry = admission.execute(app, {key: grant}, actor, proof, current, read, matches=matches, now=_now())
            after = requests._write_read(log, root, [entry], complete=True)
            if dict(after.state.join_ids).get(grant.target) != entry.entry_id:
                raise requests._unavailable()
            db.execute("UPDATE approvals SET phase='consumed' WHERE request=?", (key,))
        exchange.changed.set()
        return requests._members_json(root, after.state, entry.entry_id, after.overlays)
    except (PermissionError, ValueError, KeyError, TypeError):
        raise requests._not_authorized() from None
    except sqlite3.Error:
        raise requests._unavailable() from None
