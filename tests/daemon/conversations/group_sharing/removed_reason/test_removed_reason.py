"""Removed members keep a durable, authenticated reason without changing other departures."""

from contextlib import closing
from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace

from jsonschema import Draft202012Validator
import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.app.application.messaging.inbox_surface.groups.history import group_history, group_read_state
from mobe.core.app.application.messaging.inbox_surface.groups.messages import reply_in_group, send_to_group
from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, removal
from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.conversations.groups import EVENT_MEMBER_LEFT, GroupEntry, SystemEvent
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, ADDRESS, BOT, _routes, _setup
from tests.daemon.ipc.subscription.group_list.support import within
from tests.support.golden.app import golden_daemon as golden_daemon

GUEST = "user:guest"
REMOVE = "conversations.members.remove"


@pytest.fixture
def pair(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest_daemon = golden_daemon(id_form=True, user_agent=True, node="node-b")
    guest = guest_daemon.app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    source, receiver, route, bus = _pair(boot, monkeypatch, guest, routes)
    fs = LocalOrgFs(
        author=GUEST,
        actor_host_factory=lambda: ActorHostCustody(
            owner="orgfs", fallback=standalone_actor_host_registry
        ),
    )
    guest._conversation_placement = OwnerHomePlacement(guest, fs=fs)
    guest._history_caller = lambda method, params, origin: SimpleNamespace(
        subject=params.get("from", GUEST)
    )
    guest._subscription_state = lambda: ("guest-epoch", "serving")
    yield SimpleNamespace(
        boot=boot,
        cid=cid,
        guest=guest,
        source=source,
        receiver=receiver,
        route=route,
        bus=bus,
    )
    source.close()
    fs.close_effects(timeout=5)


def _join(pair, *, agent=False):
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="join")
    if agent:
        pair.guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, actor="bot") if key == BOT else None
        pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + ADDRESS, idempotencyKey="agent")
    pair.source.sync()
    assert pair.cid in pair.receiver.current()


def _remove(pair, member=GUEST, key="remove", *, sync=True):
    pair.boot.advance()
    answer = pair.boot.call(REMOVE, conversationId=pair.cid, memberId=member, idempotencyKey=key)
    if sync:
        pair.source.sync()
    return answer


def _history(pair, cid=None):
    return group_history(
        pair.guest,
        "conversations.history",
        {"conversationId": cid or pair.cid, "mode": "tail"},
        "ipc",
    )


def _send(pair):
    return send_to_group(
        pair.guest,
        {"conversationId": pair.cid, "message": "after removal", "idempotencyKey": "after-removal"},
        sender=GUEST,
        summary="after removal",
        block={},
    )


def _reply(pair, message_id="seed"):
    row = SimpleNamespace(
        conversation_id=pair.cid,
        message_id="pending-row",
        payload=json.dumps({"groupMessageId": message_id}),
    )
    return reply_in_group(
        pair.guest,
        sender=GUEST,
        row=row,
        text="reply after removal",
        summary="reply",
        pending=True,
        no_mention=True,
    )


def _refused(call):
    with pytest.raises(DaemonRequestError) as raised:
        call()
    return raised.value


def _assert_error(error, cid, code="CONVERSATION_NOT_MEMBER", reason="removed"):
    assert error.code == code
    expected = {"conversationId": cid}
    if reason is not None:
        expected["reason"] = reason
    assert error.data == expected


def _leave(pair):
    log = requests.group_log(pair.boot.app)
    read = log.read_status(pair.cid)
    pair.boot.advance()
    entry = requests._system(
        pair.boot.app.node_id,
        pair.cid,
        requests._entry_id(pair.cid, "leave", GUEST, "self"),
        GUEST,
        requests._stamp(read.entries),
        SystemEvent(EVENT_MEMBER_LEFT, GUEST),
    )
    requests._write_read(log, pair.cid, [entry], complete=True)
    pair.source.sync()


def _removed_payload(pair, entry_id):
    entry = next(row for row in requests.group_log(pair.boot.app).read_status(pair.cid).entries if row.entry_id == entry_id)
    return {"entryId": entry.entry_id, "createdAtMs": entry.created_at_ms}


def test_online_remove_returns_reason_and_notifies(pair):
    _join(pair)
    seed = send(pair.boot, pair.cid, "seed", key="seed")["messageId"]
    pair.source.sync()
    pair.guest._history_caller = lambda method, params, origin: SimpleNamespace(subject=GUEST)
    with _SubscriptionMixin.open_subscription(
        pair.guest, {"from": GUEST, "groups": True}, authorize=lambda: True, agent_list=True
    ) as groups:
        assert groups.next_frame(within(5))["result"]["reason"] == "open"
        with _SubscriptionMixin.open_subscription(
            pair.guest, {"from": GUEST, "conversationId": pair.cid}, authorize=lambda: True
        ) as history:
            assert history.next_frame(within(5))["result"]["reason"] == "open"
            removed = _remove(pair)
            frame = groups.next_frame(within(5))
            assert frame is not None and frame["result"]["type"] == "groups"
            notice = history.next_frame(within(2))
            assert notice is None and history._closed

    for call in (
        lambda: _history(pair),
        lambda: requests.get_group(pair.guest, {"conversationId": pair.cid}, trusted_origin="ipc"),
        lambda: _send(pair),
        lambda: _reply(pair, seed),
    ):
        _assert_error(_refused(call), pair.cid)
    assert pair.receiver.receive(pair.route, pair.cid, "removed", _removed_payload(pair, removed["entryId"])) is True


def test_agent_reader_keeps_not_found_after_owner_removal(pair, monkeypatch):
    _join(pair, agent=True)
    _remove(pair)
    _assert_error(_refused(lambda: _history(pair)), pair.cid)
    notices = []
    monkeypatch.setattr(pair.guest._subscriptions, "groups_changed", lambda: notices.append("groups"))
    _remove(pair, member=BOT, key="remove-agent")
    assert "groups" in notices
    _assert_error(
        _refused(lambda: requests.read_for_member(pair.guest, pair.cid, BOT)),
        pair.cid,
        code="CONVERSATION_NOT_FOUND",
        reason=None,
    )


@pytest.mark.parametrize("manager_removed", [True, False], ids=["removed", "left"])
def test_agent_only_snapshot_preserves_only_manager_removal(pair, manager_removed):
    _join(pair, agent=True)
    if manager_removed:
        _remove(pair)
    else:
        _leave(pair)
    assert pair.cid in pair.receiver.current()
    with pair.receiver.lock:
        stamp, *view = pair.receiver.views[pair.cid]
        pair.receiver.views[pair.cid] = (stamp - 61, *view)
    assert pair.cid not in pair.receiver.current()
    _assert_error(
        _refused(lambda: _history(pair)),
        pair.cid,
        code="CONVERSATION_NOT_MEMBER" if manager_removed else "CONVERSATION_NOT_FOUND",
        reason="removed" if manager_removed else None,
    )


def test_offline_remove_is_learned_after_reconnect(pair, monkeypatch):
    clock = [0]
    monkeypatch.setattr(exchange.time, "monotonic", lambda: clock[0])
    _join(pair)
    query = pair.bus.query
    monkeypatch.setattr(pair.bus, "query", lambda *args, **kwargs: [])
    _remove(pair)
    assert pair.cid in pair.receiver.current()
    monkeypatch.setattr(pair.bus, "query", query)
    pair.source.sync()
    _assert_error(_refused(lambda: _history(pair)), pair.cid, code="CONVERSATION_NOT_FOUND", reason=None)
    clock[0] = 20
    pair.source.sync()
    _assert_error(_refused(lambda: _history(pair)), pair.cid)


def test_remove_reason_survives_exchange_reconstruction(pair):
    _join(pair)
    _remove(pair)
    pair.receiver.close()
    rebuilt = exchange.GroupExchange(pair.receiver.channel.direct, pair.receiver.local)
    pair.receiver = rebuilt
    pair.guest._direct_messages = SimpleNamespace(groups=rebuilt, close=rebuilt.close)
    _assert_error(_refused(lambda: _history(pair)), pair.cid)
    _assert_error(_refused(lambda: _send(pair)), pair.cid)


def test_rejoin_clears_reason_and_rejects_stale_frames(pair):
    _join(pair)
    old_lines = [row.to_line() for row in pair.receiver.current()[pair.cid][2].entries]
    removed = _remove(pair)
    old_removed = _removed_payload(pair, removed["entryId"])
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", old_lines) is False
    _assert_error(_refused(lambda: _history(pair)), pair.cid)

    pair.boot.advance()
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="rejoin")
    pair.source.sync()
    assert pair.receiver.current()[pair.cid][2].state.member(GUEST).joined_at_ms > old_removed["createdAtMs"]
    assert _history(pair)["ok"] is True
    assert _send(pair)["ok"] is True
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", old_lines) is False
    assert pair.receiver.receive(pair.route, pair.cid, "removed", old_removed) is False
    assert _history(pair)["ok"] is True


def test_expired_projection_stays_not_found(pair):
    _join(pair)
    with pair.receiver.lock:
        stamp, *view = pair.receiver.views[pair.cid]
        pair.receiver.views[pair.cid] = (stamp - 61, *view)
    assert pair.cid not in pair.receiver.current()
    _assert_error(_refused(lambda: _history(pair)), pair.cid, code="CONVERSATION_NOT_FOUND", reason=None)


def test_removed_requires_authority_and_a_known_snapshot(pair):
    _join(pair)
    removed = _remove(pair, sync=False)
    data = _removed_payload(pair, removed["entryId"])
    wrong_owner = replace(pair.route, peer={**pair.route.peer, "owner": "stranger"})
    wrong_device = replace(pair.route, peer={**pair.route.peer, "deviceId": "node-c"})
    other_org = replace(pair.route, org="other", view={**pair.route.view, "spaceId": "other-space"})
    unknown = "g." + "z" * 26
    assert pair.receiver.receive(wrong_owner, pair.cid, "removed", data) is False
    assert pair.receiver.receive(wrong_device, pair.cid, "removed", data) is False
    assert pair.receiver.receive(other_org, pair.cid, "removed", data) is False
    assert pair.receiver.receive(pair.route, unknown, "removed", data) is True
    _assert_error(_refused(lambda: _history(pair, unknown)), unknown, code="CONVERSATION_NOT_FOUND", reason=None)
    pair.source.sync()
    assert pair.receiver.receive(pair.route, pair.cid, "removed", data) is True


def test_self_departure_has_no_removed_reason(pair):
    _join(pair)
    _leave(pair)
    assert pair.cid not in pair.receiver.current()
    _assert_error(_refused(lambda: _history(pair)), pair.cid, code="CONVERSATION_NOT_FOUND", reason=None)


def test_old_peer_withdraws_and_retries_with_backoff(pair, monkeypatch):
    clock = [0]
    monkeypatch.setattr(exchange.time, "monotonic", lambda: clock[0])
    _join(pair)
    receive = pair.receiver.channel.receive
    monkeypatch.setattr(
        pair.receiver.channel,
        "receive",
        lambda route, cid, action, data: False if action == "removed" else receive(route, cid, action, data),
    )
    actions = []
    send_wire = pair.source.channel.send

    def record(route, cid, action, data, **kwargs):
        actions.append((clock[0], action))
        return send_wire(route, cid, action, data, **kwargs)

    monkeypatch.setattr(pair.source.channel, "send", record)
    _remove(pair)
    assert actions == [(0, "removed"), (0, "withdraw")]
    assert pair.cid not in pair.receiver.current()
    for stamp, expected in (
        (19, 0), (20, 1), (21, 0), (59, 0), (60, 1), (61, 0),
        (119, 0), (120, 1), (179, 0), (180, 1),
    ):
        before = len(actions)
        clock[0] = stamp
        pair.source.sync()
        assert len(actions) - before == expected
    assert [stamp for stamp, action in actions if action == "removed"] == [0, 20, 60, 120, 180]


def test_removed_backoff_does_not_delay_withdraw_retry(pair, monkeypatch):
    clock = [0]
    monkeypatch.setattr(exchange.time, "monotonic", lambda: clock[0])
    _join(pair)
    receive = pair.receiver.channel.receive
    monkeypatch.setattr(
        pair.receiver.channel,
        "receive",
        lambda route, cid, action, data: False if action in {"removed", "withdraw"} else receive(route, cid, action, data),
    )
    actions = []
    send_wire = pair.source.channel.send

    def record(route, cid, action, data, **kwargs):
        actions.append((clock[0], action))
        return send_wire(route, cid, action, data, **kwargs)

    monkeypatch.setattr(pair.source.channel, "send", record)
    _remove(pair)
    clock[0] = 1
    pair.source.sync()
    assert actions == [(0, "removed"), (0, "withdraw"), (1, "withdraw")]


def _forget_view(pair):
    with pair.receiver.lock:
        pair.receiver.views.pop(pair.cid, None)


def _lines(pair):
    return [row.to_line() for row in pair.receiver.current()[pair.cid][2].entries]


def _rejoin(pair):
    pair.boot.advance()
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="rejoin")
    pair.source.sync()


@pytest.mark.parametrize("agent", [False, True], ids=["account", "agent-stays"])
def test_stale_frames_after_a_rejoin_change_nothing_without_a_view(pair, agent):
    _join(pair, agent=agent)
    before = _lines(pair)
    removed = _remove(pair)
    between = _lines(pair) if agent else None
    notice = _removed_payload(pair, removed["entryId"])
    _rejoin(pair)
    _forget_view(pair)
    for lines in filter(None, (before, between)):
        assert pair.receiver.receive(pair.route, pair.cid, "snapshot", lines) is False
        assert pair.receiver.receive(pair.route, pair.cid, "removed", notice) is False
        _assert_error(_refused(lambda: _history(pair)), pair.cid, code="CONVERSATION_NOT_FOUND", reason=None)
    pair.source.sent.clear()
    pair.source.sync()
    assert _history(pair)["ok"] is True


def test_leaving_after_a_missed_rejoin_is_not_a_removal(pair, monkeypatch):
    _join(pair, agent=True)
    _remove(pair)
    _assert_error(_refused(lambda: _history(pair)), pair.cid)
    query = pair.bus.query
    monkeypatch.setattr(pair.bus, "query", lambda *args, **kwargs: [])
    _rejoin(pair)
    _leave(pair)
    monkeypatch.setattr(pair.bus, "query", query)
    pair.source.sync()
    _forget_view(pair)
    _assert_error(_refused(lambda: _history(pair)), pair.cid, code="CONVERSATION_NOT_FOUND", reason=None)


def _from_new_device(pair, lines):
    route = replace(pair.route, peer={**pair.route.peer, "deviceId": "node-new"},
                    view={**pair.route.view, "authorityDeviceId": "node-new"})
    rows = [GroupEntry.from_line(line) for line in lines]
    seat = exchange.seats.binding(route)
    rows = [replace(row, writer="node-new", system=replace(row.system, seat=seat) if row.system and row.system.seat else row.system)
            for row in rows]
    return route, [row.to_line() for row in rows]


def _roster(pair, monkeypatch, *routes):
    asked = []

    def read(app, **kwargs):
        asked.append(pair.receiver.facts.locked())
        return list(routes)

    monkeypatch.setattr(peer, "routes_for", read)
    return asked


def test_a_new_device_without_this_account_still_pins_the_organization(pair, monkeypatch):
    _join(pair, agent=True)
    joined = _lines(pair)
    _remove(pair)
    route, lines = _from_new_device(pair, joined)
    without_account = [line for line in lines if (row := GroupEntry.from_line(line)) and not (
        row.system and row.system.member_id == GUEST)]
    _forget_view(pair)
    asked = _roster(pair, monkeypatch, route)
    assert pair.receiver.receive(route, pair.cid, "snapshot", without_account) is True
    assert removal.is_removed(pair.guest, pair.cid) is False
    _forget_view(pair)
    newer = exchange._snapshot(pair.guest, route, pair.cid, lines)
    assert newer is not None
    with monkeypatch.context() as patch:
        patch.setattr(exchange.seats, "scope", lambda value: "other-scope")
        assert removal.accept_snapshot(pair.guest, route, pair.cid, newer) is False
    assert pair.receiver.receive(route, pair.cid, "snapshot", lines) is True
    assert asked == [False]
    assert _history(pair)["ok"] is True
    assert asked == [False, False]


@pytest.mark.parametrize("point", ["before-the-row-is-read", "after-the-row-is-read"])
def test_a_delayed_snapshot_from_the_earlier_device_cannot_hide_a_removal(pair, monkeypatch, point):
    _join(pair)
    old_lines = _lines(pair)
    route, lines = _from_new_device(pair, old_lines)
    _forget_view(pair)
    later = max(GroupEntry.from_line(line).created_at_ms for line in lines) + 1
    module, name = (exchange, "_snapshot") if point == "before-the-row-is-read" else (removal, "other_device")
    step = getattr(module, name)

    def pause(*args):
        read = step(*args)
        cid = pair.cid
        monkeypatch.setattr(module, name, step)
        _roster(pair, monkeypatch, route)
        assert pair.receiver.receive(route, cid, "snapshot", lines) is True
        assert pair.receiver.receive(route, cid, "removed", {"entryId": "gone", "createdAtMs": later}) is True
        return read

    monkeypatch.setattr(module, name, pause)
    assert pair.receiver.receive(pair.route, pair.cid, "snapshot", old_lines) is False
    _assert_error(_refused(lambda: _history(pair)), pair.cid)


@pytest.mark.parametrize("marked", [True, False], ids=["removed", "member"])
def test_a_group_made_again_on_a_new_authority_device_is_visible(pair, monkeypatch, marked):
    _join(pair)
    route, lines = _from_new_device(pair, _lines(pair))
    if marked:
        _remove(pair)
        _assert_error(_refused(lambda: _history(pair)), pair.cid)
    _forget_view(pair)
    _roster(pair, monkeypatch, route)
    later = max(GroupEntry.from_line(line).created_at_ms for line in lines) + 1
    notice = {"entryId": "from-new-device", "createdAtMs": later}
    assert pair.receiver.receive(route, pair.cid, "removed", notice) is False
    assert pair.receiver.receive(route, pair.cid, "snapshot", lines) is True
    assert _history(pair)["ok"] is True
    assert removal.is_removed(pair.guest, pair.cid) is False
    assert pair.receiver.receive(route, pair.cid, "removed", notice) is True
    _assert_error(_refused(lambda: _history(pair)), pair.cid)


@pytest.mark.parametrize("agent", [False, True], ids=["no-copy", "agent-stays"])
def test_every_group_method_gives_the_reason(pair, agent):
    _join(pair, agent=agent)
    _remove(pair)
    key = {"idempotencyKey": "after"}
    for call in (
        lambda: requests.within_group(pair.guest, {"groupId": pair.cid}, method="conversations.group.list", trusted_origin="ipc"),
        lambda: requests.within_group(pair.guest, {"groupId": pair.cid, "title": "child", **key},
                                      method="conversations.group.create", trusted_origin="ipc"),
        lambda: requests.get_group(pair.guest, {"conversationId": pair.cid}, trusted_origin="ipc"),
        lambda: requests.add_member(pair.guest, {"conversationId": pair.cid, "member": BOT, **key}, trusted_origin="ipc"),
        lambda: requests.remove_member(pair.guest, {"conversationId": pair.cid, "memberId": GUEST, **key}, trusted_origin="ipc"),
    ):
        _assert_error(_refused(call), pair.cid)


@pytest.mark.parametrize("known", ["authority", "scope"])
@pytest.mark.parametrize("marked", [True, False], ids=["removed", "member"])
def test_another_source_cannot_change_the_recorded_fact(pair, monkeypatch, known, marked):
    _join(pair)
    if marked:
        _remove(pair)
    else:
        _remove(pair, sync=False)
    pair.boot.advance()
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="rejoin")
    read = requests.group_log(pair.boot.app).read_status(pair.cid)
    outgoing = replace(pair.route, local=pair.route.peer, peer=pair.route.local)
    newer = exchange._snapshot(pair.guest, pair.route, pair.cid, exchange._project(read, outgoing))
    assert newer is not None
    with monkeypatch.context() as patch:
        forged = pair.route
        if known == "authority":
            forged = replace(forged, peer={**forged.peer, "owner": "stranger"})
        else:
            patch.setattr(exchange.seats, "scope", lambda route: "other-scope")
        assert removal.accept_snapshot(pair.guest, forged, pair.cid, newer) is False
    assert removal.is_removed(pair.guest, pair.cid) is marked
    assert removal.accept_snapshot(pair.guest, pair.route, pair.cid, newer) is True
    assert removal.is_removed(pair.guest, pair.cid) is False


def test_a_notice_from_the_future_is_refused(pair):
    _join(pair)
    now = exchange.time.time_ns() // 1_000_000
    newest = max(row.created_at_ms for row in pair.receiver.current()[pair.cid][2].entries)
    far = {"entryId": "far", "createdAtMs": max(now, newest) + 3_600_000}
    assert pair.receiver.receive(pair.route, pair.cid, "removed", far) is False
    assert _history(pair)["ok"] is True


def _watch(pair, monkeypatch, answer=None):
    clock, sent = [exchange.time.monotonic()], []
    monkeypatch.setattr(exchange.time, "monotonic", lambda: clock[0])
    send_wire = pair.source.channel.send

    def deliver(route, cid, action, data, **kwargs):
        sent.append((cid, action))
        return send_wire(route, cid, action, data, **kwargs) if answer is None else answer

    monkeypatch.setattr(pair.source.channel, "send", deliver)
    return clock, sent


def test_unreachable_devices_cost_one_repeat_per_round(pair, monkeypatch):
    _join(pair)
    _remove(pair, sync=False)
    read = requests.group_log(pair.boot.app).read_status(pair.cid)
    groups = [f"group-{index}" for index in range(10)]
    pair.source.sent.clear()
    pair.source.local = lambda: SimpleNamespace(groups=lambda: groups, read_status=lambda cid: read)
    clock, sent = _watch(pair, monkeypatch, answer=False)
    rounds = []
    for _ in range(120):
        clock[0] += 5
        sent.clear()
        pair.source.sync()
        rounds.append(list(sent))
    assert max(map(len, rounds)) == 1
    counts = [sum((cid, "removed") in row for row in rounds) for cid in groups]
    assert min(counts) >= 3


def test_an_unknown_device_stops_the_repeats(pair, monkeypatch):
    _join(pair)
    (pair.guest.state_dir / "group-admission.sqlite3").unlink()
    clock, sent = _watch(pair, monkeypatch)
    _remove(pair)
    for _ in range(20):
        clock[0] += 60
        pair.source.sync()
    assert [action for _, action in sent] == ["removed"]


def test_asking_about_an_unknown_group_takes_no_write_lock(pair):
    _join(pair)
    unknown = "g." + "y" * 26
    database = pair.guest.state_dir / "group-admission.sqlite3"
    with closing(sqlite3.connect(database, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        _assert_error(_refused(lambda: _history(pair, unknown)), unknown, code="CONVERSATION_NOT_FOUND", reason=None)
        pair.source.sent.clear()
        pair.source.sync()
        assert any(cid == pair.cid for cid, _ in pair.source.sent)
    database.unlink()
    _assert_error(_refused(lambda: _history(pair, unknown)), unknown, code="CONVERSATION_NOT_FOUND", reason=None)
    assert not database.exists()


def test_marking_a_removed_group_as_read_gives_a_declared_error(pair):
    _join(pair)
    _remove(pair)
    refused = _refused(lambda: group_read_state(
        pair.guest, "conversations.read.mark", {"conversationId": pair.cid, "throughMessageId": "m"}, "ipc"))
    _assert_error(refused, pair.cid)


def _member_errors():
    for spec in METHOD_REGISTRY.specs:
        for error in spec.errors:
            if error.code == "CONVERSATION_NOT_MEMBER" and error.data_schema is not None:
                yield pytest.param(error, id=spec.name)


@pytest.mark.parametrize("error", _member_errors())
def test_not_member_contract_accepts_only_removed_reason(error):
    validator = Draft202012Validator(error.data_schema)
    validator.validate({"conversationId": "g." + "a" * 26})
    validator.validate({"conversationId": "g." + "a" * 26, "reason": "removed"})
    assert not validator.is_valid({"conversationId": "g." + "a" * 26, "reason": "left"})
    assert not validator.is_valid({"conversationId": "g." + "a" * 26, "reason": "other"})
