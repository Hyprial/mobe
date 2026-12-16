"""Operator-only, explicitly selected, in-app user conversations."""

from __future__ import annotations

from typing import Any

from .rooms import conversation
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, parse_user_uri

from .endpoint import MAX_TEXT_BYTES, DirectUsers, message_id as message_id


def start(app: Any, session: Any, keys: Any) -> None:
    if previous := getattr(app, "_direct_users", None):
        previous.close()
        app._direct_users = None
    if getattr(app, "node_id", None) and callable(getattr(session, "declare_query_handler", None)):
        app._direct_users = DirectUsers(app, session, keys)


def dispatch(app: Any, message: Any) -> bool:
    client = getattr(app, "_direct_users", None)
    return bool(client and client.deliver(message))


def _invalid() -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "expected one direct member and a plain message")


def _resolve(app: Any, member: object) -> Any:
    if not isinstance(member, str) or not parse_user_uri(member) or len(member) > 256:
        raise _invalid()
    if app._local_delivery is None or not app._bound_inbox_uid():
        return None
    client = getattr(app, "_direct_users", None)
    return client.resolve(member) if client else None


def directory(app: Any, params: dict) -> dict:
    if params.get("kind") != "user" or params.keys() - {"kind", "directUser"}:
        raise _invalid()
    peer = _resolve(app, params["directUser"])
    if peer is None:
        return {"targets": []}
    return {"targets": [{
        "targetKind": "user",
        "targetUri": peer.user,
        "actor": peer.user,
        "status": "user-inbox",
        "displayName": peer.owner.removeprefix("user:"),
        "orgs": [peer.org],
        "deliverable": True,
    }]}


def admit(app: Any, caller: Any, params: dict) -> Any:
    targets = params.get("to")
    if "directUser" in params:
        raise _invalid()
    if not isinstance(targets, list) or not any(isinstance(t, dict) for t in targets):
        return None
    if len(targets) != 1 or set(targets[0]) != {"directUser", "targetUri"}:
        raise _invalid()
    allowed = {"actor", "from", "to", "message", "summary",
               "idempotencyKey", "conversationId", "kind"}
    selected = targets[0]
    target = selected["targetUri"]
    if (caller.via != "operator" or caller.on_behalf_of is not None
            or params.keys() - allowed or params.get("kind", "message") != "message"
            or not isinstance(target, str) or not parse_user_uri(target)
            or not isinstance(params.get("message"), str) or not params["message"].strip()
            or len(params["message"].encode()) > MAX_TEXT_BYTES
            or not isinstance(params.get("idempotencyKey"), str)
            or not 1 <= len(params["idempotencyKey"]) <= 128):
        raise _invalid()
    cid = conversation(caller.sender, target)
    if "conversationId" in params and params["conversationId"] != cid:
        raise _invalid()
    peer = _resolve(app, selected["directUser"])
    bound = app._bound_inbox_uid()
    if (peer is None or not bound or caller.sender != canonical_user_uri(bound)
            or target != peer.user or peer.source != caller.sender or caller.sender == target):
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "no active member inbox", {"target": target})
    return peer
