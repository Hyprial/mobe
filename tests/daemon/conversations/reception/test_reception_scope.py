"""The opt-in is a creator-owned, versioned setting on an existing group, never a member event."""

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats
from mobe.kernel import DaemonRequestError, canonical_user_uri
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.daemon.conversations.group_sharing.test_remote_members import ADD
from tests.support.golden.app import golden_daemon as golden_daemon


def test_creator_management_is_off_by_default_and_agent_cannot_self_assign(service):
    s = service
    method = "conversations.admission"
    query = dict(action="reception", conversationId=s.root)
    result = s.boot.call(method, **query)
    assert result["reception"] == {"version": "off", "org": None, "recipient": None}
    params = dict(action="setReception", conversationId=s.root, org=s.route.org,
                  recipient=s.params["recipient"], receptionVersion="off")
    assert s.boot.refused(method, "alpha", **params).code == "CALLER_NOT_AUTHORIZED"
    assert s.boot.call(method, **query) == result


@pytest.fixture
def reception(service, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import scope

    s = service
    app, log = s.boot.app, s.first.local()
    manager = canonical_user_uri(app.owner)
    route, = seats.routes_for(app)
    address = s.params["recipient"]
    live = {address: "session-1"}
    monkeypatch.setattr(scope, "online", lambda app, agent: live.get(agent))
    targets = [dict(agentId=s.boot.agent_id("alpha"), targetKind="agent", actor=address,
                    targetUri=address, deliverable=True, orgs=[route.org])]
    directory = dict(targets=targets, orgDirectoryStatus={route.org: "ok"})
    monkeypatch.setattr(app, "_published_chat_directory", lambda: directory)

    def configure(version="off", recipient=address, org=route.org, actor=manager):
        return scope.configure(app, log, s.root, actor, version=version, org=org, recipient=recipient)

    def resolve(title="release"):
        return scope.resolve(app, log, route, address, title)

    return SimpleNamespace(**locals())


def test_only_after_explicit_opt_in_and_revoke_is_durable(reception):
    r = reception
    before = r.log.read_status(r.s.root)
    assert r.scope.current(before) == ("off", None)
    with pytest.raises(PermissionError):
        r.resolve()
    version = r.configure()
    read = r.log.read_status(r.s.root)
    assert version != "off" and read.state == before.state
    assert len(read.entries) == len(before.entries) + 1
    assert r.scope.current(read)[0] == version
    target = r.resolve()
    assert target.root == r.s.root and target.version == version and target.session == "session-1"
    assert target.join == dict(read.state.join_ids)[r.s.boot.agent_id("alpha")]
    assert r.s.review() == [] and not r.s.delivered
    with pytest.raises(PermissionError):
        r.configure()
    r.live.clear()
    r.targets.clear()
    revoked = r.configure(version, None, None)
    assert r.scope.current(r.log.read_status(r.s.root)) == (revoked, None)
    with pytest.raises(PermissionError):
        r.resolve()
    assert revoked != version and r.s.review() == []


@pytest.mark.parametrize("case", [
    "not-manager", "not-member", "other-org", "unpublished", "ambiguous", "partial", "offline",
    "wrong-device", "authority", "remote", "same-account", "stale-owner",
])
def test_cannot_grant_using_presence_or_a_name(reception, case):
    r = reception
    kwargs = {}
    if case == "not-manager":
        kwargs["actor"] = r.address
    if case == "not-member":
        kwargs["recipient"] = r.s.boot.address("beta")
    if case == "other-org":
        kwargs["org"] = "other"
    if case == "unpublished":
        r.targets.clear()
    if case == "ambiguous":
        r.targets.append(r.targets[0])
    if case == "partial":
        r.directory["orgDirectoryStatus"][r.route.org] = "partial"
    if case == "offline":
        r.live.clear()
    if case == "wrong-device":
        kwargs["recipient"] = r.address.replace(r.app.node_id, "other-device")
    if case == "authority":
        r.route.view["authorityDeviceId"] = "other"
    if case == "remote":
        kwargs["recipient"] = "agent:guest:node-b:" + r.s.boot.agent_id("alpha")
    if case == "same-account":
        r.route.peer["uid"] = r.route.local["uid"]
    if case == "stale-owner":
        r.route.local["owner"] = "former"
    before = r.log.read(r.s.root)
    with pytest.raises((PermissionError, DaemonRequestError)):
        r.configure(**kwargs)
    assert r.log.read(r.s.root) == before


@pytest.mark.parametrize("case", [
    "partial-title", "other-org", "offline", "unpublished", "duplicate", "rejoin",
    "applicant-present", "unreadable", "moved-seat", "partial", "elsewhere",
])
def test_exact_private_selection_validates_the_entire_snapshot(reception, monkeypatch, case):
    r = reception
    r.configure()
    if case == "other-org":
        r.route.view["spaceId"] = "elsewhere"
    if case == "offline":
        r.live.clear()
    if case == "unpublished":
        r.targets[0]["deliverable"] = False
    if case == "duplicate":
        r.s.boot.create(["beta"], title="release", key="no-opt-in")
    if case == "rejoin":
        r.s.boot.call("conversations.members.remove", conversationId=r.s.root,
                      memberId=r.s.boot.agent_id("alpha"), idempotencyKey="bye")
        r.s.boot.call(ADD, conversationId=r.s.root, member="alpha", idempotencyKey="again")
    if case == "applicant-present":
        r.s.boot.call(ADD, conversationId=r.s.root, member="org/support/user:guest", idempotencyKey="here")
    if case == "moved-seat":
        r.route.local["addedAt"] = "new"
    if case == "partial":
        r.directory["orgDirectoryStatus"][r.route.org] = "partial"
    if case == "elsewhere":
        r.route.view["authorityDeviceId"] = "elsewhere"
    with monkeypatch.context() as patch:
        if case == "unreadable":
            read = r.log.read_status(r.s.root)
            patch.setattr(r.log, "read_status", lambda _: replace(read, pending=True))
        with pytest.raises(PermissionError):
            r.resolve("rele" if case == "partial-title" else "release")
    assert r.s.review() == [] and not r.s.delivered


def test_only_the_local_owner_can_change_the_setting_and_history_is_unchanged(reception):
    r = reception
    method = "conversations.admission"
    base = dict(conversationId=r.s.root)
    params = dict(**base, action="setReception", recipient=r.address, org=r.route.org, receptionVersion="off")
    before = r.log.read_status(r.s.root).entries
    enabled = r.s.boot.call(method, **params)["reception"]
    assert enabled == r.s.boot.call(method, **base, action="reception")["reception"]
    assert enabled["org"] == r.route.org and enabled["recipient"] == r.address
    assert r.log.read_status(r.s.root).for_member(r.manager).entries == before
    assert r.s.boot.refused(method, **params).code == "CALLER_NOT_AUTHORIZED"
    version = enabled["version"]
    revoked = r.s.boot.call(method, **base, action="setReception", receptionVersion=version)["reception"]
    assert revoked["recipient"] is revoked["org"] is None
    assert revoked["version"] not in (version, "off")
    assert r.s.review() == [] and not r.s.delivered


def test_a_stale_concurrent_grant_cannot_replace_the_creator_decision(reception, monkeypatch):
    r = reception
    initial = r.configure()
    original = r.log.read_status(r.s.root)
    revoked = r.configure(initial, None, None)
    with monkeypatch.context() as patch:
        patch.setattr(r.log, "read_status", lambda _: original)
        with pytest.raises(PermissionError):
            r.configure(initial)
    assert r.scope.current(r.log.read_status(r.s.root)) == (revoked, None)


def test_unrecognized_setting_supersedes_old_opt_in_without_affecting_members(reception):
    import json

    r = reception
    r.configure()
    read = r.log.read_status(r.s.root)
    latest = read.entries[-1]
    meta = json.loads(latest.to_line())
    meta["system"]["reception"]["version"] = 2
    meta["entryId"] = "future"
    future = latest.from_line(json.dumps(meta))
    assert r.scope.current(replace(read, entries=(*read.entries, future))) == ("future", None)
    assert future.system.member is None


def test_an_unknown_setting_commit_must_be_read_back(reception, monkeypatch):
    from tests.daemon.orgfs.commit_outcome.test_group_callers import _break_the_store

    r = reception
    fired = _break_the_store(r.s.boot, monkeypatch)
    result = r.s.boot.refused("conversations.admission", conversationId=r.s.root,
                              action="setReception", receptionVersion="off", org=r.route.org, recipient=r.address)
    assert fired
    assert (result.code, result.data) == ("SUBMIT_OUTCOME_UNKNOWN", {"commitState": "unknown"})


@pytest.mark.parametrize("named", [True, False])
def test_only_the_bound_running_entry_counts_as_the_registered_agent(service, named):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import scope

    address = service.params["recipient"]
    actor = address.rsplit(":", 1)[0] + ":alpha@entry" if named else address
    name = "entry" if named else actor
    snapshot = SimpleNamespace(entry_member=name, epoch="e", effective_revision=1, source_stale=False)
    data = dict(actor=name, session="one", running=True)
    app = SimpleNamespace(
        agents=SimpleNamespace(get=lambda _: SimpleNamespace(uri=address, cell_id="cell", actor="alpha")),
        _cell_actor_registry=SimpleNamespace(snapshot=lambda _: snapshot),
        _harness_entry_member=lambda _: data["actor"], _worker_status_snapshot=nullcontext,
        _harness_consumer_read_keys=lambda _: (address, actor),
        _entry_reply_scope=lambda entry: (address, "cell", "person") if entry == actor else None,
        _managed_worker_running=lambda entry: entry == actor and data["running"],
        _worker_session_ref=lambda entry: data["session"] if entry == actor else None,
    )
    first = scope.online(app, address)
    assert first and data["session"] != first
    data["session"] = "two"
    assert first != scope.online(app, address)
    data["running"] = False
    assert not scope.online(app, address)
    data.update(running=True, actor="unknown")
    assert not scope.online(app, address)
    data["actor"] = name
    snapshot.source_stale = True
    assert not scope.online(app, address)


@pytest.fixture
def scoped_directory(reception, monkeypatch):
    from mobe.core.domain.cells.org_agents import AgentCell, SpaceAgents, SpaceBinding

    r = reception
    owner = canonical_user_uri(r.route.local["owner"])
    uid = canonical_user_uri(r.route.local["uid"])
    peer = canonical_user_uri(r.route.peer["owner"])
    aid = r.targets[0]["agentId"]
    space = r.route.view["spaceId"]
    cell = SimpleNamespace(authority=uid, retired=False, params={},
                           members=[SimpleNamespace(role="harness", ref=r.address)])
    entry = AgentCell(aid, owner, cell, False)
    view = SpaceAgents(SpaceBinding({uid: owner}, "verified"), (entry,), unverified=1,
                       incomplete_writers=frozenset({peer}))
    current = [view]
    r.directory["orgDirectoryStatus"][r.route.org] = "partial"

    def install(app, route):
        runtime = SimpleNamespace(org_agents=lambda value: current[0] if value == space else None)
        monkeypatch.setattr(app, "current_cell_runtime", lambda: runtime, raising=False)
        orgfs = app._require_orgfs_runtime()
        active = SimpleNamespace(holders_online=(route.peer["deviceId"],))
        proxy = SimpleNamespace(facade=orgfs.facade, status=lambda value: active if value == space else None)
        monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: proxy)
        return active

    online = install(r.app, r.route)
    return SimpleNamespace(**locals())


def test_a_partial_directory_requires_the_exact_publisher(scoped_directory):
    s = scoped_directory
    s.r.configure()
    assert s.r.resolve().root == s.r.s.root
    s.current[0] = replace(s.view, incomplete_writers=frozenset({s.owner}))
    with pytest.raises(PermissionError):
        s.r.resolve()
    assert not s.r.s.review()


@pytest.mark.parametrize("case", [
    "unavailable", "missing", "failed", "carried", "owner-incomplete", "unknown-writer", "unrelated-cell",
    "no-cell", "other-writer", "other-uid", "retired", "collision", "unbound", "device", "inventory-only", "not-online", "changed",
])
def test_partial_listing_alone_never_establishes_the_target(scoped_directory, case, monkeypatch):
    s = scoped_directory
    if case == "unavailable":
        s.r.directory["orgDirectoryStatus"][s.r.route.org] = "unavailable"
    if case == "missing":
        s.current[0] = None
    if case == "failed":
        s.current[0] = replace(s.view, failed=True)
    if case == "carried":
        s.current[0] = replace(s.view, binding=replace(s.view.binding, state="carried"))
    if case in {"owner-incomplete", "unknown-writer"}:
        s.current[0] = replace(s.view, incomplete_writers=frozenset({None if case == "unknown-writer" else s.owner}))
    if case == "unrelated-cell":
        s.current[0] = replace(s.view, cells=(replace(s.entry, agent_id="a." + "f" * 26),))
    if case == "no-cell":
        s.current[0] = replace(s.view, cells=())
    if case == "other-writer":
        s.current[0] = replace(s.view, cells=(replace(s.entry, writer=s.peer),))
    if case == "other-uid":
        s.cell.authority = "user:u.ou_" + "9" * 32
    if case == "retired":
        s.cell.retired = True
    if case == "collision":
        s.current[0] = replace(s.view, ambiguous=frozenset({s.aid}))
    if case == "unbound":
        s.current[0] = replace(s.view, binding=replace(s.view.binding, writers={}))
    if case == "device":
        s.cell.members[0].ref = s.r.address.replace(s.r.app.node_id, "unrelated")
    if case == "inventory-only":
        s.cell.members.clear()
    if case == "not-online":
        s.online.holders_online = ()
    if case == "changed":
        def read():
            s.current[0] = replace(s.view, cells=())
            return s.r.directory
        monkeypatch.setattr(s.r.app, "_published_chat_directory", read)
    with pytest.raises(PermissionError):
        s.r.configure()
    assert not s.r.s.review() and not s.r.s.delivered


@pytest.mark.parametrize("first_offline", [True, False])
def test_a_partial_directory_checks_the_applicant_independently_of_roster_order(
    scoped_directory, monkeypatch, first_offline,
):
    s = scoped_directory
    r = s.r
    away = replace(r.route, peer=dict(r.route.peer, deviceId="another-device"))
    routes = [away, r.route] if first_offline else [r.route, away]
    monkeypatch.setattr(seats, "routes_for", lambda app: iter(routes))
    r.configure()
    assert r.resolve().root == r.s.root
    with pytest.raises(PermissionError):
        r.scope.publication(r.app, r.log, away, r.address)
    with pytest.raises(PermissionError):
        r.scope.resolve(r.app, r.log, away, r.address, "release")
    s.online.holders_online = (away.peer["deviceId"],)
    with pytest.raises(PermissionError):
        r.resolve()
    assert not r.s.review() and not r.s.delivered


@pytest.mark.parametrize("case", ["wrong-space", "unrelated-peer", "offline", "missing-writer"])
def test_configuring_reception_still_requires_a_single_verified_publisher(
    scoped_directory, monkeypatch, case,
):
    s = scoped_directory
    r = s.r
    other = replace(r.route, peer=dict(r.route.peer, deviceId="another-device"))
    if case == "wrong-space":
        other = replace(other, view=dict(other.view, spaceId="another-space"))
    if case == "unrelated-peer":
        other = replace(other, org="another-org")
        s.online.holders_online = (other.peer["deviceId"],)
    if case == "offline":
        s.online.holders_online = ()
    if case == "missing-writer":
        s.current[0] = replace(s.view, incomplete_writers=frozenset({s.owner}))
    monkeypatch.setattr(seats, "routes_for", lambda app: iter((r.route, other)))
    with pytest.raises(PermissionError):
        r.configure()
    assert r.scope.current(r.log.read_status(r.s.root)) == ("off", None)
    assert not r.s.review() and not r.s.delivered


@pytest.mark.parametrize("case", [
    "ok", "declared", "wrong-device", "different-entry", "other-harness", "bad-ref", "authority",
])
def test_named_reception_preserves_the_registered_agent_binding(scoped_directory, monkeypatch, case):
    from mobe.core.domain.cells.model import CellMember
    from tests.daemon.cells.org_agents.test_agent_view import agent

    s = scoped_directory
    r = s.r
    params = {"cell.entry": "greeter", "cell.members": {"greeter": {}}}
    if case in ("declared", "wrong-device"):
        params["agent.device"] = r.app.node_id if case == "declared" else "another"
    members = [CellMember("greeter", "harness")]
    if case == "other-harness":
        members.append(CellMember("someone-else", "harness"))
    if case == "bad-ref":
        members.append(CellMember(r.address.replace(r.app.node_id, "another"), "harness"))
    current = agent(s.aid, s.owner, authority=s.uid, members=tuple(members), params=params)
    s.current[0] = replace(s.view, cells=(replace(s.entry, cell=current),))
    entry = "other" if case == "different-entry" else "greeter"
    monkeypatch.setattr(r.app, "_harness_entry_member", lambda registered: entry)
    if case == "authority":
        s.current[0] = replace(s.current[0], binding=replace(s.view.binding, state="carried"))
    if case in ("ok", "declared"):
        r.configure()
        assert r.resolve().root == r.s.root
        monkeypatch.setattr(r.app, "_harness_entry_member", lambda registered: "replaced")
        with pytest.raises(PermissionError):
            r.resolve()
    else:
        with pytest.raises(PermissionError):
            r.configure()
    assert not r.s.review() and not r.s.delivered


def test_a_complete_directory_cannot_replace_a_missing_scan(scoped_directory):
    s = scoped_directory
    s.r.directory["orgDirectoryStatus"][s.r.route.org] = "ok"
    s.current[0] = None
    with pytest.raises(PermissionError):
        s.r.configure()
    assert not s.r.s.review()
