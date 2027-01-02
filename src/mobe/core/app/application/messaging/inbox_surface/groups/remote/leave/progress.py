"""Local operator actions over a pinned admission. Never wait on network I/O here."""

from mobe.kernel import DaemonRequestError, ipc_errors, is_group_id_segment

from ...members import member_id_of
from ...requests import _invalid, _unavailable, group_log
from . import store

LEAVE = "conversations.members.leave"


def notify(app, cid):
    from .....subscription import notify_history

    notify_history(app, cid, reset=True, membership=True)
    if (hub := getattr(app, "_subscriptions", None)) is not None:
        hub.groups_changed()


def _item(row, views):
    cid, phase = row["cid"], row["phase"]
    item = dict(conversationId=cid, account=row["account"], phase=phase,
                available=False, needsHelp=False, organization=None, joinId=None, version=None, operationId=None)
    if phase == "unverified":
        return item
    item.update(organization=row["org"], joinId=row["join_id"], version=row["version"])
    if phase in store.PENDING:
        item.update(operationId=row["operation"], needsHelp=store.now_ms() - row["started"] >= 60_000)
    if phase in store.ACTIVE and not row["restoring"] and cid in views:
        item["available"] = dict(views[cid][2].state.join_ids).get(row["account"]) == row["join_id"]
    return item


def _status(app, rounds, params):
    cid = params.get("conversationId")
    after, limit = params.get("after", ""), params.get("limit", 50)
    if ((cid and after) or (not cid and params.get("recheck")) or type(limit) is not int or not 1 <= limit <= 100
            or type(params.get("recheck", False)) is not bool or ("after" in params and not is_group_id_segment(str(after)))):
        raise _invalid("invalid leave status query")
    rows, cursor = store.page(app, cid=cid, after=after, limit=limit)
    if params.get("recheck") and rows and rows[0]["phase"] in store.PENDING and rounds:
        rounds.wake(cid)
    views = rounds.current() if rounds else {}
    return {"items": [_item(row, views) for row in rows], "next": cursor}


def handle(app, method, params, trusted_origin):
    caller = app._history_caller(method, params, trusted_origin)
    if (trusted_origin != "ipc" or caller.via != "operator" or caller.on_behalf_of is not None
            or not app.owner or not app.trusted_owner_uid()
            or member_id_of(app, caller.subject) != store.account(app)):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "only the local account can leave a group")
    fields = {"from", "conversationId"}
    if method == LEAVE + ".status":
        fields.update(("after", "limit", "recheck"))
    else:
        fields.update(("joinId", "version"))
        if method == LEAVE:
            fields.add("operationId")
    if (params.keys() - fields or ("conversationId" in params and not is_group_id_segment(str(params["conversationId"])))
            or ("operationId" in params and not isinstance(params["operationId"], str))):
        raise _invalid("invalid group departure parameters")
    log = group_log(app) if getattr(app, "_conversation_placement", None) is not None else None
    rounds = getattr(log, "departures", None)
    try:
        if method == LEAVE + ".status":
            return _status(app, rounds, params)
        if method not in (LEAVE, LEAVE + ".cancel"):
            raise _invalid("unknown group operation")
        cancel = method != LEAVE
        row = store.change(app, params, cancel=cancel)
    except store.Unavailable:
        raise _unavailable() from None
    except (KeyError, ValueError, TypeError):
        raise _invalid("check this account's latest group membership and leave progress") from None
    exchange = getattr(log, "exchange", None)
    if exchange is not None:
        exchange.publications.invalidate(row["cid"], row["account"])
    notify(app, row["cid"])
    if rounds:
        rounds.wake()
    return {"item": _item(row, rounds.current() if rounds else {})}
