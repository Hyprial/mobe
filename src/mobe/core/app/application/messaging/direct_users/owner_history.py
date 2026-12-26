"""Repair only the approved owner's recorded conversation on the peer device.

Network waits are outside the login lock. Each body requires a fresh device
signature on both the offer and the grant, then a single-use commit.
"""

from __future__ import annotations

import base64
import json
import secrets

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import canonical_user_uri, message_limits

from .owner_channel import canonical, digest, require
from .peer import _published

OFFER = "mobe-owner-history-offer/v1"
_GRANT = "mobe-owner-history-grant/v1"
_COMMIT = "mobe-owner-history-commit/v1"


def _hash(value):
    return digest(canonical(value))


def _generation(value):
    return type(value) is int and value > 0


def _hex(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _recorder(app):
    recorder = getattr(app, "_conversation_recorder", None)
    require(recorder is not None and not getattr(app, "_conversation_recorder_closed", False))
    return recorder


def _user(link):
    return canonical_user_uri(link.route.local["uid"])


def _agents(app, link, incoming):
    targets = app._published_chat_directory()["targets"]
    return sorted({
        row["targetUri"] for row in targets if link.route.org in row["orgs"]
        and _published(app, link.route, row["targetUri"], incoming=incoming, targets=targets)
    })


def _commit(offer, grant):
    return {"purpose": _COMMIT, "offer": _hash(offer), "grant": _hash(grant)}


def _validate_grant(offer, grant):
    require(isinstance(grant, dict) and set(grant) == {"purpose", "offer", "generation", "token"})
    require(grant["purpose"] == _GRANT and grant["offer"] == _hash(offer))
    require(_generation(grant["generation"]) and _hex(grant["token"]))


def _overlong(body):
    """The first identifier or name of one history item over the shared length limit."""

    try:
        payload = json.loads(base64.b64decode(body["body"]))
    except (KeyError, TypeError, ValueError, RecursionError):
        payload = None
    payload = payload if isinstance(payload, dict) else {}
    return message_limits.overlong_field(
        message_ids={"messageId": body.get("messageId")},
        ids={
            **{name: body.get(name) for name in ("agent", "user", "from", "to", "conversationId", "intent")},
            "replyTo": payload.get("replyTo"),
        },
        names={"topic": payload.get("topic")},
    )


def _log_skipped(app, side, found):
    app._log("warn", "owner.delivery", "history.item_skipped", side=side,
             field=found.field, size=found.size, limit=found.limit)


def handle(exchange, link, request):
    offer = request["offer"]
    require(set(offer) == {"purpose", "generation", "nonce", "binding", "agent", "digest"})
    require(offer["purpose"] == OFFER and _generation(offer["generation"]))
    require(all(_hex(offer[k]) for k in ("nonce", "binding", "digest", "agent")))
    recorder = _recorder(exchange.app)
    if set(request) == {"offer", "proof"}:
        with exchange.direct.access.history(link) as auth:
            require(offer["binding"] == auth.binding)
            auth.verify(offer, request["proof"])
            if not any(_hash(agent) == offer["agent"] for agent in _agents(exchange.app, link, True)):
                return {"unconfirmed": _hash(offer)}
            require(not exchange.stop.is_set())
            grant = {
                "purpose": _GRANT, "offer": _hash(offer), "generation": link.generation,
                "token": exchange.challenges.grant(link, offer),
            }
            return {"grant": grant, "proof": auth.sign(grant)}
    require(set(request) == {"offer", "grant", "body", "proof"})
    grant, body = request["grant"], request["body"]
    _validate_grant(offer, grant)
    require(grant["generation"] == link.generation and isinstance(body, dict))
    require(offer["digest"] == _hash(body) and offer["agent"] == _hash(body["agent"]))
    require(isinstance(body["agent"], str))
    exchange._recheck(link)
    with exchange.direct.access.history(link) as auth:
        require(offer["binding"] == auth.binding and not exchange.stop.is_set())
        auth.verify(_commit(offer, grant), request["proof"])
        exchange.challenges.consume(link, offer, grant["token"])
        require(_published(exchange.app, link.route, body["agent"], incoming=True))
        require(not exchange.stop.is_set())
        found = _overlong(body)
        if found is not None:
            _log_skipped(exchange.app, "received", found)
            return {"committed": _hash(request)}
        try:
            recorder.recover_owner_message(_user(link), body["agent"], body)
        except RecordUnavailable:
            return {"unconfirmed": _hash(request)}
    return {"committed": _hash(request)}


def _send(exchange, link, binding, body):
    offer = {
        "purpose": OFFER, "generation": link.generation, "nonce": secrets.token_hex(32),
        "binding": binding, "agent": _hash(body["agent"]), "digest": _hash(body),
    }
    exchange._recheck(link)
    with exchange.direct.access.history(link) as auth:
        require(auth.binding == binding)
        proof = auth.sign(offer)
    answer = exchange._ask(link, {"offer": offer, "proof": proof})
    if answer == {"unconfirmed": _hash(offer)}:
        return False
    require(set(answer) == {"grant", "proof"})
    grant = answer["grant"]
    _validate_grant(offer, grant)
    with exchange.direct.access.history(link) as auth:
        require(auth.binding == binding and not exchange.stop.is_set())
        auth.verify(grant, answer["proof"])
        require(_published(exchange.app, link.route, body["agent"], incoming=False))
        require(not exchange.stop.is_set())
        proof = auth.sign(_commit(offer, grant))
    request = {"offer": offer, "grant": grant, "proof": proof, "body": body}
    receipt = exchange._ask(link, request)
    if receipt == {"unconfirmed": _hash(request)}:
        return False
    require(receipt == {"committed": _hash(request)})
    return True


def _confirm(cursor, spans, start, end):
    """Remember ranges behind a gap without acknowledging the gap itself."""
    merged = []
    for low, high in sorted([*spans, [start, end]]):
        if low <= cursor + 1:
            cursor = max(cursor, high)
        elif merged and low <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return cursor, merged[:128]


def sync(exchange, link):
    recorder = _recorder(exchange.app)
    with exchange.direct.access.history(link) as auth:
        binding, pair_id = auth.binding, auth.pair_id
    agents = _agents(exchange.app, link, False)
    if not agents:
        return
    scope = _hash([OFFER, pair_id, link.local, link.remote, link.generation, agents])
    path = (scope, binding)
    store = exchange._store()
    with store.transaction(write=False) as rows:
        cursor, saved = rows.get("owner_progress", scope) or (0, None)
    spans = json.loads(saved) if saved else []
    frontier, revisit, limit, retry = exchange.scans.pop(path, (cursor, cursor, cursor, False))
    if retry and max(cursor, revisit) >= limit:
        revisit, limit = cursor, frontier
    after = max(cursor, revisit if retry else frontier)
    page = recorder.owner_history(_user(link), after=after)
    previous = after
    for position, body in page:
        require(not exchange.stop.is_set())
        start, previous = previous + 1, position
        if any(low <= position <= high for low, high in spans):
            continue
        if body is not None and body["agent"] in agents:
            found = _overlong(body)
            if found is not None:
                _log_skipped(exchange.app, "not_sent", found)
            elif not _send(exchange, link, binding, body):
                continue
        cursor, spans = _confirm(cursor, spans, start, position)
        with exchange.direct.access.history(link) as auth:
            require(auth.binding == binding and not exchange.stop.is_set())
            with store.transaction() as rows:
                rows.put("owner_progress", scope, cursor, canonical(spans).decode() if spans else None)
    if cursor < max(frontier, previous):
        if len(exchange.scans) >= 128:
            exchange.scans.pop(next(iter(exchange.scans)))
        exchange.scans[path] = (
            max(frontier, previous), previous if retry else revisit, limit, not retry and frontier > cursor,
        )
