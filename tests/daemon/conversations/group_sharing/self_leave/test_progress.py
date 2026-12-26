"""A local, account-specific leave survives a missing view, retries and restarting."""

from contextlib import closing
from types import SimpleNamespace
import sqlite3

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups import group_heads
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import (
    BOT, GUEST, _forget_view, _history, _join, _lines, _refused, _rejoin, _remove, _reply, _send,
    golden_daemon as golden_daemon, group_read_state, pair as pair, requests,
)
from tests.daemon.conversations.group_sharing.self_leave.test_authority import _request, _root

LEAVE = "conversations.members.leave"


def _call(pair, suffix="", **params):
    return pair.guest.dispatch_group_request(LEAVE + suffix, {"from": GUEST, **params}, "ipc")


def _status(pair, **params):
    items = _call(pair, ".status", conversationId=pair.cid, **params)["items"]
    assert len(items) == 1 and items[0]["conversationId"] == pair.cid
    return items[0]


def _args(item):
    return {k: item[k] for k in ("conversationId", "joinId", "version")}


def _caller(pair, *, via="operator", subject=GUEST, on_behalf_of=None):
    pair.guest.trusted_owner_uid = lambda: pair.route.local["uid"]
    pair.guest._history_caller = lambda *args: SimpleNamespace(
        subject=subject, via=via, on_behalf_of=on_behalf_of,
    )


def _start(pair, *, agent=False):
    _caller(pair)
    _join(pair, agent=agent)
    initial = _status(pair)
    assert initial["phase"] == "member" and initial["available"]
    assert initial["account"] == GUEST and initial["organization"] == "support"
    assert initial["joinId"] == _request(pair)["joinId"]
    assert "members" not in initial
    return _args(initial)


def _denied(pair):
    for call in (
        lambda: _history(pair), lambda: _send(pair), lambda: _reply(pair),
        lambda: requests.get_group(pair.guest, {"conversationId": pair.cid}, trusted_origin="ipc"),
    ):
        assert _refused(call).code in ("CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER")
    assert group_read_state(pair.guest, "conversations.unread.list", {}, "ipc")["items"] == []
    assert group_heads(pair.guest, GUEST)[0] == ()


@pytest.mark.parametrize("agent", [False, True])
@pytest.mark.parametrize("expired", [False, True])
def test_confirm_stops_local_access_then_only_writer_confirms(pair, expired, agent):
    args = _start(pair, agent=agent)
    before = _lines(pair)
    if expired:
        _forget_view(pair)
        assert not _status(pair)["available"]
    sent = len(pair.bus.frames)
    assert _call(pair, **args)["item"]["phase"] == "waiting"
    assert _call(pair, **args)["item"] == _status(pair)
    assert _root(pair).state.member(GUEST)
    _denied(pair)
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", before)
    _denied(pair)
    if agent:
        assert requests.read_for_member(pair.guest, pair.cid, BOT).state.member(BOT)
    assert len(pair.bus.frames) == sent
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST) is None
    assert _status(pair)["phase"] == "left"
    assert _call(pair, **args)["item"]["phase"] == "left"
    _denied(pair)
    assert not pair.receiver.receive(pair.route, pair.cid, "snapshot", before)
    pair.source.sync()
    if agent:
        assert requests.read_for_member(pair.guest, pair.cid, BOT).state.member(BOT)
    assert "reason" not in (_refused(lambda: _history(pair)).data or {})


@pytest.mark.parametrize("saved", [False, True])
def test_cancel_fences_unanswered_confirmation_and_waits_for_fresh_access(pair, saved):
    args = _start(pair)
    before = _lines(pair)
    if saved:
        _call(pair, **args)
    after = _call(pair, ".cancel", **args)["item"]
    assert after["version"] != args["version"]
    assert _refused(lambda: _call(pair, **args)).code == "INVALID_ARGUMENT"
    assert _refused(lambda: _call(pair, ".cancel", **args)).code == "INVALID_ARGUMENT"
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)
    if saved:
        _denied(pair)
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", before)
    assert _history(pair)["ok"] and _status(pair)["phase"] == "member"


def test_cancellation_during_query_wins_before_the_send_mark(pair, monkeypatch):
    args = _start(pair)
    _call(pair, **args)
    send = pair.receiver.channel.send
    calls = []

    def cancel(route, cid, action, data):
        calls.append(action)
        result = send(route, cid, action, data)
        _call(pair, ".cancel", **args)
        return result

    monkeypatch.setattr(pair.receiver.channel, "send", cancel)
    pair.receiver.sync()
    assert calls == ["leave-check"]
    assert _root(pair).state.member(GUEST)
    assert _status(pair)["phase"] == "member"


@pytest.mark.parametrize("arrived", [False, True])
def test_unknown_send_needs_query_then_explicit_retry_only_if_still_active(pair, monkeypatch, arrived):
    args = _start(pair)
    _call(pair, **args)
    op = _status(pair)["operationId"]
    send = pair.receiver.channel.send
    calls = []

    def drop_result(route, cid, action, data):
        calls.append(action)
        if action == "leave":
            assert _status(pair)["phase"] == "verifying"
            if arrived:
                assert send(route, cid, action, data)
            return False
        return send(route, cid, action, data)

    with monkeypatch.context() as patch:
        patch.setattr(pair.receiver.channel, "send", drop_result)
        pair.receiver.sync()
        assert _status(pair)["phase"] == "verifying"
        assert _refused(lambda: _call(pair, ".cancel", **args)).code == "INVALID_ARGUMENT"
        assert _call(pair, **args)["item"]["phase"] == "verifying"
        _forget_view(pair)
        _status(pair, recheck=True)
        pair.receiver.sync()
        assert calls == ["leave-check", "leave", "leave-check"]
    if not arrived:
        assert _status(pair)["phase"] == "retry"
        assert _call(pair, **args)["item"]["phase"] == "retry"
        assert _refused(lambda: _call(pair, **args, operationId="wrong")).code == "INVALID_ARGUMENT"
        assert _refused(lambda: _call(pair, ".cancel", **args)).code == "INVALID_ARGUMENT"
        _call(pair, **args, operationId=op)
        pair.receiver.sync()
    assert _status(pair)["phase"] == "left"
    assert sum(row.entry_id == op for row in _root(pair).entries) == 1


@pytest.mark.parametrize("agent", [False, True])
def test_owner_removal_and_readmission_supersede_waiting_and_stale_response(pair, agent):
    args = _start(pair, agent=agent)
    _call(pair, **args)
    _remove(pair)
    assert _status(pair)["phase"] == "removed"
    assert _refused(lambda: _history(pair)).data["reason"] == "removed"
    _rejoin(pair)
    current = _status(pair)
    assert current["phase"] == "rejoined" and current["joinId"] != args["joinId"]
    assert _refused(lambda: _call(pair, **args)).code == "INVALID_ARGUMENT"
    pair.receiver.sync()
    assert _history(pair)["ok"] and _root(pair).state.member(GUEST)


@pytest.mark.parametrize("via,subject,behalf", [
    ("session", BOT, None), ("daemon", GUEST, None), ("operator", GUEST, BOT),
    ("operator", "user:other", None), ("adapter", GUEST, None),
])
def test_no_delegation_no_probe(pair, via, subject, behalf):
    args = _start(pair)
    _caller(pair, via=via, subject=subject, on_behalf_of=behalf)
    for action, params in (("", args), (".cancel", args), (".status", {})):
        assert _refused(lambda: _call(pair, action, **params)).code == "CALLER_NOT_AUTHORIZED"
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)


def test_local_save_failure_does_not_send_or_hide(pair):
    args = _start(pair)
    with closing(sqlite3.connect(pair.guest.state_dir / "group-admission.sqlite3")) as db:
        db.execute("""CREATE TRIGGER cannot_save BEFORE UPDATE ON group_departure
                      BEGIN SELECT RAISE(ABORT, 'unavailable'); END""")
    count = len(pair.bus.frames)
    with pytest.raises(DaemonRequestError) as failure:
        _call(pair, **args)
    assert failure.value.code == "DAEMON_UNAVAILABLE"
    pair.receiver.sync()
    assert _status(pair)["phase"] == "member" and _history(pair)["ok"]
    assert len(pair.bus.frames) == count


@pytest.mark.parametrize("agent", [True, False])
def test_progress_shuts_the_open_subscription_and_invalidates_group_heads(pair, agent):
    from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
    from tests.daemon.ipc.subscription.group_list.support import within

    args = _start(pair, agent=agent)
    with _SubscriptionMixin.open_subscription(
        pair.guest, {"from": GUEST, "groups": True}, authorize=lambda: True, agent_list=True
    ) as groups, _SubscriptionMixin.open_subscription(
        pair.guest, {"from": GUEST, "conversationId": pair.cid}, authorize=lambda: True
    ) as history:
        assert groups.next_frame(within(5))["result"]["reason"] == "open"
        assert history.next_frame(within(5))["result"]["reason"] == "open"
        _call(pair, **args)
        assert groups.next_frame(within(2))["result"]["type"] == "groups"
        assert history.next_frame(within(2)) is None and history._closed


def test_cancel_after_send_mark_is_refused_even_if_no_frame_has_left(pair, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.leave import store

    args = _start(pair)
    _call(pair, **args)
    row = store.next_due(pair.guest)
    assert store.schedule(pair.guest, row, sending=True)
    assert _refused(lambda: _call(pair, ".cancel", **args)).code == "INVALID_ARGUMENT"
    _forget_view(pair)
    assert _status(pair)["phase"] == "verifying"
    _denied(pair)
    monkeypatch.setattr(store, "now_ms", lambda: row["started"] + 65_000)
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)
    assert _status(pair)["phase"] == "retry"
    assert _status(pair)["needsHelp"]
    assert _call(pair, **args)["item"]["phase"] == "retry"
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)


def test_outage_backoff_shared_recheck_and_cancel_before_healthy_send(pair, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.leave import store

    args = _start(pair)
    clock = [0]
    monkeypatch.setattr(store, "now_ms", lambda: 2_000_000_000_000 + clock[0] * 1000)
    calls = []

    def offline(route, cid, action, data):
        calls.append((clock[0], action))
        _status(pair, recheck=True)
        pair.receiver.sync()
        return False

    with monkeypatch.context() as patch:
        patch.setattr(pair.receiver.channel, "send", offline)
        _call(pair, **args)
        for instant in [0, 1, 19, 20, 59, 60, 119, 120, 179, 180]:
            clock[0] = instant
            pair.receiver.sync()
            assert _status(pair)["needsHelp"] == (instant >= 60)
        assert calls == [(s, "leave-check") for s in [0, 20, 60, 120, 180]]
        clock[0] += 1
        for _ in range(4):
            _status(pair, recheck=True)
        pair.receiver.sync()
        pair.receiver.sync()
        assert calls[-1] == (181, "leave-check") and len(calls) == 6
    _call(pair, ".cancel", **args)
    clock[0] += 60
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)


def test_real_caller_must_be_bound_and_extra_arguments_are_not_accepted(pair):
    pair.route.local["uid"] = "u.643b99bc-a6c5-49e7-bb2e-9018a12a9427"
    args = _start(pair)
    del pair.guest._history_caller
    pair.guest._bound_inbox_uid = pair.guest.trusted_owner_uid
    assert _status(pair)["phase"] == "member"
    for extra in ({"memberId": GUEST}, {"owner": GUEST}, {"actor": BOT}, {"uid": "forged"},
                  {"action": "remove"}, {"onBehalfOf": BOT}, {"operationId": None}):
        _refused(lambda: _call(pair, **args, **extra))
    assert _call(pair, **args)["item"]["phase"] == "waiting"
    old = pair.guest.trusted_owner_uid
    for uid in (None, "u." + "z" * 26):
        pair.guest.trusted_owner_uid = lambda uid=uid: uid
        pair.receiver.sync()
        assert _root(pair).state.member(GUEST)
        for suffix, params in (("", args), (".cancel", args), (".status", {})):
            _refused(lambda: _call(pair, suffix, **params))
    pair.guest.trusted_owner_uid = old
    pair.receiver.sync()
    assert _status(pair)["phase"] == "left"


def test_unknown_legacy_join_and_paged_progress(pair):
    args = _start(pair)
    with closing(sqlite3.connect(pair.guest.state_dir / "group-admission.sqlite3")) as db:
        db.execute("DROP TABLE group_departure")
        for i in ["a", "x", "z"]:
            db.execute("INSERT INTO own_membership VALUES (?,?,?,?,?,?)",
                       ("g." + i * 26, "user:root", "first", "source", 123, None))
        db.commit()
    assert _status(pair)["phase"] == "unverified"
    assert _status(pair)["joinId"] is None and not _status(pair)["available"]
    assert _refused(lambda: _call(pair, **args)).code == "INVALID_ARGUMENT"
    first = _call(pair, ".status", limit=2)
    last = _call(pair, ".status", after=first["next"], limit=2)
    assert first["next"] == first["items"][1]["conversationId"]
    assert last["next"] is None
    assert len({item["conversationId"] for item in first["items"] + last["items"]}) == 4
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", _lines(pair))
    assert _status(pair)["phase"] == "member"
    for params in ({"limit": 0}, {"limit": 101}, {"after": pair.cid, "conversationId": pair.cid},
                   {"recheck": True}, {"recheck": "true", "conversationId": pair.cid}, {"limit": False}):
        assert _refused(lambda: _call(pair, ".status", **params)).code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("field", ["authorityDeviceId", "addedAt", "deviceId", "uid", "tailnetId"])
def test_changed_seat_or_device_never_receives_the_persisted_operation(pair, field, monkeypatch):
    args = _start(pair)
    _call(pair, **args)
    _forget_view(pair)
    source = pair.route.view if field in pair.route.view else pair.route.peer
    monkeypatch.setitem(source, field, "new")
    prior = len(pair.bus.frames)
    pair.receiver.sync()
    assert len(pair.bus.frames) == prior
    assert _root(pair).state.member(GUEST)
    assert _status(pair)["phase"] in ("waiting", "unverified")
    _denied(pair)


def test_unreadable_status_fails_closed_even_with_a_live_agent_view(pair):
    _start(pair, agent=True)
    (pair.guest.state_dir / "group-admission.sqlite3").write_bytes(b"unreadable")
    for call in (lambda: _status(pair), lambda: _history(pair), lambda: _send(pair)):
        assert _refused(call).code == "DAEMON_UNAVAILABLE"
    assert _root(pair).state.member(GUEST)


def test_leave_during_the_final_route_check_stops_an_old_unsent_post(pair, monkeypatch):
    args = _start(pair)
    direct = pair.receiver.channel.direct
    current = direct._current
    before = _root(pair).entries
    sent = len(pair.bus.frames)

    def confirm(route):
        result = current(route)
        _call(pair, **args)
        return result

    monkeypatch.setattr(direct, "_current", confirm)
    _refused(lambda: _send(pair))
    assert _status(pair)["phase"] == "waiting"
    assert _root(pair).entries == before and len(pair.bus.frames) == sent


def test_snapshot_for_later_departure_cannot_complete_the_earlier_request(pair):
    from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import ADD, _leave

    args = _start(pair, agent=True)
    _call(pair, **args)
    _remove(pair, sync=False)
    pair.boot.advance()
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="another")
    _leave(pair)
    assert _status(pair)["phase"] == "superseded"
    _denied(pair)
    assert requests.read_for_member(pair.guest, pair.cid, BOT).state.member(BOT)


def _restart(pair):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.exchange import GroupExchange

    pair.receiver.close()
    pair.receiver = GroupExchange(pair.receiver.channel.direct, pair.receiver.local)
    pair.guest._direct_messages = SimpleNamespace(groups=pair.receiver, close=pair.receiver.close)


@pytest.mark.parametrize("state", ["waiting", "verifying", "committed"])
def test_rebuilt_exchange_checks_progress_without_replaying_sent_operations(pair, state, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.leave import store

    args = _start(pair)
    result = _call(pair, **args)["item"]
    if state != "waiting":
        assert store.schedule(pair.guest, store.next_due(pair.guest), sending=True)
    if state == "committed":
        assert pair.receiver.channel.send(pair.route, pair.cid, "leave", _request(pair))["status"] == "left"
    _restart(pair)
    assert _status(pair)["operationId"] == result["operationId"]
    _denied(pair)
    sent = []
    send = pair.receiver.channel.send

    def trace(route, cid, action, data):
        sent.append(action)
        return send(route, cid, action, data)

    monkeypatch.setattr(pair.receiver.channel, "send", trace)
    pair.receiver.sync()
    assert sent == (["leave-check", "leave"] if state == "waiting" else ["leave-check"])
    assert _status(pair)["phase"] == ("retry" if state == "verifying" else "left")
    _restart(pair)
    _denied(pair)
    assert _status(pair)["phase"] == ("retry" if state == "verifying" else "left")
    assert sum(row.entry_id == result["operationId"] for row in _root(pair).entries) == int(state != "verifying")


def test_second_device_late_notice_is_bound_to_original_admission(pair, golden_daemon, monkeypatch):
    from dataclasses import replace

    from mobe.core.app.application.messaging.direct_users import peer
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats
    from mobe.core.app.composition.conversations import OwnerHomePlacement
    from mobe.core.edge.adapters.transport.transport import KeySpace

    other = golden_daemon(id_form=True, user_agent=True, node="node-c").app
    other.owner = "guest"
    other._device_keys = pair.guest._device_keys
    other._conversation_placement = OwnerHomePlacement(other)
    other.agents = SimpleNamespace(get=lambda key: None)
    other._require_orgfs_runtime = pair.guest._require_orgfs_runtime
    writer = pair.boot.app
    to_b = peer.routes_for(writer)[0]
    to_c = replace(to_b, peer={**to_b.peer, "deviceId": other.node_id,
                              "masterPublic": "other-master", "serverPublic": "other-server"})
    to_a = replace(to_c, peer=to_c.local, local=to_c.peer)

    def lookup(app, **kwargs):
        if app is writer:
            return [to_b, to_c]
        return [to_a if app is other else pair.route]

    monkeypatch.setattr(peer, "routes_for", lookup)
    monkeypatch.setattr(seats, "routes_for", lookup)
    receiver = exchange.GroupExchange(peer.DirectMessages(other, pair.bus, KeySpace()), pair.receiver.local)
    other._direct_messages = SimpleNamespace(groups=receiver, close=receiver.close)
    second = SimpleNamespace(guest=other, receiver=receiver, route=to_a, cid=pair.cid)
    _caller(second)
    args = _start(pair)
    assert _status(second)["joinId"] == args["joinId"]
    assert _status(second)["version"] != args["version"]
    assert _refused(lambda: _call(second, **args)).code == "INVALID_ARGUMENT"
    _call(pair, **args)
    assert _status(second)["phase"] == "member"
    pair.receiver.sync()
    assert _status(pair)["phase"] == "left"
    notices = []
    send = pair.source.channel.send

    def lose(route, cid, action, payload):
        if route == to_c and action == "left":
            notices.append(payload)
            return False
        return send(route, cid, action, payload)

    with monkeypatch.context() as patch:
        patch.setattr(pair.source.channel, "send", lose)
        pair.source.sync()
        assert len(notices) == 1
        assert _status(second)["phase"] == "member" and not _status(second)["available"]
        pair.source.sync()
        assert len(notices) == 1
    _restart(second)
    key = pair.cid, to_c.pin
    pair.source.notices.rows[key].due = 0
    pair.source.sync()
    assert pair.source.notices.confirmed(key)
    assert _status(second)["phase"] == "left"
    _rejoin(pair)
    assert _status(second)["phase"] == "rejoined"
    assert not second.receiver.receive(to_a, pair.cid, "left", notices[0])
    assert _status(second)["available"]


def test_late_untrusted_notification_cannot_evict_a_local_agent_view(pair):
    _start(pair, agent=True)
    _call(pair, **_args(_status(pair)))
    pair.receiver.sync()
    assert _status(pair)["phase"] == "left"
    pair.source.sync()
    current = _status(pair)
    for data in ({}, {"status": "left"}, {"entryId": "forged", "createdAtMs": 42}):
        assert not pair.receiver.receive(pair.route, pair.cid, "left", data)
        assert _status(pair) == current
        assert requests.read_for_member(pair.guest, pair.cid, BOT).state.member(BOT)


@pytest.mark.parametrize("origin", ["worker", "member-relay", "adapter", None])
def test_operator_claim_from_another_origin_cannot_probe_cancel_or_leave(pair, origin):
    args = _start(pair)
    for suffix, params in ((".status", {}), ("", args), (".cancel", args)):
        with pytest.raises(DaemonRequestError) as exc:
            pair.guest.dispatch_group_request(LEAVE + suffix, {"from": GUEST, **params}, origin)
        assert exc.value.code == "CALLER_NOT_AUTHORIZED"
    assert _status(pair)["phase"] == "member"
    pair.receiver.sync()
    assert _root(pair).state.member(GUEST)


def test_duplicate_valid_left_notice_does_not_withdraw_an_independent_agent(pair):
    from mobe.core.app.application.messaging.direct_users import peer
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import removal

    args = _start(pair, agent=True)
    _call(pair, **args)
    pair.receiver.sync()
    pair.source.sync()
    assert _status(pair)["phase"] == "left"
    route = peer.routes_for(pair.boot.app)[0]
    notice = removal.departure_notice(_root(pair), route)
    assert notice and pair.receiver.receive(pair.route, pair.cid, "left", notice)
    assert requests.read_for_member(pair.guest, pair.cid, BOT).state.member(BOT)
    _denied(pair)


@pytest.mark.parametrize("agent", [False, True])
def test_same_snapshot_restoring_access_after_cancel_notifies_the_group_list_once(pair, agent):
    from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
    from tests.daemon.ipc.subscription.group_list.support import within

    args = _start(pair, agent=agent)
    snapshot = _lines(pair)
    _call(pair, **args)
    _call(pair, ".cancel", **args)
    assert not _status(pair)["available"]
    with _SubscriptionMixin.open_subscription(
        pair.guest, {"from": GUEST, "groups": True}, authorize=lambda: True, agent_list=True
    ) as groups:
        assert groups.next_frame(within(5))["result"]["reason"] == "open"
        assert pair.receiver.receive(pair.route, pair.cid, "snapshot", snapshot)
        assert _status(pair)["available"] and _history(pair)["ok"]
        frame = groups.next_frame(within(2))
        assert frame is not None and frame["result"]["type"] == "groups"
        assert pair.receiver.receive(pair.route, pair.cid, "snapshot", snapshot)
        assert groups.next_frame(within(0.05)) is None
