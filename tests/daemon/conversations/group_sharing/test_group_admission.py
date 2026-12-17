"""Confirmed one-use admission policy, exercised only with isolated authority fixtures."""

from dataclasses import replace
from hashlib import sha256

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.app.application.messaging.inbox_surface.groups.remote import admission, exchange
from mobe.core.domain.messaging.interface import DeliveryLifecycle, InboxMessage, fold_group
from mobe.kernel import canonical_user_uri
from tests.daemon.conversations.group_sharing.test_remote_members import _routes, _setup
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def case(golden_daemon, monkeypatch):
    boot, root = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    route, = routes
    route.view.update(revision="c" * 64, tailnetRevision=3)
    for index, member in enumerate([route.local, route.peer]):
        member.update(uid="u.ou_" + str(index) * 32, masterPublic="m" + str(index), serverPublic="s" + str(index))
    read = requests.group_log(boot.app).read_status(root)
    sender = canonical_user_uri(route.peer["uid"])
    msg = InboxMessage(
        message_id="dm1", conversation_id="dm2", sender=sender, recipient=boot.address("alpha"),
        intent="request", origin_node="node-b", payload=b'{"message":"join release"}',
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )
    proof = admission.Receipt("dm1", "dm2", sender, "node-b", msg.recipient, root, "release",
                              sha256(msg.payload).hexdigest(), route.pin)

    def inspect(receipt=proof, original=msg, view=read, matches=(root,)):
        return admission.inspect_request(boot.app, receipt, original, view, matches=matches)

    def execute(grant, caller, *, view=read, now=10**14, receipt=proof, original=msg, matches=(root,)):
        return admission.execute(
            boot.app, {proof.request: grant}, caller, receipt, original, view, matches=matches, now=now,
        )

    return boot, read, inspect, routes, proof, msg, execute


def test_scoped_agent_add_projects_only_to_verified_seat(case):
    boot, read, inspect, routes, proof, _, execute = case
    pending = inspect()
    grant = pending.review(read.state.created_by, revoke=False, at=10**14)
    agent = boot.agent_id("alpha")
    done, entry = execute(grant, agent)
    assert done.phase == "consumed"
    assert entry.sender == read.state.created_by
    assert entry == grant.approved_entry
    assert entry.system.member.added_by == boot.agent_id("alpha")
    assert not entry.system.member.manager
    assert entry.from_line(entry.to_line()) == entry
    entries = (*read.entries, entry)
    after = replace(read, entries=entries, state=fold_group(entries))
    assert exchange._admitted(after, routes[0]) == {"user:guest": entry.entry_id}
    assert requests.group_log(boot.app).read_status(proof.root).entries == read.entries
    with pytest.raises(PermissionError):
        execute(done, agent, view=read, now=10**14+2)
    with pytest.raises(PermissionError):
        execute(grant, agent, view=after, now=10**14+2)
    with pytest.raises(PermissionError):
        execute(grant, agent, view=replace(after, state=read.state), now=10**14+3)


def test_manager_only_review_no_generic_agent_power(case):
    boot, read, inspect, _, _, _, execute = case
    pending = inspect()
    agent = boot.agent_id("alpha")
    with pytest.raises(PermissionError):
        pending.review(agent, revoke=False, at=10**14)
    with pytest.raises(PermissionError):
        execute(pending, agent, view=read, now=10**14)
    grant = pending.review(read.state.created_by, revoke=False, at=10**14)
    for caller in (read.state.created_by, "user:guest", boot.agent_id("beta")):
        with pytest.raises(PermissionError):
            execute(grant, caller, view=read, now=10**14)
    revoked = grant.review(read.state.created_by, revoke=True, at=10**14)
    with pytest.raises(PermissionError):
        execute(revoked, agent, view=read, now=10**14)
    with pytest.raises(PermissionError):
        revoked.review(read.state.created_by, revoke=False, at=10**14)


@pytest.mark.parametrize("field", ["request", "conversation", "applicant", "device", "recipient", "root",
                                    "title", "digest", "pin"])
def test_substituted_request_fields(case, field):
    _, _, inspect, _, proof, _, execute = case
    with pytest.raises(PermissionError):
        inspect(receipt=replace(proof, **{field: getattr(proof, field) + "-other"}))


def test_ambiguous_name_child_and_other_content(case):
    _, read, inspect, _, proof, msg, execute = case
    for matches in ((), (proof.root, "other")):
        with pytest.raises(PermissionError):
            inspect(matches=matches)
    for view in (replace(read, pending=True), replace(read, group_id=proof.root)):
        with pytest.raises(PermissionError):
            inspect(view=view)
    with pytest.raises(PermissionError):
        inspect(original=replace(msg, payload=b"join another group"))


@pytest.mark.parametrize("change", ["revoked", "other_space", "key", "authority", "ambiguous", "rejoin"])
def test_recheck_before_execution(case, change):
    _, read, inspect, routes, _, _, execute = case
    pending = inspect()
    grant = pending.review(pending.manager, revoke=False, at=10**14)
    route, = routes
    if change == "revoked":
        routes.clear()
    elif change == "other_space":
        route.view.update(spaceId="new")
    elif change == "key":
        route.peer.update(masterPublic="changed")
    elif change == "authority":
        route.view.update(authorityDeviceId="elsewhere")
    elif change == "ambiguous":
        routes.append(route)
    elif change == "rejoin":
        route.peer.update(addedAt="later")
    with pytest.raises(PermissionError):
        execute(grant, grant.receptionist, view=read, now=10**14+2)


@pytest.mark.parametrize("delta", [-1, 60_000, 120_000])
def test_only_live_grants(case, delta):
    _, _, inspect, _, _, _, execute = case
    pending = inspect()
    grant = pending.review(pending.manager, revoke=False, at=10**14)
    with pytest.raises(PermissionError):
        execute(grant, grant.receptionist, now=10**14 + delta)


def test_substitution_or_stale_snapshot_cannot_authorize(case):
    _, read, inspect, _, proof, msg, execute = case
    pending = inspect()
    grant = pending.review(pending.manager, revoke=False, at=10**14)
    actor = grant.receptionist
    fake = replace(grant.approved_entry, sender=actor)
    with pytest.raises(PermissionError):
        execute(replace(grant, approved_entry=fake), actor)
    with pytest.raises(PermissionError):
        execute(grant, actor, receipt=replace(proof, request="replay"))
    with pytest.raises(PermissionError):
        execute(grant, actor, original=replace(msg, sender="user:someone_else"))
    with pytest.raises(PermissionError):
        execute(grant, actor, matches=(proof.root, "shadow"))
    other = replace(read.entries[-1], entry_id="unseen")
    with pytest.raises(PermissionError):
        execute(grant, actor, view=replace(read, entries=(*read.entries, other)))
    with pytest.raises(PermissionError):
        execute(replace(grant, join="previous"), actor)


def test_only_verified_peer_can_supply_application(golden_daemon, monkeypatch):
    from tests.daemon.conversations.group_sharing.test_group_peer import _pair

    boot, root = _setup(golden_daemon, monkeypatch)
    first, second, guest, bus = _pair(boot, monkeypatch)
    guest.local.update(uid="u.ou_" + "3" * 32)
    guest.peer.update(uid="u.ou_" + "4" * 32)
    agent = boot.agent_id("alpha")
    original = InboxMessage(
        message_id="ask", conversation_id="direct", sender=canonical_user_uri(guest.local["uid"]),
        recipient=boot.address("alpha"), intent="request", origin_node="node-b", payload=b"please join release",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )
    fields = dict(request="ask", conversation="direct", recipient=original.recipient, title="release",
                  digest=sha256(original.payload).hexdigest())
    log = requests.group_log(boot.app)
    pending = {}

    def accept(route, cid, action, data):
        if action != "application" or cid != root:
            return False
        try:
            proof = admission.peer_receipt(route, cid, data)
            decision = admission.inspect_request(boot.app, proof, original, log.read_status(cid), matches=(root,))
        except PermissionError:
            return False
        return pending.setdefault(proof.request, decision) == decision

    first.channel.receive = accept
    try:
        assert not second.channel.send(guest, root, "application", {**fields, "applicant": "user:guest"})
        assert not second.channel.send(guest, root, "application", {**fields, "device": guest.local["deviceId"]})
        assert not second.channel.send(guest, root, "application", {**fields, "digest": "0" * 64})
        assert not pending
        assert second.channel.send(guest, root, "application", fields)
        assert second.channel.send(guest, root, "application", fields)
        assert list(pending) == ["ask"]
        before = log.read_status(root)
        assert not before.state.member("user:guest")
        at = requests._stamp(before.entries)
        pending["ask"] = pending["ask"].review(before.state.created_by, revoke=False, at=at)
        assert not second.channel.send(guest, root, "application", fields)
        proof = pending["ask"].receipt
        consumed, entry = admission.execute(
            boot.app, pending, agent, proof, original, before, matches=(root,), now=at,
        )
        saved = requests._write_read(log, root, [entry])
        pending["ask"] = consumed
        assert saved.state.member("user:guest").added_by == agent
        assert not second.channel.send(guest, root, "application", fields)
        first.sync()
        remote = second.current()[root][2]
        assert not remote.state.member("user:guest").manager
        assert dict(remote.state.join_ids)["user:guest"] == entry.entry_id
        assert all(b"please join release" not in frame for frame in bus.frames)
    finally:
        first.close()
        second.close()


def test_approval_loses_authority_when_space_owner_changes(case, monkeypatch):
    from tests.daemon.conversations.group_sharing.test_remote_members import _change_space_owner

    boot, read, inspect, routes, _, _, execute = case
    pending = inspect()
    grant = pending.review(pending.manager, revoke=False, at=10**14)
    _change_space_owner(boot, monkeypatch, routes[0])
    with pytest.raises(PermissionError):
        execute(grant, grant.receptionist, now=10**14)
    assert not read.state.member(grant.target)


def test_application_cannot_convert_root_created_elsewhere(case):
    _, read, inspect, _, _, _, _ = case
    created, *rest = read.entries
    view = replace(read, entries=(replace(created, writer="other-node"), *rest))
    with pytest.raises(PermissionError):
        inspect(view=view)
