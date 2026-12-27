"""One over-long group item does not affect the other items of the same group."""

from __future__ import annotations

import hashlib
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.app.application.messaging.inbox_surface.groups import group_read_state, requests
from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message, append_message
from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority, exchange, removal
from mobe.core.app.application.messaging.inbox_surface.groups.requests import read_for_member
from mobe.core.app.application.messaging.inbox_surface.history import conversation_authority
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.interface import PersonalState
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import (
    _join,
    _remove,
    _removed_payload,
    pair as pair,
)
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, ADDRESS, _routes, _setup
from tests.support.actor_hosts import module_actor_host_registry
from tests.support.golden.app import golden_daemon as golden_daemon

LONG_ID = "é" * 600


def _shared(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest = golden_daemon(id_form=True, user_agent=True, node="node-b").app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    first, second, route, bus = _pair(boot, monkeypatch, guest, routes)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    logged: list[tuple[str, dict]] = []
    for app in (boot.app, guest):
        monkeypatch.setattr(app, "_log", lambda level, source, event, **fields: logged.append((event, fields)))
    return boot, cid, first, second, route, bus, logged


def _write(boot, cid, entry_id: str, mentions: tuple[str, ...] = ()) -> None:
    log = requests.group_log(boot.app)
    read = log.read_status(cid)
    append_message(boot.app, log, _message(
        boot.app, read, group_id=cid, entry_id=entry_id, author="user:op", sender="user:op",
        text="note", summary="note", reply_to=None, mentions=mentions,
    ))
    boot.advance()


def _events(logged, name: str) -> list[dict]:
    return [fields for event, fields in logged if event == name]


def test_a_snapshot_skips_only_the_over_long_message(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, _route, bus, logged = _shared(golden_daemon, monkeypatch)
    for entry_id in ("m-before", LONG_ID, "m-after"):
        _write(boot, cid, entry_id)

    first.sync()

    view = second.current()[cid][2]
    assert [row.entry_id for row in view.entries if not row.system] == ["m-before", "m-after"]
    assert _events(logged, "group.snapshot_entry_skipped") == [{"field": "entryId", "size": 1200, "limit": 1024}]
    frames = len(bus.frames)
    first.sync()
    assert len(bus.frames) == frames
    stored = requests.group_log(boot.app).read_status(cid).entries
    assert LONG_ID in [row.entry_id for row in stored]
    first.close()


def test_a_snapshot_of_only_over_long_messages_is_refused(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, route, _bus, _logged = _shared(golden_daemon, monkeypatch)
    first.sync()
    before = second.current()[cid][2]
    _write(boot, cid, LONG_ID)
    stored = requests.group_log(boot.app).read_status(cid).entries
    lines = [row.to_line() for row in stored if row.entry_id == LONG_ID]
    assert len(lines) == 1

    assert second.receive(route, cid, "snapshot", lines) is False

    assert second.current()[cid][2] == before
    first.close()


def test_an_earlier_snapshot_does_not_replace_one_with_an_over_long_tail(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, route, _bus, _logged = _shared(golden_daemon, monkeypatch)
    _write(boot, cid, "m-first")
    first.sync()
    earlier = [row.to_line() for row in second.current()[cid][2].entries]
    _write(boot, cid, LONG_ID)
    tail = [row.to_line() for row in requests.group_log(boot.app).read_status(cid).entries if row.entry_id == LONG_ID]
    later = []
    for row in second.current()[cid][2].entries:
        if row.entry_id == "m-first":
            row = replace(row, body=b"edited", payload_sha256=hashlib.sha256(b"edited").hexdigest(), summary="")
        later.append(row.to_line())

    assert second.receive(route, cid, "snapshot", later + tail) is True
    assert second.receive(route, cid, "snapshot", earlier) is False

    shown = {row.entry_id: row.body for row in second.current()[cid][2].entries if not row.system}
    assert shown == {"m-first": b"edited"}
    first.close()


def test_a_snapshot_that_repeats_an_over_long_message_is_refused(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, route, _bus, _logged = _shared(golden_daemon, monkeypatch)
    _write(boot, cid, LONG_ID)
    first.sync()
    before = second.current()[cid][2]
    lines = [row.to_line() for row in before.entries]
    tail = [row.to_line() for row in requests.group_log(boot.app).read_status(cid).entries if row.entry_id == LONG_ID]

    assert second.receive(route, cid, "snapshot", lines + tail + tail) is False

    assert second.current()[cid][2] == before
    first.close()


def _reader(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, _ = _pair(boot, monkeypatch)
    guest = second.app
    guest._log = lambda *args, **fields: None
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(
        author="user:guest",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    ))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")
    boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    boot.advance()
    return boot, cid, first, second, route


def _mark_stored_earlier(boot, guest, cid) -> None:
    entries = requests.group_log(boot.app).read_status(cid).entries
    [at] = [row.created_at_ms for row in entries if row.entry_id == LONG_ID]
    placement = guest._conversation_placement
    personal = PersonalState(lambda: (placement.fs(), placement.write_space(conversation_authority(guest))))
    assert personal.mark_read("user:guest", lambda: [(cid, LONG_ID, at)]) == [(cid, LONG_ID)]


def _unread(guest, cid) -> tuple[int, str | None]:
    [item] = group_read_state(guest, "conversations.unread.list", {"conversationIds": [cid]}, "ipc")["items"]
    return item["unreadCount"], item["lastReadMessageId"]


def _mark(guest, cid, entry_id: str) -> tuple[int, str | None]:
    params = {"conversationId": cid, "throughMessageId": entry_id}
    result = group_read_state(guest, "conversations.read.mark", params, "ipc")
    return result["unreadCount"], result["lastReadMessageId"]


def test_a_read_position_on_an_over_long_message_stays_valid(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, _route = _reader(golden_daemon, monkeypatch)
    _write(boot, cid, "m-first")
    _write(boot, cid, LONG_ID)
    first.sync()
    _mark_stored_earlier(boot, second.app, cid)

    assert _unread(second.app, cid) == (0, "m-first")
    assert _mark(second.app, cid, "m-first") == (0, "m-first")

    _write(boot, cid, "m-next")
    first.sync()
    assert _unread(second.app, cid) == (1, "m-first")
    assert _mark(second.app, cid, "m-next") == (0, "m-next")
    first.close()


def test_an_over_long_message_that_arrives_alone_is_announced_once(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, route = _reader(golden_daemon, monkeypatch)
    _write(boot, cid, "m-first")
    first.sync()
    lines = [row.to_line() for row in second.current()[cid][2].entries]
    _write(boot, cid, LONG_ID)
    _mark_stored_earlier(boot, second.app, cid)
    assert _unread(second.app, cid) == (1, None)
    lines += [row.to_line() for row in requests.group_log(boot.app).read_status(cid).entries if row.entry_id == LONG_ID]
    announced = []
    monkeypatch.setattr(exchange, "notify_history", lambda app, document, **kinds: announced.append((document, kinds)))

    assert second.receive(route, cid, "snapshot", lines) is True
    assert announced == [(cid, {"reset": True, "membership": True})]
    assert _unread(second.app, cid) == (0, "m-first")

    assert second.receive(route, cid, "snapshot", lines) is True
    assert len(announced) == 1
    first.close()


def test_a_read_position_from_before_a_rejoin_is_not_kept(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, _route = _reader(golden_daemon, monkeypatch)
    _write(boot, cid, LONG_ID)
    first.sync()
    _mark_stored_earlier(boot, second.app, cid)
    assert [entry_id for _, entry_id in read_for_member(second.app, cid, "user:guest").left_out] == [LONG_ID]

    boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="left")
    boot.advance()
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="new")
    boot.advance()
    _write(boot, cid, "m-new")
    first.sync()

    assert [entry_id for _, entry_id in second.current()[cid][2].left_out] == [LONG_ID]
    assert read_for_member(second.app, cid, "user:guest").left_out == ()
    assert _unread(second.app, cid) == (1, None)
    first.close()


def test_a_snapshot_keeps_an_over_long_system_entry(golden_daemon, monkeypatch) -> None:
    _boot, cid, first, second, route, _bus, logged = _shared(golden_daemon, monkeypatch)
    first.sync()
    view = second.current()[cid][2]
    lines = []
    for row in view.entries:
        if row.system and row.system.member_id == "user:guest":
            member = replace(row.system.member, display_name="n" * 2049)
            row = replace(row, system=replace(row.system, member=member))
        lines.append(row.to_line())

    assert second.receive(route, cid, "snapshot", lines)
    assert second.receive(route, cid, "snapshot", lines)

    after = second.current()[cid][2]
    assert after.state.join_ids == view.state.join_ids
    assert [m.member_id for m in after.state.members] == [m.member_id for m in view.state.members]
    assert after.state.member("user:guest").display_name == "n" * 2049
    assert _events(logged, "group.system_entry_over_limit") == [
        {"field": "system.member.displayName", "size": 2049, "limit": 2048}
    ]
    first.close()


def test_an_over_long_post_is_refused_and_the_next_is_accepted(golden_daemon, monkeypatch) -> None:
    boot, cid, first, second, route, _bus, logged = _shared(golden_daemon, monkeypatch)
    first.sync()
    read = second.current()[cid][2]
    joins = dict(read.state.join_ids)

    def post(entry_id: str) -> bool:
        entry = _message(second.app, read, group_id=cid, entry_id=entry_id, author="user:guest",
                         sender="user:guest", text="note", summary="note", reply_to=None, mentions=())
        entry = replace(entry, sender_join=None, mention_joins=())
        return second.channel.send(route, cid, "post", {
            "entry": entry.to_line(), "join": joins["user:guest"], "mentions": [],
        })

    assert not post(LONG_ID)
    assert post("m-after")

    stored = requests.group_log(boot.app).read_status(cid).entries
    assert [row.entry_id for row in stored if not row.system] == ["m-after"]
    assert _events(logged, "group.post_refused") == [{"field": "entryId", "size": 1200, "limit": 1024}]
    first.close()


def test_an_over_long_application_is_refused_on_receipt() -> None:
    logged: list[tuple[str, dict]] = []
    app = SimpleNamespace(_log=lambda level, source, event, **fields: logged.append((event, fields)))
    data = {"title": "release", "request": "a" * 32, "recipient": "agent:op:node-1:" + "a" * 1025,
            "issued": time.time_ns() // 1_000_000}
    route = SimpleNamespace(peer={"uid": "u.ou_" + "1" * 32, "deviceId": "node-b"})

    assert not authority.receive(SimpleNamespace(app=app), route, "g." + "a" * 26, data)

    assert _events(logged, "group.application.refused") == [{"field": "recipient", "size": 1041, "limit": 1024}]


def test_messages_of_a_member_with_an_over_long_join_arrive(golden_daemon, monkeypatch) -> None:
    entry_id = requests._entry_id
    monkeypatch.setattr(
        requests, "_entry_id", lambda *parts: LONG_ID if parts[1] == "add" else entry_id(*parts)
    )
    boot, cid, first, second, route, _bus, logged = _shared(golden_daemon, monkeypatch)
    first.sync()
    read = second.current()[cid][2]
    join = dict(read.state.join_ids)["user:guest"]
    assert join == LONG_ID

    entry = _message(second.app, read, group_id=cid, entry_id="from-guest", author="user:guest",
                     sender="user:guest", text="note", summary="note", reply_to=None, mentions=())
    entry = replace(entry, sender_join=None, mention_joins=())
    assert second.channel.send(route, cid, "post", {"entry": entry.to_line(), "join": join, "mentions": []})
    _write(boot, cid, "to-guest", ("user:guest",))
    first.sync()

    view = second.current()[cid][2]
    assert [row.entry_id for row in view.entries if not row.system] == ["from-guest", "to-guest"]
    assert _events(logged, "group.snapshot_entry_skipped") == []
    assert _events(logged, "group.post_refused") == []
    first.close()


@pytest.mark.parametrize("departure", ["removed", "left", "added_again"])
def test_messages_of_a_departed_member_with_an_over_long_join_stay(golden_daemon, monkeypatch, departure) -> None:
    boot, cid, first, second, _route, _bus, logged = _shared(golden_daemon, monkeypatch)
    entry_id = requests._entry_id
    with monkeypatch.context() as patch:
        patch.setattr(requests, "_entry_id", lambda *parts: LONG_ID if parts[1] == "add" else entry_id(*parts))
        boot.call(ADD, conversationId=cid, member="beta", idempotencyKey="beta")
    beta = boot.agent_id("beta")
    log = requests.group_log(boot.app)
    append_message(boot.app, log, _message(
        boot.app, log.read_status(cid), group_id=cid, entry_id="from-beta", author=beta,
        sender=boot.address("beta"), text="note", summary="note", reply_to=None, mentions=(),
    ))
    boot.advance()
    _write(boot, cid, "to-beta", (beta,))

    def messages() -> list[str]:
        first.sync()
        return [row.entry_id for row in second.current()[cid][2].entries if not row.system]

    assert messages() == ["from-beta", "to-beta"]
    who = "beta" if departure == "left" else "user:op"
    boot.call("conversations.members.remove", who, conversationId=cid, memberId=beta, idempotencyKey="out")
    if departure == "added_again":
        boot.call(ADD, conversationId=cid, member="beta", idempotencyKey="beta-again")

    assert messages() == ["from-beta", "to-beta"]
    assert _events(logged, "group.snapshot_entry_skipped") == []
    first.close()


@pytest.mark.parametrize(("changes", "field"), [
    ({"join": "j" * 1025}, "join"),
    ({"mentions": ["j" * 1025]}, "mentionJoins"),
], ids=["join", "mentions"])
def test_a_post_with_an_over_long_join_is_refused_and_logged(golden_daemon, monkeypatch, changes, field) -> None:
    _boot, cid, first, second, route, _bus, logged = _shared(golden_daemon, monkeypatch)
    first.sync()
    read = second.current()[cid][2]
    entry = _message(second.app, read, group_id=cid, entry_id="m-1", author="user:guest",
                     sender="user:guest", text="note", summary="note", reply_to=None, mentions=())
    entry = replace(entry, sender_join=None, mention_joins=())
    payload = {"entry": entry.to_line(), "join": dict(read.state.join_ids)["user:guest"], "mentions": []}

    assert not second.channel.send(route, cid, "post", {**payload, **changes})

    assert _events(logged, "group.post_refused") == [{"field": field, "size": 1025, "limit": 1024}]
    first.close()


@pytest.mark.parametrize(("changes", "field", "size", "limit"), [
    ({"request": "a" * 961}, "request", 961, 960),
    ({"title": "t" * 2049}, "title", 2049, 2048),
], ids=["request", "title"])
def test_each_application_field_is_checked_on_receipt(changes, field: str, size: int, limit: int) -> None:
    logged: list[tuple[str, dict]] = []
    app = SimpleNamespace(_log=lambda level, source, event, **fields: logged.append((event, fields)))
    data = {"title": "release", "request": "a" * 32, "recipient": "agent:op:node-1:helper",
            "issued": time.time_ns() // 1_000_000, **changes}
    route = SimpleNamespace(peer={"uid": "u.ou_" + "1" * 32, "deviceId": "node-b"})

    assert not authority.receive(SimpleNamespace(app=app), route, "g." + "a" * 26, data)

    assert _events(logged, "group.application.refused") == [{"field": field, "size": size, "limit": limit}]


def test_a_removal_notice_with_an_over_long_entry_id_is_refused(pair, monkeypatch) -> None:
    _join(pair)
    data = _removed_payload(pair, _remove(pair, sync=False)["entryId"])
    logged: list[tuple[str, dict]] = []
    monkeypatch.setattr(pair.guest, "_log", lambda level, source, event, **fields: logged.append((event, fields)))

    assert pair.receiver.receive(pair.route, pair.cid, "removed", {**data, "entryId": "e" * 1025}) is False

    assert _events(logged, "group.removal_refused") == [{"field": "entryId", "size": 1025, "limit": 1024}]
    assert not removal.is_removed(pair.guest, pair.cid)
    assert pair.cid in pair.receiver.current()
    assert pair.receiver.receive(pair.route, pair.cid, "removed", data) is True
    assert removal.is_removed(pair.guest, pair.cid)
