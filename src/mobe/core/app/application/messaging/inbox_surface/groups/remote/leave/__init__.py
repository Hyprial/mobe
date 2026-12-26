"""Only a verified human can leave, and only from a specific admission (D-GROUP-SELF-LEAVE)."""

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


def receive(exchange, route, cid, action, data):
    """Never accept a member name, raw event or client-provided chronology."""
    from ... import requests

    app = exchange.app
    if action not in ACTIONS or not is_request(data) or not seats.owns(app, route, app.owner):
        return False
    member = canonical_user_uri(route.peer["owner"])
    creator = canonical_user_uri(app.owner)
    scope, seat = seats.scope(route), seats.binding(route)
    root, join = data["rootId"], data["joinId"]
    writer, operation = app.node_id, data["operationId"]
    if (creator == member or data["scope"] != scope or data["seat"] != seat
            or operation != operation_id(cid, member, root, join, scope, seat, writer)):
        return False

    def current(read):
        return (not exchange.stop.is_set() and app.node_id == writer and canonical_user_uri(app.owner) == creator
                and route.local["owner"] == app.owner and route.local["deviceId"] == writer
                and canonical_user_uri(route.peer["owner"]) == member
                and seats.scope(route) == scope and seats.binding(route) == seat
                and seats.authority_matches(read, route) and seats.can_manage(app, read)
                and seats.owns(app, route, app.owner) and exchange.channel.direct._current(route))

    def prepare(read):
        return requests._system(
            writer, cid, operation, member, requests._stamp(read.entries),
            requests.SystemEvent(requests.EVENT_MEMBER_LEFT, member),
        )

    status, end = exchange.local().self_leave(
        cid, creator=creator, writer=writer, member=member, root_id=root, join_id=join,
        scope=scope, seat=seat, current=current, prepare=prepare if action == "leave" else None,
        changed=exchange.changed.set,
    )
    result = {key: data[key] for key in IDENTITY_FIELDS}
    result["status"] = status
    if end is not None:
        result.update(entryId=end.entry_id, createdAtMs=end.created_at_ms)
    return result
