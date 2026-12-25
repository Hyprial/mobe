"""Resolve a single due departure per group-sharing round. No network operation runs under a storage lock."""

from .. import seats
from . import store, valid_result
from .progress import notify


def _route(exchange, row):
    app = exchange.app
    for route in seats.routes_for(app):
        if (route.org == row["org"] and route.local["deviceId"] == app.node_id
                and route.local["uid"] == row["uid"] and route.local["owner"] == app.owner
                and route.peer["deviceId"] == route.view["authorityDeviceId"] == row["device"]
                and seats.scope(route) == row["scope"] and seats.binding(route) == row["seat"]
                and seats.owns(app, route, route.peer["owner"])):
            return route
    return None


def _active(exchange, route, row):
    return (not exchange.stop.is_set() and row["uid"] == exchange.app.trusted_owner_uid()
            and store.account(exchange.app) == row["account"] and exchange.channel.direct._current(route))


def _record(exchange, route, row, result):
    from ..removal import accept_departure

    cid = row["cid"]
    if not _active(exchange, route, row):
        return
    with exchange.facts:
        saved = accept_departure(exchange.app, route, cid, result, target=row)
    if saved:
        notify(exchange.app, cid)


def _check(exchange, row, *, manual):
    app, cid = exchange.app, row["cid"]
    request = store.request(row)
    route = _route(exchange, row)
    if not route or not _active(exchange, route, row):
        return
    answer = exchange.channel.send(route, cid, "leave-check", request)
    if not valid_result(request, answer) or not _active(exchange, route, row):
        return
    if answer["status"] != "active":
        _record(exchange, route, row, answer)
        return
    if row["phase"] in ("verifying", "retry"):
        if row["phase"] == "verifying" and store.schedule(app, row, retry=True):
            notify(app, cid)
        return
    if manual or not store.schedule(app, row, sending=True):
        return
    if not _active(exchange, route, row):
        return
    result = exchange.channel.send(route, cid, "leave", request)
    if valid_result(request, result) and result["status"] != "active":
        _record(exchange, route, row, result)


def one(exchange):
    if not exchange.departure_lock.acquire(blocking=False):
        return
    try:
        if not exchange.departure_recovered:
            exchange.departure_recovered = store.recover(exchange.app)
        with exchange.lock:
            manual = next(iter(exchange.departure_checks), None)
            if manual:
                exchange.departure_checks.pop(manual)
        row = store.next_due(exchange.app, manual)
        if row is None:
            return
        with exchange.lock:
            exchange.departure_running = row["cid"]
            exchange.departure_checks.pop(row["cid"], None)
        if manual or store.schedule(exchange.app, row):
            _check(exchange, row, manual=manual is not None)
    finally:
        with exchange.lock:
            exchange.departure_running = None
        exchange.departure_lock.release()
