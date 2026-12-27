"""A waiting join does not hold up the rest of its organization (#2625).

The join runs on its caller's thread. What must not run beside it (another
join, a leave, a create or an applying repair of the same organization) is
kept out by the join lock and gets a definite answer.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import gc
import json
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.core.domain.cells.kinds.org.cell_actor import OrgCellActor, OrgCellActorRegistry
from mobe.core.domain.cells.kinds.org.cell_actor import actor as actor_module
from mobe.core.domain.cells.kinds.org.cell_actor.actor import _RunCommand
from mobe.core.domain.cells.kinds.org.cell_actor.sync import org_replica_gone
from mobe.core.domain.cells.kinds.org.network import ipc
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
from mobe.core.domain.cells.kinds.org.network.state import read_left_orgs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.identity import ORG_META_DOC
from mobe.kernel import AdmissionResult, atomic_json_write
from tests.daemon.org_membership.invites.test_join_late_bodies import (
    ORG,
    OWNER,
    isolated_environment as isolated_environment,
    owner_org as owner_org,
)
from tests.daemon.orgfs.runtime_state.support import eventually
from tests.support.identity.cell_runtime import CellRuntimeApp

from .support import HeldJoin, answer, watch_join_lock

OTHER_ORG = "group-other"
TURN_LIMIT_SECONDS = 3.0
SPACE = "space-1"
JOINED = {"org": ORG, "spaceId": SPACE, "steps": []}


@pytest.fixture
def seatless(tmp_path, owner_org):
    """An invitee whose seat has not arrived; turns of its org actor end within 3 s."""
    owner_org.membership._fixture_grants.clear()
    case = HeldJoin(tmp_path, owner_org)
    try:
        with case.actors.use_org(ORG) as actor:
            actor._call_timeout_s = TURN_LIMIT_SECONDS
            yield case
    finally:
        case.close()


def test_a_waiting_join_leaves_the_turn_free_to_say_that_nothing_is_joined_yet(seatless):
    """This device holds no replica yet, so each operation has exactly this answer."""
    actor = seatless.actors.for_org(ORG)
    operations = {
        "network": actor.org_network,
        "publish": actor.org_publish_self,
        "rename": lambda: actor.org_rename(seatless.owner.directory_id, "New name"),
    }
    with seatless.held() as (joining, pool):
        started = time.monotonic()
        answers = {name: pool.submit(answer, call) for name, call in operations.items()}
        answers = {name: future.result(timeout=30) for name, future in answers.items()}
        assert answers == dict.fromkeys(operations, "unknown-space")
        assert time.monotonic() - started < TURN_LIMIT_SECONDS
        assert not joining.done()
        seatless.seat()
    assert joining.result()["org"] == ORG
    assert seatless.in_turn and not any(seatless.in_turn)


def _no_turn_left(actor):
    turns = actor._cell.snapshot()
    assert turns.queued == turns.in_flight == 0


def _retire_after_the_turn(monkeypatch):
    """The caller hears from a turn before the turn is over; the sweep's retirement waits for its end."""
    retire = OrgCellActor.begin_idle_retirement

    def after_the_turn(actor):
        eventually(lambda: _no_turn_left(actor))
        return retire(actor)

    monkeypatch.setattr(OrgCellActor, "begin_idle_retirement", after_the_turn)


def test_a_sweep_publishes_every_organization_and_leaves_the_join_its_budget(
    tmp_path, owner_org, monkeypatch
):
    """The join runs on an actor that got its service factory from the maintenance."""
    published = []

    def publish_into(service, org):
        published.append((org, service._join_budget))
        return True

    owner_org.membership._fixture_grants.clear()
    case = HeldJoin(tmp_path, owner_org)
    monkeypatch.setattr(ipc, "_build_service", lambda _app: case.new_service())
    monkeypatch.setattr(OrgNetworkService, "_orgs", lambda _service: [ORG, OTHER_ORG])
    monkeypatch.setattr(OrgNetworkService, "_publish_into", publish_into)
    _retire_after_the_turn(monkeypatch)
    try:
        ipc.publish_self_for_app(case.node.app)
        assert ORG not in case.actors.snapshots(), "the join must get a new actor"
        published.clear()
        with case.held() as (joining, pool):
            case.actors.for_org(ORG)._call_timeout_s = TURN_LIMIT_SECONDS
            (joiner,) = [service for service in case.services if service._join_budget is not None]
            budget = joiner._join_budget
            pool.submit(ipc.publish_self_for_app, case.node.app).result(timeout=30)
            assert published == [(ORG, None), (OTHER_ORG, None)]
            assert joiner._join_budget is budget
            assert not joining.done()
            case.seat()
        assert joining.result()["org"] == ORG
    finally:
        case.close()


def test_an_actor_the_sweep_finds_busy_serves_the_join_and_goes_with_a_later_maintenance(
    tmp_path, owner_org, monkeypatch
):
    """Its turn has answered but is not over, so the sweep keeps it; nobody has to wait for it."""
    receive, over = OrgCellActor._receive, threading.Event()

    def answer_before_the_end(actor, message):
        receive(actor, message)
        assert over.wait(20)

    owner_org.membership._fixture_grants.clear()
    case = HeldJoin(tmp_path, owner_org)
    monkeypatch.setattr(ipc, "_build_service", lambda _app: case.new_service())
    monkeypatch.setattr(OrgNetworkService, "_orgs", lambda _service: [ORG, OTHER_ORG])
    monkeypatch.setattr(OrgNetworkService, "_publish_into", lambda _service, _org: True)
    monkeypatch.setattr(OrgCellActor, "_receive", answer_before_the_end)
    try:
        ipc.publish_self_for_app(case.node.app)
        assert set(case.actors.snapshots()) == {ORG, OTHER_ORG}
        kept = case.actors.for_org(ORG)
        over.set()
        case.seat()
        case.release.set()
        assert case.join()["org"] == ORG
        assert case.actors.for_org(ORG) is kept
        eventually(lambda: _no_turn_left(case.actors.for_org(OTHER_ORG)))
        case.actors.reconcile()
        assert OTHER_ORG not in case.actors.snapshots()
    finally:
        over.set()
        case.close()


@pytest.mark.parametrize("same_link, code", [(True, "INVITE_CONSUMED"), (False, "MEMBER_CONFLICT")])
def test_a_second_join_waits_for_the_first_and_gets_a_definite_answer(seatless, same_link, code):
    link = seatless.owner.link if same_link else seatless.owner.service.invite(ORG)["link"]
    actor = seatless.actors.for_org(ORG)
    actor._call_timeout_s = 20.0
    lock = watch_join_lock(actor)
    with seatless.held() as (joining, pool):
        second = pool.submit(answer, lambda: seatless.join(link))
        assert lock.awaited.wait(20)
        assert not second.done()
        assert seatless.redeems() == 1
        seatless.seat()
    assert joining.result()["org"] == ORG
    assert second.result(timeout=30) == code
    assert seatless.joined_spaces() == {seatless.owner.directory_id, seatless.owner.acl_id}
    assert seatless.redeems() == (1 if same_link else 2)


@pytest.mark.parametrize("operation", ["join", "leave"])
def test_what_cannot_wait_longer_is_told_that_it_did_not_run(seatless, monkeypatch, operation):
    started = []
    monkeypatch.setattr(
        OrgNetworkService, "leave_prepare", lambda *_args, **_kwargs: started.append("leave")
    )
    actor = seatless.actors.for_org(ORG)
    actor._call_timeout_s = 0.2
    with seatless.held() as (joining, _pool):
        with pytest.raises(OrgNetworkError) as refused:
            actor.org_leave() if operation == "leave" else actor.org_join(seatless.owner.link)
        assert refused.value.code == "unavailable"
        assert "did not run" in str(refused.value)
        assert started == [] and seatless.redeems() == 1
        actor._call_timeout_s = 20.0
        seatless.seat()
    assert joining.result()["org"] == ORG


def _redeem_as_a_second_device(membership):
    """The fixture allows one device per owner; the authority allows the owner's others."""
    original = membership._invite_redeem

    def redeem(params):
        rows = membership.tailnets[params["invite"]["tailnetId"]]["members"].values()
        own = [row for row in rows if row["owner"] == OWNER]
        for row in own:
            row["owner"] = "other-device@example"
        try:
            result = original(params)
        finally:
            for row in own:
                row["owner"] = OWNER
        for row in result["members"]:
            row["owner"] = OWNER
        return result

    membership._invite_redeem = redeem


def test_repair_does_not_take_a_half_done_join_for_an_unfinished_create(
    tmp_path, owner_org, monkeypatch
):
    owner_org.membership._fixture_grants.clear()
    case = HeldJoin(tmp_path, owner_org, username=OWNER, node="node-owner-2")
    _redeem_as_a_second_device(case.node.membership)
    fs = case.node.runtime.facade
    join_space = fs.join

    def join_and_hold(space_id, **limits):
        if space_id == owner_org.acl_id:
            case.hold()
        return join_space(space_id, **limits)

    monkeypatch.setattr(fs, "join", join_and_hold)

    def local_records():
        return {
            path.relative_to(case.node.home): path.read_bytes()
            for path in case.node.home.rglob("*")
            if path.is_file() and path.suffix != ".lock"
        }

    try:
        with case.actors.use_org(ORG) as actor:
            actor._call_timeout_s = 0.2
            with case.held() as (joining, _pool):
                (candidate,) = case.new_service().repair_candidates(ORG)
                assert candidate["repairable"] is True, "the hazard this lock is for is gone"
                before = (case.joined_spaces(), local_records())
                with pytest.raises(OrgNetworkError) as refused:
                    actor.org_repair(apply=True)
                assert refused.value.code == "unavailable"
                assert (case.joined_spaces(), local_records()) == before
                actor._call_timeout_s = 20.0
            assert joining.result()["org"] == ORG
        assert case.new_service().repair_candidates(ORG) == []
    finally:
        case.close()


def _after_the_steps(case, change):
    """Run ``change`` when the join's steps are done and its last turn is still to come."""

    def prepare(service):
        steps = service.join

        def join(link):
            result = steps(link)
            change()
            return result

        service.join = join

    case.prepare = prepare


def test_a_rename_during_the_join_is_no_failure(tmp_path, owner_org):
    case = HeldJoin(tmp_path, owner_org)
    space = owner_org.directory_id

    def rename():
        owner_org.runtime.facade.update_space_meta(space, {"orgName": "New name"})
        case.node._sync_again(space)

        def renamed():
            assert case.node.runtime.facade.space_meta(space).get("orgName") == "New name"

        eventually(renamed)

    _after_the_steps(case, rename)
    try:
        assert case.join()["spaceId"] == space
    finally:
        case.close()


def test_a_deletion_during_the_join_is_reported_and_departed(tmp_path, owner_org):
    case = HeldJoin(tmp_path, owner_org)
    space = owner_org.directory_id

    def delete():
        owner_org.service._store.put_org_meta(
            ORG, {"state": "deleted", "deletedAt": datetime.now(UTC).isoformat()}
        )
        case.node._sync_again(space)

        def deleted():
            assert case.node.service._org_state(ORG) == "deleted"

        eventually(deleted)

    _after_the_steps(case, delete)
    try:
        with pytest.raises(OrgNetworkError) as lost:
            case.join()
        assert lost.value.code == "unknown-space"
        assert lost.value.details == {"spaceId": space}
        assert "again" not in str(lost.value)
        assert ORG in read_left_orgs(case.node.home)
        assert space in case.joined_spaces(), "a departure deletes no replica"
    finally:
        case.close()


def _app(tmp_path, **extra):
    return CellRuntimeApp(mobe_home=tmp_path, owner="user@example", node_id="node-1", **extra)


@pytest.fixture
def host():
    hosts = ActorHostRegistry()
    try:
        yield hosts.host_for("org-cell")
    finally:
        hosts.shutdown()


def _actor(app, join, actor_host):
    return OrgCellActor(
        org=ORG, app=app, service_factory=lambda: SimpleNamespace(join=join), actor_host=actor_host
    )


def _count_last_checks(monkeypatch, gone):
    checks = []

    def check(_app, org, space_id):
        checks.append((org, space_id))
        return gone

    monkeypatch.setattr(actor_module, "org_replica_gone", check)
    return checks


def test_a_join_whose_actor_closed_meanwhile_is_checked_once_and_stands(
    tmp_path, host, monkeypatch
):
    def join(_link):
        assert actor.close()
        return JOINED

    checks = _count_last_checks(monkeypatch, False)
    actor = _actor(_app(tmp_path), join, host)
    assert actor.org_join("link") == JOINED
    assert checks == [(ORG, SPACE)]


@pytest.mark.parametrize("gone, code", [(False, "ok"), (True, "unknown-space")])
def test_a_last_turn_that_comes_too_late_hides_neither_success_nor_deletion(
    tmp_path, host, monkeypatch, gone, code
):
    release, refreshed = threading.Event(), threading.Event()
    departed = []

    def join(_link):
        busy = _RunCommand(fn=lambda: release.wait(20))
        assert actor._cell.tell(busy) is AdmissionResult.ACCEPTED
        actor._call_timeout_s = 0.2
        return JOINED

    checks = _count_last_checks(monkeypatch, gone)
    monkeypatch.setattr(
        actor_module, "depart_if_deleted", lambda _service, org: departed.append(org)
    )
    actor = _actor(_app(tmp_path), join, host)
    refresh = actor._refresh_snapshot

    def recorded_refresh(**kwargs):
        snapshot = refresh(**kwargs)
        refreshed.set()
        return snapshot

    actor._refresh_snapshot = recorded_refresh
    try:
        assert answer(lambda: actor.org_join("link")) == code
        assert not refreshed.is_set(), "the last turn was not late"
        actor._call_timeout_s = 20.0
        release.set()
        assert refreshed.wait(20)
        actor._dispatch(lambda: None)
        assert checks == [(ORG, SPACE)]
        assert departed == ([ORG] if gone else [])
    finally:
        release.set()
        actor.close()


@pytest.mark.parametrize("state, gone", [("active", False), ("deleted", True)])
def test_only_the_state_field_says_that_an_organization_is_deleted(tmp_path, state, gone):
    documents = {ORG_META_DOC: json.dumps({"state": state, "name": "deleted"})}
    facade = SimpleNamespace(
        spaces=lambda: (SimpleNamespace(space_id=SPACE),),
        read_text=lambda _space, path: (documents[path], "v1"),
    )
    app = _app(tmp_path, _require_orgfs_runtime=lambda: SimpleNamespace(facade=facade))
    assert org_replica_gone(app, ORG, SPACE) is gone


def test_joining_an_organization_named_deleted_succeeds(tmp_path, owner_org):
    owner_org.runtime.facade.update_space_meta(owner_org.directory_id, {"orgName": "deleted"})
    owner_org.service._store.put_org_meta(ORG, {"name": "deleted"})
    case = HeldJoin(tmp_path, owner_org)
    try:
        assert case.join()["spaceId"] == owner_org.directory_id
    finally:
        case.close()


def test_storage_that_closes_after_the_steps_proves_no_loss(tmp_path, host):
    def closing():
        raise OrgFsError("unavailable", {"reason": "orgfs-closing"})

    runtime = SimpleNamespace(facade=SimpleNamespace(spaces=closing))
    actor = _actor(_app(tmp_path, _require_orgfs_runtime=lambda: runtime), lambda _link: JOINED, host)
    try:
        assert actor.org_join("link") == JOINED
    finally:
        actor.close()


def test_another_account_during_the_join_is_no_success(tmp_path, host):
    app = _app(tmp_path)

    def join(_link):
        app.owner = "someone-else@example"
        return JOINED

    actor = _actor(app, join, host)
    try:
        with pytest.raises(OrgNetworkError) as changed:
            actor.org_join("link")
        assert changed.value.code == "unavailable"
    finally:
        actor.close()


def test_an_account_change_while_the_service_is_built_is_no_success(tmp_path, host):
    """The service keeps the old account, so the comparison must start before it."""
    app = _app(tmp_path)

    def build():
        service = SimpleNamespace(join=lambda _link: JOINED)
        app.owner = "someone-else@example"
        return service

    actor = OrgCellActor(org=ORG, app=app, service_factory=build, actor_host=host)
    try:
        assert answer(lambda: actor.org_join("link")) == "unavailable"
    finally:
        actor.close()


@pytest.mark.parametrize("generation, code", [(7, "ok"), (8, "unavailable"), (None, "unavailable")])
def test_a_token_refresh_during_the_join_is_no_new_sign_in(tmp_path, host, generation, code):
    login = tmp_path / "secrets" / "login.json"
    login.parent.mkdir()
    atomic_json_write(login, {"identityGeneration": 7})

    def join(_link):
        login.unlink()
        if generation is not None:
            atomic_json_write(login, {"identityGeneration": generation})
        return JOINED

    actor = _actor(_app(tmp_path), join, host)
    try:
        assert answer(lambda: actor.org_join("link")) == code
    finally:
        actor.close()


MEMBERSHIP_CHANGES = {
    "join": lambda actor: actor.org_join("link"),
    "confirm-join": lambda actor: actor.org_confirm_join(None, SimpleNamespace(link="link")),
    "leave": lambda actor: actor.org_leave(),
    "create-prepare": lambda actor: actor.org_create_prepare(),
    "create": lambda actor: actor.org_create(),
    "repair": lambda actor: actor.org_repair(apply=True),
}


@pytest.mark.parametrize("hosted", [True, False])
@pytest.mark.parametrize("operation", MEMBERSHIP_CHANGES)
def test_a_membership_change_inside_the_actors_own_turn_is_refused(
    tmp_path, host, hosted, operation
):
    built = []

    def build():
        built.append(True)
        return SimpleNamespace(join=lambda _link: JOINED)

    actor = OrgCellActor(
        org=ORG, app=_app(tmp_path), service_factory=build, actor_host=host if hosted else None
    )
    change = MEMBERSHIP_CHANGES[operation]
    try:
        assert actor._dispatch(lambda: answer(lambda: change(actor))) == "unavailable"
        assert built == []
        assert actor.org_join("link") == JOINED
    finally:
        actor.close()


def test_without_a_host_a_turn_and_a_join_do_not_wait_for_each_other(tmp_path):
    """One thread has the turn and asks for a join, the other has the join lock and wants a turn."""
    actor = _actor(_app(tmp_path), lambda _link: JOINED, None)
    lock = watch_join_lock(actor)
    in_turn = threading.Event()

    def turn():
        in_turn.set()
        assert lock.taken.wait(10)
        return answer(lambda: actor.org_join("from the turn"))

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        inside = pool.submit(actor._dispatch, turn)
        assert in_turn.wait(10)
        outside = pool.submit(actor.org_join, "from outside")
        assert inside.result(timeout=60) == "unavailable"
        assert outside.result(timeout=60) == JOINED
    assert time.monotonic() - started < 10
    actor.close()


def test_a_replaced_actor_shares_the_lock_of_the_join_that_still_runs(tmp_path, host):
    """Afterwards no lock is left, although the engine still runs.

    The thread of a stopped actor lets go of its handler just after the stop is
    confirmed, so the last check waits for that.
    """
    entered, release = threading.Event(), threading.Event()

    def join(_link):
        entered.set()
        assert release.wait(20)
        return JOINED

    registry = OrgCellActorRegistry(
        _app(tmp_path), service_factory=lambda: SimpleNamespace(join=join), actor_host=host
    )

    def join_across_a_replacement():
        first = registry.for_org(ORG)
        with ThreadPoolExecutor(max_workers=1) as pool:
            joining = pool.submit(first.org_join, "link")
            try:
                assert entered.wait(10)
                with registry.retire_after_leave(first):
                    pass
                second = registry.for_org(ORG)
                assert second is not first
                assert second._membership_lock is first._membership_lock
                second._call_timeout_s = 0.2
                assert answer(lambda: second.org_join("link")) == "unavailable"
            finally:
                release.set()
            assert joining.result(timeout=20) == JOINED

    def no_lock_is_left():
        gc.collect()
        assert list(registry._membership_locks) == []

    try:
        join_across_a_replacement()
        assert registry.evict(ORG)
        for number in range(5):
            registry.for_org(f"group-{number}")
            assert registry.evict(f"group-{number}")
        eventually(no_lock_is_left)
    finally:
        registry.close()


def test_the_rebuilt_handler_of_a_crashed_turn_serves_the_next_commands(
    tmp_path, host, monkeypatch
):
    """The engine rebuilds the handler from the factory that holds the actor weakly.

    A command that fails does not crash the handler, so the handler itself is
    made to raise for one marked command. The first crash has a waiting caller.
    The second has none, so only the registry holds the actor meanwhile. The
    generation of the cell rises only after the factory ran again.
    """
    receive = OrgCellActor._receive
    crashed = threading.Event()

    def lost():
        raise AssertionError("the handler raises before it runs this command")

    def crashing_receive(self, message):
        if message.fn is lost:
            crashed.set()
            raise RuntimeError("handler crash")
        return receive(self, message)

    monkeypatch.setattr(OrgCellActor, "_receive", crashing_receive)
    registry = OrgCellActorRegistry(
        _app(tmp_path), service_factory=SimpleNamespace, actor_host=host
    )

    def command(value, limit=20.0):
        with registry.use_org(ORG) as actor:
            actor._call_timeout_s = limit
            return actor._dispatch(value)

    try:
        assert command(lambda: "before") == "before"
        cell = host.find("org-cell", ORG)
        first = cell.snapshot().generation

        assert answer(lambda: command(lost, limit=0.3)) == "ORG_ACTOR_TIMEOUT"
        assert crashed.is_set()
        gc.collect()
        assert command(lambda: "next") == "next"
        assert command(lambda: "further") == "further"
        assert cell.snapshot().generation == first + 1

        crashed.clear()
        assert cell.tell(_RunCommand(fn=lost)) is AdmissionResult.ACCEPTED
        assert crashed.wait(10)
        gc.collect()
        assert command(lambda: "next") == "next"
        assert command(lambda: "further") == "further"
        assert cell.snapshot().generation == first + 2
        assert cell.snapshot().failures_in_window == 2
    finally:
        registry.close()
