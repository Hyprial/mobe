"""Exercise the group endpoint over the direct sidecar test port, with two independent roots."""

import json

from mobe.core.app.actor_custody import ActorHostCustody
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups import group_read_state, requests
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.conversations.groups import GroupIndex, GroupLog
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.kernel import SUMMARY_MAX_BYTES, DaemonRequestError
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, ADDRESS, BOT, _routes, _setup
from tests.daemon.transport.inbox.test_direct_peer import Box, Bus
from tests.support.actor_hosts import module_actor_host_registry
from tests.support.golden.app import golden_daemon as golden_daemon

NO_HOMES = SimpleNamespace(read_fs=lambda: None, read_spaces=lambda fs: (), group_index=GroupIndex())

REFUSED_SUMMARIES = {
    "over-limit": "x" * (SUMMARY_MAX_BYTES + 1),
    "unpaired": "\ud83d",
}


def _inbox_actor(app) -> str:
    snapshot = app._inbox._coordinator._cell.snapshot()
    return f"{snapshot.generation}/{snapshot.state.value}/{snapshot.failures_in_window}"


def _pair(boot, patch, guest=None, routes=None):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats

    if routes is None:
        routes, _ = _routes(boot, patch)
    route = routes[0]
    for row in (route.local, route.peer):
        row.update(masterPublic="k-" + row["deviceId"], serverPublic="s-" + row["deviceId"])
    route.view.update(tailnetRevision=1, revision="a" * 64)
    box, bus = Box(), Bus()
    patch.setattr(boot.app, "_device_keys", box)
    if guest is None:
        guest = SimpleNamespace(owner="guest", node_id="node-b", _device_keys=box,
                                agents=SimpleNamespace(get=lambda key: None))
    else:
        patch.setattr(guest, "_device_keys", box, raising=False)
    other = replace(route, local=route.peer, peer=route.local)

    def lookup(app, *, required_org=None, space_id=None):
        return [item for item in (routes if app is boot.app else [other])
                if (required_org is None or item.org == required_org)
                and (space_id is None or item.view["spaceId"] == space_id)]

    patch.setattr(seats, "routes_for", lookup)
    patch.setattr(peer, "routes_for", lookup)
    directory = next(space for space in boot.fs.spaces() if space.space_id == route.view["spaceId"])
    guest._require_orgfs_runtime = lambda: SimpleNamespace(facade=SimpleNamespace(spaces=lambda: [directory]))
    owner_log = requests.group_log(boot.app)

    def local():
        return GroupLog(placement=NO_HOMES)

    first = exchange.GroupExchange(peer.DirectMessages(boot.app, bus, KeySpace()), lambda: owner_log)
    second = exchange.GroupExchange(peer.DirectMessages(guest, bus, KeySpace()), local)
    if guest is not None:
        guest._direct_messages = SimpleNamespace(groups=second, close=second.close)
    return first, second, other, bus


def test_authenticated_group_projection_and_return_post(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest = golden_daemon(id_form=True, user_agent=True, node="node-b").app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    first, second, route, bus = _pair(boot, monkeypatch, guest, routes)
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
    entry = _message(second.app, read, group_id=cid,
                     entry_id="message-one", author="user:guest", sender="user:guest",
                     text="number two items", summary="两项更新 ✅", reply_to=None, mentions=(alpha,))
    joins = dict(read.state.join_ids)
    assert entry.sender_join == joins[entry.sender] and entry.mention_joins == (joins[alpha],)
    bound = entry.to_line()
    entry = replace(entry, sender_join=None, mention_joins=())
    payload = dict(entry=entry.to_line(), join=joins[entry.sender], mentions=[joins[alpha]])
    assert not second.channel.send(route, cid, "post", {**payload, "entry": bound})
    assert not second.channel.send(route, cid, "post", {**payload, "join": "stale"})
    assert not second.channel.send(route, cid, "post", {**payload, "mentions": ["old"]})
    forged = replace(entry, sender=read.state.created_by)
    assert not second.channel.send(route, cid, "post", {**payload, "entry": forged.to_line()})
    other = json.dumps({**json.loads(entry.to_line()), "entryId": "message-one\ud83d"})
    assert not second.channel.send(route, cid, "post", {**payload, "entry": other})
    assert second.channel.send(route, cid, "post", payload)
    assert second.channel.send(route, cid, "post", payload)
    assert all(b"number two items" not in frame for frame in bus.frames)
    first.sync()
    updated = second.current()[cid][2]
    assert [(row.body, row.summary) for row in updated.entries if not row.system] == [(entry.body, entry.summary)]
    assert exchange._admitted(updated, route, receiving=True)[BOT] == joins[BOT]
    boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="leave")
    assert not second.channel.send(route, cid, "post", payload)
    first.close()


@pytest.mark.parametrize("refused", sorted(REFUSED_SUMMARIES))
def test_receipt_keeps_valid_posts_when_others_are_refused(golden_daemon, monkeypatch, refused):
    """Eight posts refused on receipt alternate with nine accepted ones; each accepted post reaches the inbox once."""
    from mobe.core.app.application.messaging.inbox_surface.groups.delivery import deliver_recent
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest = golden_daemon(id_form=True, user_agent=True, node="node-b").app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    first, second, route, _bus = _pair(boot, monkeypatch, guest, routes)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    first.sync()
    read = second.current()[cid][2]
    alpha = boot.agent_id("alpha")
    joins = dict(read.state.join_ids)
    actor_before = _inbox_actor(boot.app)
    accepted, refused_posts = [], []

    def post(index, summary):
        entry = _message(second.app, read, group_id=cid,
                         entry_id=f"receipt-{index}", author="user:guest",
                         sender="user:guest", text=f"note {index}", summary=summary, reply_to=None,
                         mentions=(alpha,))
        entry = replace(entry, sender_join=None, mention_joins=())
        return second.channel.send(route, cid, "post", {
            "entry": entry.to_line(), "join": joins["user:guest"], "mentions": [joins[alpha]],
        })

    for index in range(17):
        if index % 2:
            refused_posts.append(not post(index, REFUSED_SUMMARIES[refused]))
        else:
            accepted.append(f"receipt-{index}")
            assert post(index, "更新 ✅")
        assert _inbox_actor(boot.app) == actor_before

    uri = str(boot.app.agents.get(alpha).uri)

    def delivered():
        rows = boot.app._inbox.pending_messages(uri)
        return sorted((json.loads(row.payload)["groupMessageId"], row.message_id) for row in rows)

    received = delivered()
    assert len(refused_posts) == 8 and all(refused_posts)
    assert [entry for entry, _row in received] == sorted(accepted) and len(accepted) == 9
    assert len({row for _entry, row in received}) == 9
    assert {row.summary for row in boot.app._inbox.pending_messages(uri)} == {"更新 ✅"}
    deliver_recent(boot.app)
    deliver_recent(boot.app)
    assert delivered() == received
    assert _inbox_actor(boot.app) == actor_before == "1/running/0"
    first.close()


def test_group_request_checks_only_its_space_and_rechecks_the_current_route(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, _ = _pair(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    lookup = peer.routes_for
    reads = []
    removed = False

    def scoped(app, *, space_id=None, **kwargs):
        if app is second.channel.app:
            reads.append(space_id)
            if space_id is None:
                raise TimeoutError("unrelated organization")
            if removed:
                return []
        return lookup(app, space_id=space_id, **kwargs)

    monkeypatch.setattr(peer, "routes_for", scoped)
    try:
        first.sync()
        assert cid in second.current()
        assert len(reads) >= 3
        assert set(reads) == {route.view["spaceId"]}
        removed = True
        second.sync()
        assert cid not in second.current()
        assert not first.channel.send(lookup(boot.app)[0], cid, "withdraw", [])
    finally:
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


AWAY = "a." + "s" * 26
AWAY_ADDRESS = "agent:guest:node-c:" + AWAY


def _group_with_agent_on_other_device(golden_daemon, monkeypatch):
    """The guest reads on node-b; the group also lists the guest's agent on node-c."""
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, targets = _routes(boot, monkeypatch)
    routes.append(replace(routes[0], peer={**routes[0].peer, "deviceId": "node-c"}))
    targets.append(dict(agentId=AWAY, targetUri=AWAY_ADDRESS, displayName="Away", orgs=["support"], deliverable=True))
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    boot.call(ADD, conversationId=cid, member="org/support/" + AWAY_ADDRESS, idempotencyKey="away")
    send(boot, cid, "hello", key="hello")
    routes.pop()
    return boot, cid, _pair(boot, monkeypatch, routes=routes)


def test_a_device_opens_a_group_with_an_agent_on_the_owners_other_device(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.history import group_history
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message, append_message

    boot, cid, (first, second, _route, _bus) = _group_with_agent_on_other_device(golden_daemon, monkeypatch)
    log = requests.group_log(boot.app)
    spoken = _message(boot.app, log.read_status(cid), group_id=cid, entry_id="from-away", author=AWAY,
                      sender=AWAY_ADDRESS, text="done on the other device", summary="done", reply_to=None, mentions=())
    append_message(boot.app, log, spoken)

    first.sync()

    assert cid in second.current()
    read = second.current()[cid][2]
    assert read.state.member(AWAY).address == AWAY_ADDRESS
    assert [reader for reader, _ in read.projected_joins] == ["user:guest"]
    guest = second.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(
        author="user:guest",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    ))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")
    page = group_history(guest, "conversations.history", {"conversationId": cid, "mode": "tail"}, "ipc")
    shown = [(row["from"], row["message"]) for row in page["entries"] if row["messageClass"] == "interaction"]
    assert shown == [(read.state.created_by, "hello"), (AWAY, "done on the other device")]
    assert page["memberNames"][AWAY] == "Away"
    first.close()
    second.close()


def test_another_account_may_use_the_same_device_name(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid, (first, second, route, _bus) = _group_with_agent_on_other_device(golden_daemon, monkeypatch)
    lines = exchange._project(requests.group_log(boot.app).read_status(cid),
                              replace(route, local=route.peer, peer=route.local))
    lines = [line.replace("agent:guest:node-c:", "agent:stranger:node-b:") for line in lines]

    assert second.receive(route, cid, "snapshot", lines)
    assert second.current()[cid][2].state.member(AWAY).address == "agent:stranger:node-b:" + AWAY
    first.close()
    second.close()


@pytest.mark.parametrize("case", ["unadmitted-here", "local-id-other-device", "local-id-other-account", "old-seat"])
def test_a_snapshot_is_refused_for_one_unverified_member(golden_daemon, monkeypatch, case):
    """Each refused snapshot differs in one fact from a snapshot that the same device accepts."""
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid, (first, second, route, _bus) = _group_with_agent_on_other_device(golden_daemon, monkeypatch)
    owner_read = requests.group_log(boot.app).read_status(cid)
    owner_route = replace(route, local=route.peer, peer=route.local)
    lines = exchange._project(owner_read, owner_route)
    address = {"unadmitted-here": "agent:guest:node-b:", "local-id-other-account": "agent:stranger:node-c:"}.get(
        case, "agent:guest:node-c:")
    lines = [line.replace("agent:guest:node-c:", address) for line in lines]
    assert any(address + AWAY in line for line in lines)
    assert second.receive(route, cid, "snapshot", lines)

    if case == "unadmitted-here":
        grant = next(entry.system.seat for entry in owner_read.entries if entry.system and entry.system.seat)
        lines = [line.replace(grant, "0" * 64) if AWAY in line else line for line in lines]
    elif case == "old-seat":
        old = {**route.local, "addedAt": "0"}
        route = replace(route, local=old)
        assert exchange._project(owner_read, replace(owner_route, peer=old)) is None
    else:
        second.app.agents = SimpleNamespace(get=lambda key: object() if key == AWAY else None)
    second.views.clear()

    assert not second.receive(route, cid, "snapshot", lines)
    assert cid not in second.current()
    first.close()
    second.close()


def test_posts_made_while_a_device_has_no_route_arrive_when_the_route_is_back(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    lookup, routed = peer.routes_for, [True]

    def current(app, **kwargs):
        return lookup(app, **kwargs) if routed[0] else []

    monkeypatch.setattr(peer, "routes_for", current)
    monkeypatch.setattr(seats, "routes_for", current)

    def texts():
        return [row.body.decode() for row in second.current()[cid][2].entries if not row.system]

    try:
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
        send(boot, cid, "before", key="before")
        first.sync()
        assert texts() == ["before"]
        routed[0] = False
        send(boot, cid, "meanwhile", key="meanwhile")
        first.sync()
        second.sync()
        assert cid not in second.current()
        routed[0] = True
        first.sync()
        assert texts() == ["before", "meanwhile"]
    finally:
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
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author="user:guest", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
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


@pytest.mark.parametrize("surface", ["history", "list", "unread", "mark", "block", "quote", "send"])
def test_rejoining_reader_does_not_inherit_same_device_history(golden_daemon, monkeypatch, surface):
    from mobe.core.app.application.messaging.inbox_surface.blocks.policy import load_member_block
    from mobe.core.app.application.messaging.inbox_surface.groups.heads import group_heads
    from mobe.core.app.application.messaging.inbox_surface.groups.history import group_history
    from mobe.kernel import DaemonRequestError

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    reader = "user:guest"
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author=reader, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject=reader)

    def history():
        page = group_history(guest, "conversations.history", {"conversationId": cid, "mode": "tail"}, "ipc")
        return [row for row in page["entries"] if row["messageClass"] == "interaction"]

    try:
        boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
        boot.call(ADD, conversationId=cid, member="org/support/" + reader, idempotencyKey="add")
        seen = send(boot, cid, "first term", key="old")["messageId"]
        first.sync()
        group_read_state(guest, MARK, {"conversationId": cid, "throughMessageId": seen}, "ipc")
        boot.call("conversations.members.remove", conversationId=cid, memberId=reader, idempotencyKey="left")
        boot.advance()
        hidden = send(boot, cid, "between terms", key="hidden")["messageId"]
        first.sync()
        with pytest.raises(DaemonRequestError) as refused:
            history()
        assert refused.value.code == "CONVERSATION_NOT_MEMBER"
        boot.advance()
        boot.call(ADD, conversationId=cid, member="org/support/" + reader, idempotencyKey="new")
        first.sync()
        assert any(e.entry_id == hidden for e in second.current()[cid][2].entries)
        if surface == "history":
            assert history() == []
        elif surface == "list":
            (head,), available = group_heads(guest, reader)
            assert available and head.messages == 0 and head.last_message_id is None
        elif surface == "unread":
            [item] = group_read_state(guest, UNREAD, {"conversationIds": [cid]}, "ipc")["items"]
            assert item == {"conversationId": cid, "unreadCount": 0, "lastReadMessageId": None, "preview": None}
        elif surface == "send":
            from mobe.core.app.application.messaging.inbox_surface.groups.messages import send_to_group

            params = {"conversationId": cid, "message": "cannot quote", "replyTo": hidden}
            with pytest.raises(DaemonRequestError) as refused:
                send_to_group(guest, params, sender=reader, summary="summary", block={})
            assert refused.value.code == "INVALID_ARGUMENT"
        elif surface == "mark":
            with pytest.raises(DaemonRequestError) as refused:
                group_read_state(guest, MARK, {"conversationId": cid, "throughMessageId": hidden}, "ipc")
            assert refused.value.code == "MESSAGE_NOT_IN_CONVERSATION"
        elif surface == "block":
            with pytest.raises(DaemonRequestError) as refused:
                load_member_block(guest, cid, hidden, caller_subject=reader, caller_id=reader)
            assert refused.value.code == "BLOCK_NOT_FOUND"
        else:
            latest = send(boot, cid, "current", "alpha", key="current", replyTo=hidden)["messageId"]
            first.sync()
            rows = history()
            assert rows[-1]["replyTo"]["excerpt"] == ""
            assert rows[-1]["replyTo"]["messageId"] == hidden
            assert [row["messageId"] for row in rows] == [latest]
            assert requests.read_for_member(guest, cid, BOT).entries[-1].reply_to.excerpt == "between terms"
            assert requests.read_for_member(boot.app, cid, boot.agent_id("alpha")).entries[-1].reply_to.excerpt
    finally:
        first.close()
        second.close()


def test_projected_mention_clips_earlier_quote_for_agent_on_arrival_and_recovery(golden_daemon, monkeypatch):
    import json

    from mobe.core.app.application.messaging.inbox_surface.groups.delivery import deliver_recent

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author="user:guest", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, actor="bot") if key == BOT else None
    delivered = []
    guest._local_delivery = SimpleNamespace(deliver=lambda row: delivered.append(json.loads(row.payload)) or True)
    guest._wake_dormant_agent = lambda *args, **kwargs: None
    try:
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="user")
        early = send(boot, cid, "before agent", key="early")["messageId"]
        boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
        later = send(boot, cid, "later", key="later")["messageId"]
        for key, referenced in (("first", early), ("second", later)):
            send(boot, cid, key, key=key, replyTo=referenced, mentions=[BOT])
        first.sync()
        assert len(delivered) == 2
        assert deliver_recent(guest) == 2
        for hidden, visible in (delivered[:2], delivered[2:]):
            assert hidden["replyTo"]["messageId"] == early
            assert hidden["replyTo"]["excerpt"] == ""
            assert visible["replyTo"]["excerpt"] == "later"
        assert requests.read_for_member(guest, cid, "user:guest").entries[-2].reply_to.excerpt == "before agent"
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("method", ["send", "reply"])
def test_projection_limits_immediate_local_delivery_after_authority_confirms(golden_daemon, monkeypatch, method):
    import json

    from mobe.core.app.application.messaging.inbox_surface.groups.messages import reply_in_group, send_to_group

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    reader = "user:guest"
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author=reader, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, actor="bot") if key == BOT else None
    delivered = []
    guest._local_delivery = SimpleNamespace(deliver=lambda row: delivered.append(json.loads(row.payload)) or True)
    guest._wake_dormant_agent = lambda *args, **kwargs: None
    try:
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="user")
        earlier = send(boot, cid, "before agent", key="before")["messageId"]
        boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
        first.sync()
        if method == "send":
            params = {"conversationId": cid, "message": "answer", "replyTo": earlier, "mentions": [BOT]}
            send_to_group(guest, params, sender=reader, summary="answer", block={})
        else:
            original = SimpleNamespace(conversation_id=cid, message_id="question",
                                       payload=json.dumps({"groupMessageId": earlier}))
            reply_in_group(guest, sender=reader, row=original, text="answer", summary="answer",
                           pending=True, mentions=[BOT], no_mention=True)
        [arrival] = delivered
        assert arrival["message"] == "answer"
        assert arrival["replyTo"]["messageId"] == earlier
        assert arrival["replyTo"]["excerpt"] == ""
        first.sync()
        assert all(not row["replyTo"]["excerpt"] for row in delivered)
        assert requests.read_for_member(guest, cid, reader).entries[-1].reply_to.excerpt == "before agent"
    finally:
        first.close()
        second.close()


def test_projected_history_uses_current_roster_and_visible_participants(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.history import group_history

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author="user:guest", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")
    try:
        alpha = boot.agent_id("alpha")
        boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="bot")
        boot.call("conversations.members.remove", conversationId=cid, memberId=alpha, idempotencyKey="left")
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="user")
        first.sync()
        page = group_history(guest, "conversations.history", {"conversationId": cid, "mode": "tail"}, "ipc")
        assert alpha not in page["memberNames"]
        assert page["memberNames"][BOT] == "Pat"
        assert all(entry["system"]["memberId"] == "user:guest" for entry in page["entries"])
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("fault", ["none", "receipt-lost", "post-lost", "query-raises", "owner-undecidable", "no-route"])
def test_remote_post_outcome_distinguishes_missing_receipt_from_no_route(
    golden_daemon, monkeypatch, fault
):
    from mobe.core.app.application.messaging.inbox_surface.groups import messages

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest_daemon = golden_daemon(id_form=True, user_agent=True, node="node-b")
    guest_app = guest_daemon.app
    guest_app.owner = "guest"
    guest_app.agents = SimpleNamespace(get=lambda key: None)
    guest_app._conversation_placement = boot.app._conversation_placement
    monkeypatch.setattr(guest_app, "_bound_inbox_uid", lambda: "guest")
    first, second, route, _ = _pair(boot, monkeypatch, guest_app, routes)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    first.sync()
    assert cid in second.current()
    fs = boot.fs.inner
    factory = fs._store_factory
    fired, owner_error = [], []
    key = "remote-post-key-0123456789"

    def post():
        return guest_app.handle(
            "message.send",
            {
                "from": "user:guest",
                "conversationId": cid,
                "message": "posted remotely",
                "summary": "test",
                "idempotencyKey": key,
            },
            _trusted_message_origin="ipc",
        )

    try:
        if fault == "none":
            result = post()
            assert result["messageId"]
        elif fault in ("receipt-lost", "post-lost", "query-raises"):
            real = second.channel.direct.session.query

            class TransportFault(Exception):
                pass

            def lost(*args, **kwargs):
                if fault == "post-lost":
                    fired.append("post")
                    return iter(())
                for _reply in real(*args, **kwargs):
                    fired.append("receipt")
                if fault == "query-raises":
                    raise TransportFault
                return iter(())

            with monkeypatch.context() as fault_patch:
                fault_patch.setattr(second.channel.direct.session, "query", lost)
                with pytest.raises(DaemonRequestError) as raised:
                    post()
            assert (raised.value.code, raised.value.data) == (
                "SUBMIT_OUTCOME_UNKNOWN", {"commitState": "unknown"}
            )
            assert fired
            if fault == "receipt-lost":
                first.sync()
            result = post()
            assert result["deliveries"] == [{
                "target": cid,
                "messageId": result["messageId"],
                "conversationId": cid,
                "accepted": True,
                "queued": False,
                **({"duplicate": True} if fault == "receipt-lost" else {}),
            }]
            entries = requests.group_log(boot.app, local_only=True).read_status(cid).entries
            assert [row.entry_id for row in entries if not row.system] == [result["messageId"]]
        elif fault == "owner-undecidable":
            append = messages.append_message

            def recording(*args, **kwargs):
                try:
                    return append(*args, **kwargs)
                except Exception as error:
                    owner_error.append((getattr(error, "code", type(error).__name__), getattr(error, "data", None)))
                    raise

            def refuse(space, create):
                fired.append("reopen")
                raise OSError("disk gone")

            spaces = {row.space_id for row in fs.spaces()}
            with monkeypatch.context() as fault_patch:
                fault_patch.setattr(messages, "append_message", recording)
                fault_patch.setattr(fs, "_store_factory", refuse)
                for space in spaces:
                    fs._registry(space).store.fail_next("commit.after")
                with pytest.raises(DaemonRequestError) as raised:
                    post()
            assert (raised.value.code, raised.value.data) == (
                "SUBMIT_OUTCOME_UNKNOWN", {"commitState": "unknown"}
            )
            assert fired and owner_error
        else:
            with monkeypatch.context() as fault_patch:
                fault_patch.setattr(second.channel.direct, "_current", lambda current: False)
                with pytest.raises(DaemonRequestError) as raised:
                    post()
            assert (raised.value.code, raised.value.data) == ("DAEMON_UNAVAILABLE", None)
            entries = requests.group_log(boot.app, local_only=True).read_status(cid).entries
            assert all(row.system for row in entries)
    finally:
        fs._store_factory = factory
        first.close()


@pytest.mark.parametrize("method", ["message.send", "message.reply"])
def test_remote_post_size_limit(golden_daemon, monkeypatch, method):
    import json

    from mobe.core.app.application.messaging.inbox_surface.groups.remote import channel
    from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest = golden_daemon(id_form=True, user_agent=True, node="node-b").app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    guest._conversation_placement = boot.app._conversation_placement
    monkeypatch.setattr(guest, "_bound_inbox_uid", lambda: "guest")
    first, second, _, bus = _pair(boot, monkeypatch, guest, routes)
    reader = "user:guest"
    sizes = []

    def measure(payload, **options):
        serialized = json.dumps(payload, **options)
        if payload[3] == "post":
            sizes.append(len(serialized.encode()))
        return serialized

    def pending_ids():
        return {row.message_id for row in guest._inbox.pending_messages(reader)}

    def target(key):
        if method == "message.send":
            return {"conversationId": cid, "idempotencyKey": key}
        row = InboxMessage(
            message_id=key, conversation_id=cid, sender="user:op", recipient=reader,
            payload=json.dumps({"groupMessageId": seed, "message": "seed"}).encode(),
            intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            idempotency_key=key, created_at_ms=1_800_000_000_500, summary="seed",
        )
        assert guest._inbox.receive(row).accepted
        return {"messageId": key}

    def post(params, size, summary):
        return guest.handle(method, {**params, "from": reader, "message": "x" * size,
                                     "summary": summary}, _trusted_message_origin="ipc")

    try:
        assert boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")["ok"]
        seed = send(boot, cid, "seed", key="seed")["messageId"]
        first.sync()
        assert cid in second.current()
        monkeypatch.setattr(channel, "json", SimpleNamespace(dumps=measure, loads=json.loads))
        assert post(target("sample"), 3, "test")["ok"]
        sample_size = sizes[0]
        assert sizes == [sample_size] * 2
        extra_quartets, summary_padding = divmod(channel.MAX_BYTES - sample_size, 4)
        body_bytes = (extra_quartets + 1) * 3
        summary = "test" + "x" * summary_padding
        params = target("boundary")
        frames = len(bus.frames)

        with pytest.raises(DaemonRequestError) as raised:
            post(params, body_bytes, summary + "x")
        assert sizes[-1] == 700_001
        assert first.channel.send(routes[0], cid, "snapshot", ["x" * 700_000]) is False
        assert len(bus.frames) == frames
        if method == "message.reply":
            assert "boundary" in pending_ids()

        result = post(params, body_bytes - 1, summary)
        assert result["ok"]
        assert sizes == [sample_size] * 2 + [700_001] + [700_000] * 2
        assert len(bus.frames) == frames + 1
        if method == "message.reply":
            assert result["acknowledged"]
            assert "boundary" not in pending_ids()
        message_id = result.get("replyMessageId", result["messageId"])
        entries = requests.group_log(boot.app, local_only=True).read_status(cid).entries
        assert [row.body for row in entries if row.entry_id == message_id] == [b"x" * (body_bytes - 1)]
        assert (raised.value.code, str(raised.value)) == (
            "INVALID_ARGUMENT", "the message is too long for the remote group; shorten it",
        )
    finally:
        first.close()


def _replace_text(value, field, text):
    """Replace the first *field* found in a decoded record; whether there was one."""
    if isinstance(value, dict):
        if isinstance(value.get(field), str):
            value[field] = text
            return True
        value = list(value.values())
    return isinstance(value, list) and any(_replace_text(item, field, text) for item in value)


@pytest.mark.parametrize("field", ["title", "displayName", "addedBy", "entryId", "summary", "excerpt"])
def test_member_reads_a_group_whose_snapshot_has_replaced_text(field, golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups import history
    from mobe.core.app.application.messaging.inbox_surface.groups.requests import get_group, within_group

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    guest = golden_daemon(id_form=True, user_agent=True, node="node-b").app
    guest.owner = "guest"
    guest.agents = SimpleNamespace(get=lambda key: None)
    first, second, route, _bus = _pair(boot, monkeypatch, guest, routes)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    original = send(boot, cid, "one line", key="one")["messageId"]
    send(boot, cid, "second line", key="two", replyTo=original)
    first.sync()
    lines = [entry.to_line() for entry in second.current()[cid][2].entries]
    records = [json.loads(line) for line in lines]
    chosen = [record for record in records if field != "entryId" or "body" in record]
    assert any(_replace_text(record, field, "before \ud83d after") for record in chosen)
    owner_route = replace(route, local=route.peer, peer=route.local)

    assert first.channel.send(owner_route, cid, "snapshot", [json.dumps(record) + "\n" for record in records])

    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(
        author="user:guest",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    ))
    guest._direct_messages = SimpleNamespace(groups=second, close=lambda: None)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")
    answers = [
        history.group_history(guest, "conversations.history", {"conversationId": cid, "mode": "tail"}, "ipc"),
        get_group(guest, {"conversationId": cid}, trusted_origin="ipc"),
        within_group(guest, {"groupId": cid}, method="conversations.group.list", trusted_origin="ipc"),
    ]
    for answer in answers:
        assert answer["ok"]
        json.dumps(answer, ensure_ascii=False).encode("utf-8")
    received = [entry for entry in second.current()[cid][2].entries if not entry.system]
    assert [entry.body for entry in received] == [b"one line", b"second line"]
    shown = {
        "title": second.current()[cid][2].state.title, "entryId": received[0].entry_id,
        "excerpt": received[1].reply_to.excerpt,
    }
    if field in shown:
        assert shown[field] == "before \\ud83d after"
    assert (received[0].summary == "") is (field == "summary")
    assert _inbox_actor(guest) == "1/running/0"
    first.close()
    second.close()


@pytest.mark.parametrize("place", [None, "cid", "action", "data", "key"])
def test_group_channel_checks_received_text(place, golden_daemon, monkeypatch):
    from uuid import uuid4

    from mobe.core.app.application.messaging.inbox_surface.groups.remote import channel

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    text = "\ud83d"
    data = {"mentions": [text if place == "data" else "one"], text if place == "key" else "join": "two"}
    body = json.dumps([channel.PROTOCOL, channel.time.time_ns() // 1000000, cid + text * (place == "cid"),
                       "post" + text * (place == "action"), data]).encode()
    signed = channel._binding(route, cid, str(uuid4()), body, incoming=False)
    sealed = second.channel.direct._seal(route, "body", signed, body)
    seen = []
    first.channel.receive = lambda *args: seen.append(args) or True

    receipts = bus.query(first.channel.key(route.peer["deviceId"]), sealed)

    assert (len(seen), len(receipts)) == ((1, 1) if place is None else (0, 0))
    first.close()
    second.close()


def test_snapshot_keeps_every_entry_with_replaced_identifiers(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, route, _bus = _pair(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
    for number in range(4):
        send(boot, cid, f"line {number}", key=f"line-{number}")
    first.sync()
    records = [json.loads(entry.to_line()) for entry in second.current()[cid][2].entries]
    messages = [record for record in records if "body" in record]
    messages[0]["entryId"], messages[1]["entryId"] = "a\ud800", "a\ud801"
    owner_route = replace(route, local=route.peer, peer=route.local)

    for _ in range(2):
        assert first.channel.send(owner_route, cid, "snapshot", [json.dumps(record) + "\n" for record in records])
        received = [entry for entry in second.current()[cid][2].entries if not entry.system]
        assert [entry.body for entry in received] == [f"line {number}".encode() for number in range(4)]
        assert [entry.entry_id for entry in received[:2]] == ["a\\ud800", "a\\ud801"]
    first.close()
    second.close()
