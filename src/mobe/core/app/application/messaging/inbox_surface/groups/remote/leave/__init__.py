"""Only a verified human can leave, and only from a specific admission (D-GROUP-SELF-LEAVE)."""

from mobe.core.domain.messaging.interface import GroupLog, LeaveCheck, RecordUnavailable
from mobe.kernel import MAX_TIME_MS, canonical_user_uri

from .. import seats

ACTIONS = ("leave-check", "leave")
REQUEST_FIELDS = {"rootId", "joinId", "scope", "seat", "operationId"}
IDENTITY_FIELDS = ("rootId", "joinId", "operationId")


def operation_id(cid, member, root, join, scope, seat, writer):
    from ...requests import _entry_id

    return _entry_id(cid, "leave", member, root, join, scope, seat, writer)


def is_request(data):
    return (isinstance(data, dict) and data.keys() == REQUEST_FIELDS
            and all(isinstance(value, str) and 0 < len(value) <= 256 for value in data.values()))


def valid_result(data, result):
    if not is_request(data) or not isinstance(result, dict):
        return False
    if any(result.get(key) != data[key] for key in IDENTITY_FIELDS):
        return False
    keys = {*IDENTITY_FIELDS, "status"}
    if result.get("status") in ("active", "superseded"):
        return result.keys() == keys
    return (result.get("status") in ("left", "removed")
            and result.keys() == keys | {"entryId", "createdAtMs"}
            and isinstance(result["entryId"], str) and 0 < len(result["entryId"]) <= 256
            and type(result["createdAtMs"]) is int and 0 < result["createdAtMs"] <= MAX_TIME_MS)


def _verify(exchange, route, cid, data, read):
    app = exchange.app
    member = canonical_user_uri(route.peer["owner"])
    creator = canonical_user_uri(app.owner)
    scope, seat = seats.scope(route), seats.binding(route)
    root, join = data["rootId"], data["joinId"]
    if (creator == member or route.local["owner"] != app.owner or route.local["deviceId"] != app.node_id
            or data["scope"] != scope or data["seat"] != seat
            or data["operationId"] != operation_id(cid, member, root, join, scope, seat, app.node_id)
            or not seats.authority_matches(read, route) or not seats.can_manage(app, read)
            or not seats.owns(app, route, app.owner) or exchange.stop.is_set()
            or not exchange.channel.direct._current(route)):
        raise RecordUnavailable("unverified-group-departure")
    return LeaveCheck(creator, app.node_id, root, member, join, scope, seat)


def receive(exchange, route, cid, action, data):
    """Never accept a member name, raw event or client-provided chronology."""
    from ... import requests

    if action not in ACTIONS or not is_request(data) or not seats.owns(exchange.app, route, exchange.app.owner):
        return False
    log = exchange.local()
    read = log.read_status(cid)
    for attempt in range(2):
        check = _verify(exchange, route, cid, data, read)
        status, end = check.outcome(read)
        if action == "leave-check" or status != "active":
            break
        entry = requests._system(
            check.writer, cid, data["operationId"], check.member, requests._stamp(read.entries),
            requests.SystemEvent(requests.EVENT_MEMBER_LEFT, check.member),
        )
        try:
            if log.append(cid, [entry], member_snapshot=check):
                exchange.changed.set()
        except GroupLog.RetryMemberWrite:
            if attempt:
                return False
            read = log.read_status(cid)
            continue
        except GroupLog.MemberConflict:
            return False
        read = log.read_status(cid)
        status, end = _verify(exchange, route, cid, data, read).outcome(read)
        if status == "active":
            return False
        break
    result = {key: data[key] for key in IDENTITY_FIELDS}
    result["status"] = status
    if end is not None:
        result.update(entryId=end.entry_id, createdAtMs=end.created_at_ms)
    return result
