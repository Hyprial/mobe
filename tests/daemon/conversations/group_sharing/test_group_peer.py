"""Exercise the group endpoint over the direct sidecar test port, with two independent roots."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups import group_read_state, requests
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.transport.transport import KeySpace
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, ADDRESS, BOT, _routes, _setup
from tests.daemon.transport.inbox.test_direct_peer import Box, Bus
from tests.support.golden.app import golden_daemon as golden_daemon


def _pair(boot, patch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats

    routes, _ = _routes(boot, patch)
    route = routes[0]
    for row in (route.local, route.peer):
        row.update(masterPublic="k-" + row["deviceId"], serverPublic="s-" + row["deviceId"])
    route.view.update(tailnetRevision=1, revision="a" * 64)
    box, bus = Box(), Bus()
    patch.setattr(boot.app, "_tailnet_service", box, raising=False)
    guest = SimpleNamespace(owner="guest", node_id="node-b", _tailnet_service=box,
                            agents=SimpleNamespace(get=lambda key: None))
    other = replace(route, local=route.peer, peer=route.local)
    def lookup(app, *, required_org=None):
        return [item for item in (routes if app is boot.app else [other])
                if required_org is None or item.org == required_org]

    patch.setattr(seats, "routes_for", lookup)
    patch.setattr(peer, "routes_for", lookup)
    directory = next(space for space in boot.fs.spaces() if space.space_id == route.view["spaceId"])
    guest._require_orgfs_runtime = lambda: SimpleNamespace(facade=SimpleNamespace(spaces=lambda: [directory]))
    owner_log = requests.group_log(boot.app)
    def local():
        return SimpleNamespace(groups=lambda: ())

    first = exchange.GroupExchange(peer.DirectMessages(boot.app, bus, KeySpace()), lambda: owner_log)
    second = exchange.GroupExchange(peer.DirectMessages(guest, bus, KeySpace()), local)
    return first, second, other, bus


def test_authenticated_group_projection_and_return_post(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
    first.sync()
    read = second.current()[cid][2]
    created, *rest = read.entries
    foreign = replace(read, entries=(replace(created, writer="other-node"), *rest))
    assert not exchange._admitted(foreign, route, receiving=True)
    assert not exchange._project(foreign, peer.routes_for(boot.app)[0])
    assert read.state.member(BOT).address == ADDRESS
    assert read.state.member("user:guest").manager is False
    assert not second.receive(route, cid, "snapshot", [row.to_line() for row in read.entries[:-2]])
    alpha = boot.agent_id("alpha")
    entry = _message(second.app, read.timeline, created=read.state.created_at_ms, group_id=cid,
                     entry_id="message-one", overlays=read.overlays, author="user:guest", sender="user:guest",
                     text="number two items", summary="test", reply_to=None, mentions=(alpha,))
    joins = dict(read.state.join_ids)
    payload = dict(entry=entry.to_line(), join=joins[entry.sender], mentions=[joins[alpha]])
    assert not second.channel.send(route, cid, "post", {**payload, "join": "stale"})
    assert not second.channel.send(route, cid, "post", {**payload, "mentions": ["old"]})
    forged = replace(entry, sender=read.state.created_by)
    assert not second.channel.send(route, cid, "post", {**payload, "entry": forged.to_line()})
    assert second.channel.send(route, cid, "post", payload)
    assert second.channel.send(route, cid, "post", payload)
    assert all(b"number two items" not in frame for frame in bus.frames)
    first.sync()
    updated = second.current()[cid][2]
    assert [row.body for row in updated.entries if not row.system] == [entry.body]
    assert exchange._admitted(updated, route, receiving=True)[BOT] == joins[BOT]
    boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="leave")
    assert not second.channel.send(route, cid, "post", payload)
    first.close()
    second.close()


def test_device_authority_and_expired_view(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="only-bot")
    first.sync()
    read = second.current()[cid][2]
    assert read.state.member("user:guest") is None
    assert BOT in exchange._admitted(read, route, receiving=True)
    changed = replace(route, local={**route.local, "deviceId": "another"})
    assert not exchange._admitted(read, changed, receiving=True)
    changed = replace(route, local={**route.local, "addedAt": "later"})
    assert not exchange._admitted(read, changed, receiving=True)
    bus.swap = True
    assert not first.channel.send(peer.routes_for(boot.app)[0],
                                  cid, "snapshot", [r.to_line() for r in read.entries])
    second.views[cid] = (0, route, read)
    assert cid not in second.current()
    first.close()
    second.close()


def test_withdrawn_grant_clears_projection(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    first.sync()
    assert cid in second.current()
    boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="leave")
    first.sync()
    assert cid not in second.current()
    first.close()
    second.close()


UNREAD = "conversations.unread.list"
MARK = "conversations.read.mark"


def _preview(mid, author, text):
    return {"messageId": mid, "fromDisplayName": author, "excerpt": text, "bodyOmitted": False}


def test_remote_preview_respects_projection_and_read_position(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author="user:guest"))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")

    def items():
        return group_read_state(guest, UNREAD, {"conversationIds": [cid]}, "ipc")["items"]

    try:
        private = send(boot, cid, "before admission", key="private")["messageId"]
        boot.advance()
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
        first.sync()
        assert items() == [{"conversationId": cid, "unreadCount": 0, "lastReadMessageId": None, "preview": None}]
        answer = send(boot, cid, "visible reply", "alpha", key="reply", replyTo=private)["messageId"]
        first.sync()
        preview = _preview(answer, "alpha", "visible reply")
        assert items() == [{"conversationId": cid, "unreadCount": 1, "lastReadMessageId": None, "preview": preview}]
        group_read_state(guest, MARK, {"conversationId": cid, "throughMessageId": answer}, "ipc")
        [seen] = items()
        assert seen["conversationId"] == cid
        assert seen["unreadCount"] == 0
        assert seen["lastReadMessageId"] == answer
        latest = send(boot, cid, "new", key="latest")["messageId"]
        first.sync()
        assert items() == [{"conversationId": cid, "unreadCount": 1, "lastReadMessageId": answer,
                            "preview": _preview(latest, "op", "new")}]
        boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="remove")
        first.sync()
        assert items() == []
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("fault", ["read", "project", "send", "rejected"])
def test_single_group_fault_does_not_expire_other_groups(golden_daemon, monkeypatch, fault):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, first_id = _setup(golden_daemon, monkeypatch)
    second_id = boot.create(["alpha"], key="other")["conversationId"]
    first, second, route, _ = _pair(boot, monkeypatch)
    clock = [100]
    monkeypatch.setattr(exchange, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    delayed = []
    monkeypatch.setattr(boot.app, "_log", lambda *args, **fields: delayed.append((args, fields)))
    try:
        for cid in (first_id, second_id):
            boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey=cid)
        first.sync()
        failed, healthy = first.local().groups()
        initial = first.sent[(failed, route.pin)]
        stale = second.current()[failed]
        originals = {cid: send(boot, cid, "original", key=cid + "-post")["messageId"] for cid in (failed, healthy)}
        answers = {cid: send(boot, cid, "reply", "alpha", key=cid + "-reply", replyTo=mid)["messageId"]
                   for cid, mid in originals.items()}
        target, attr = {
            "read": (first.local(), "read_status"),
            "project": (exchange, "_project"),
            "send": (first.channel, "send"),
            "rejected": (first.channel, "send"),
        }[fault]
        original = getattr(target, attr)

        def isolated(*args):
            cid = args[0] if fault == "read" else args[0].entries[0].conversation_id if fault == "project" else args[1]
            if cid != failed:
                return original(*args)
            if fault == "rejected":
                return False
            raise OSError("sensitive detail")

        with monkeypatch.context() as patch:
            patch.setattr(target, attr, isolated)
            for tick in (101, 125, 148):
                clock[0] = tick
                first.sync()
                assert first.sent[(failed, route.pin)] == initial
                assert second.current()[failed] == stale
            clock[0] = 160
            assert set(second.current()) == {healthy}
            assert [entry.entry_id for entry in second.current()[healthy][2].entries if not entry.system] == [
                originals[healthy], answers[healthy],
            ]
            warnings = [fields for args, fields in delayed if args[-1] == "group.sync_delayed"]
            assert warnings and all(set(row) == {"errorType"} and "sensitive detail" not in str(row) for row in warnings)
        first.sync()
        second.sync()
        assert set(second.current()) == {failed, healthy}
        for cid, (_, _, read) in second.current().items():
            question, reply = [entry for entry in read.entries if not entry.system]
            assert (question.entry_id, reply.entry_id, reply.reply_to.message_id) == (
                originals[cid], answers[cid], originals[cid],
            )
    finally:
        first.close()
        second.close()


def test_invalid_route_does_not_starve_verified_device_or_keep_stale_view(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    errors = []
    monkeypatch.setattr(boot.app, "_log", lambda *args, **fields: errors.append(fields.get("errorType")))
    second.app._log = boot.app._log
    try:
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="guest")
        route, = peer.routes_for(boot.app)
        malformed = replace(route, peer={})
        monkeypatch.setattr(seats, "routes_for", lambda app: iter([malformed, route]))
        first.sync()
        assert set(first.sent) == {(cid, route.pin)}
        assert cid in second.current()
        assert "KeyError" in errors

        def unavailable(route):
            raise OSError("device lookup failed")

        monkeypatch.setattr(second.channel.direct, "_current", unavailable)
        second.sync()
        assert "OSError" in errors
        assert not second.current()
    finally:
        first.close()
        second.close()
