# Decision record (agent cells on leave, 2026-12-24):
# - A member's leave goes through the normal IPC entry point with a real cell
#   runtime on both sides and real Agents in both directories, so the
#   withdrawal, the leave request and the discard are seen in their order.
# - The owner's replica is the other member's view. It is pulled before each
#   of its calls, so what it lists at the moment the leave request is written
#   is what the one broadcast carries.
# - Extra passes of the leaving device run in a helper thread with a join
#   limit: a pass that could not get its lock fails the test and does not
#   hang it.
# - The case with a closed cell runtime calls the service directly. The actor
#   steps after the leave need the cell runtime for other reasons, and the
#   boundary under test is in the settle step.
"""A member's leave takes this device's Agent documents away first, and never depends on it."""

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent import Agent
from mobe.core.domain.cells.kinds.org.network.ipc import (
    _build_service,
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_leave,
)
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.runtime.ports import read_left_orgs
from mobe.kernel import DaemonRequestError

from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, BOB_OWNER
from tests.daemon.org.network.lifecycle.departure.test_leave_orchestration import _make_pair
from tests.support.org_keys import create_params, org_key

LEAVE = f"directory/leaves/{BOB_OWNER}.json"
INCOMPLETE = "cells.cell.leave_withdrawal_incomplete"
FAILED = "org.org.leave.agent-withdrawal-failed"
PASS_LIMIT_S = 30.0


def _agent(owner: str, machine: str, actor: str) -> Agent:
    return Agent(
        uri=f"agent:{owner}:{machine}:{actor}",
        actor=actor,
        owner=owner,
        machine=machine,
        entity_token=uuid.uuid4().hex,
    )


def _directory(*agents: Agent) -> SimpleNamespace:
    return SimpleNamespace(list=lambda: agents, agent_set_revision=lambda: 0)


def _documents(fs, space_id, paths):
    return {
        row.path
        for row in fs.listdir(space_id, "id:root", recursive=True)
        if not row.deleted and row.path in paths
    }


def _pass(rt) -> None:
    worker = threading.Thread(target=rt.run_once, daemon=True)
    worker.start()
    worker.join(PASS_LIMIT_S)
    assert not worker.is_alive()


def _publish(j) -> None:
    wanted = j.mine | {j.theirs}
    for _ in range(8):
        _pass(j.rt)
        _pass(j.owner_rt)
        if _documents(j.fs, j.sid, wanted) == wanted:
            return
    raise AssertionError("the Agent documents were not published")


def _confirm(j) -> dict:
    preview = ipc_org_leave(j.bob, {"org": j.org})
    assert preview["phase"] == "pending-confirmation"
    return {
        "org": j.org,
        "confirmed": True,
        "operationId": preview["operationId"],
        "deviceIds": preview["deviceIds"],
    }


def _recorded(j, monkeypatch, before=None) -> list:
    """Record each call of the injected function; ``before`` runs ahead of a withdrawal."""
    calls: list = []
    real = j.bob._agent_cell_departure

    def departure(space_id, *, finished=False):
        calls.append(("finished" if finished else "withdraw", space_id))
        if before is not None and not finished:
            before()
        return real(space_id, finished=finished)

    monkeypatch.setattr(j.bob, "_agent_cell_departure", departure)
    return calls


def _noise(app) -> list:
    return [(event, fields) for _, event, fields in app.events if event in (INCOMPLETE, FAILED)]


def _marked(j) -> bool:
    return j.sid in j.rt._agents.leaving


def _left(j, receipt) -> None:
    assert receipt["phase"] == "complete"
    assert receipt["tailnetUnchanged"] is False
    assert j.org in read_left_orgs(j.bob.mobe_home)
    assert not any(space.space_id == j.sid for space in j.runtime.facade.spaces())
    assert not _marked(j)


@pytest.fixture
def joined(tmp_path, monkeypatch):
    """The owner with one Agent and a joined member with two, all three published."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        resident = _agent(ALICE_OWNER, "node-a", "resident")
        crew = (_agent(BOB_OWNER, "node-b", "worker"), _agent(BOB_OWNER, "node-b", "helper"))
        owner.agents = _directory(resident)
        bob.agents = _directory(*crew)
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", lambda tailnet_id: None, raising=False)
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        invite = ipc_org_invite(owner, {"org": org})
        replicas = link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        j = SimpleNamespace(
            owner=owner,
            bob=bob,
            runtime=runtime,
            replicas=replicas,
            org=org,
            sid=created["spaceId"],
            fs=owner._require_orgfs_runtime().facade,
            rt=bob.resolve_cell_runtime(),
            owner_rt=owner.resolve_cell_runtime(),
            crew=crew,
            mine={cell_path("agent", agent.cell_id, f"user:{BOB_OWNER}") for agent in crew},
            theirs=cell_path("agent", resident.cell_id, f"user:{ALICE_OWNER}"),
        )
        assert j.rt is not None and j.owner_rt is not None
        _publish(j)
        yield j
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_the_owner_sees_no_agent_document_of_ours_when_the_request_arrives(joined, monkeypatch):
    j = joined
    calls = _recorded(j, monkeypatch)
    confirm = _confirm(j)
    seen: list = []
    republished: list = []
    write = j.runtime.facade.write_text
    discard = j.runtime.discard_member_replicas

    def view(step):
        _pass(j.rt)
        seen.append((
            step,
            list(calls),
            _marked(j),
            _documents(j.fs, j.sid, j.mine | {j.theirs}),
            any(row.user == f"user:{BOB_OWNER}" for row in j.fs.members(j.sid)),
        ))

    def recording_write(space_id, path, text, *args, **kwargs):
        if calls and path in j.mine:
            republished.append(path)
        if path == LEAVE:
            view("request")
        return write(space_id, path, text, *args, **kwargs)

    def recording_discard(*args, **kwargs):
        view("discard")
        return discard(*args, **kwargs)

    monkeypatch.setattr(j.runtime.facade, "write_text", recording_write)
    monkeypatch.setattr(j.runtime, "discard_member_replicas", recording_discard)

    receipt = ipc_org_leave(j.bob, confirm)

    withdrawn = [("withdraw", j.sid)]
    assert seen == [
        ("request", withdrawn, True, {j.theirs}, True),
        ("discard", withdrawn, True, {j.theirs}, True),
    ]
    assert calls == withdrawn + [("finished", j.sid)]
    assert republished == []
    _left(j, receipt)
    assert ipc_org_leave(j.bob, confirm) == receipt
    assert _documents(j.fs, j.sid, j.mine | {j.theirs}) == {j.theirs}
    for agent in j.crew:
        assert j.sid not in j.rt._cache.copies(agent.cell_id)
    assert _noise(j.bob) == []


@pytest.mark.parametrize("case", ["absent", "raises", "closed"])
def test_a_leave_that_cannot_withdraw_ends_as_before(joined, monkeypatch, case):
    j = joined
    confirm = _confirm(j)
    if case == "absent":
        monkeypatch.setattr(j.bob, "_agent_cell_departure", None)
    elif case == "raises":
        real = j.bob._agent_cell_departure

        def broken(space_id, *, finished=False):
            if not finished:
                raise RuntimeError("the withdrawal is broken")
            return real(space_id, finished=True)

        monkeypatch.setattr(j.bob, "_agent_cell_departure", broken)
    else:
        _recorded(j, monkeypatch, before=lambda: j.rt.close())

    if case == "closed":
        receipt = _build_service(j.bob).leave(
            j.org,
            confirmed=True,
            operation_id=confirm["operationId"],
            device_ids=confirm["deviceIds"],
        )
    else:
        receipt = ipc_org_leave(j.bob, confirm)

    _left(j, receipt)
    assert _documents(j.fs, j.sid, j.mine | {j.theirs}) == j.mine | {j.theirs}
    expected = {"absent": [], "raises": ["RuntimeError"], "closed": ["ProgrammingError"]}[case]
    noise = _noise(j.bob)
    assert [event for event, _ in noise] == [FAILED] * len(expected)
    assert [fields["errorType"] for _, fields in noise] == expected
    assert all(fields["org"] == j.org for _, fields in noise)


def test_a_request_that_cannot_be_written_gives_the_documents_back(joined, monkeypatch):
    j = joined
    calls = _recorded(j, monkeypatch)
    confirm = _confirm(j)
    write = j.runtime.facade.write_text
    failures = [OrgFsError("unavailable")]
    seen: list = []

    def failing_write(space_id, path, text, *args, **kwargs):
        if path == LEAVE:
            seen.append((_marked(j), _documents(j.fs, j.sid, j.mine | {j.theirs})))
            if failures:
                raise failures.pop()
        return write(space_id, path, text, *args, **kwargs)

    monkeypatch.setattr(j.runtime.facade, "write_text", failing_write)

    with pytest.raises(DaemonRequestError) as failure:
        ipc_org_leave(j.bob, confirm)

    attempt = [("withdraw", j.sid), ("finished", j.sid)]
    assert failure.value.code == "unavailable"
    assert calls == attempt
    assert not _marked(j)
    assert j.org not in read_left_orgs(j.bob.mobe_home)
    _publish(j)

    receipt = ipc_org_leave(j.bob, confirm)

    assert seen == [(True, {j.theirs})] * 2
    assert calls == attempt * 2
    _left(j, receipt)
    assert _documents(j.fs, j.sid, j.mine | {j.theirs}) == {j.theirs}
    assert _noise(j.bob) == []


def test_a_leave_that_waits_for_its_resume_keeps_the_space_quiet(joined, monkeypatch):
    j = joined
    calls = _recorded(j, monkeypatch)
    confirm = _confirm(j)

    def refuse(*args, **kwargs):
        raise OrgFsError("unavailable")

    with monkeypatch.context() as broken:
        broken.setattr(j.runtime, "discard_member_replicas", refuse)
        with pytest.raises(DaemonRequestError) as failure:
            ipc_org_leave(j.bob, confirm)

    assert failure.value.code == "unavailable"
    assert calls == [("withdraw", j.sid)]
    for _ in range(3):
        _pass(j.rt)
    assert _marked(j)
    assert _documents(j.fs, j.sid, j.mine | {j.theirs}) == {j.theirs}

    receipt = ipc_org_leave(j.bob, confirm)

    assert calls == [("withdraw", j.sid), ("finished", j.sid)]
    _left(j, receipt)
    assert _documents(j.fs, j.sid, j.mine | {j.theirs}) == {j.theirs}
    assert _noise(j.bob) == []
