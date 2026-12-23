"""Owner-initiated recovery of a held worker never extends a fixed deadline."""

from contextlib import closing
from pathlib import Path

import pytest
import yaml

from mobe.core.domain.pac.actors.coordinator import ActorCoordinator, FileLaunchResolver
from mobe.core.domain.pac.graphs.edits import add_node, create_graph
from mobe.core.domain.pac.graphs.reactor import PacReactor
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.graphs import compile_workflow_in_transaction, prepare_workflow_artifacts
from mobe.core.domain.pac.workflows.runtime import WorkflowServiceError
from mobe.error.pac import PacError
from tests.support.pac import load_authored_workflow

from ..support import Runtime, USER, bound_message, complete, service as service, start


def row(svc, graph, name="implement"):
    return next(n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == name)


def change(svc, sql, values):
    with closing(PacGraphStore(svc.database)) as store, store.write() as db:
        db.execute(sql, values)


def child(svc, node, cap):
    parent = start(svc, [
        {"id": "planner", "role": "plan", "task": "plan", "expands": "slot"},
        {"id": "slot", "kind": "expansion", "after": ["planner"], "task": "slot"},
    ], key="parent")
    spec = load_authored_workflow(yaml.safe_dump({
        "version": 2, "name": "child", "nodes": [node], "on_failure": "hold",
        "workers": {"owned": {"tier": "fast"}},
    }))
    with closing(PacGraphStore(svc.database)) as store:
        artifacts = prepare_workflow_artifacts(store, spec)
        with store.write():
            return compile_workflow_in_transaction(
                store, spec, sender=USER, machine=svc.machine, local_owner=svc.owner,
                operation_key="child", at=svc.clock(), prepared_artifacts=artifacts,
                parent_graph_id=parent, parent_node_id="slot", expansion_deadline_ms=cap,
            )


def launch(svc, *, policy="hold", deadline=None, extra=(), cap=None):
    node = {"id": "implement", "task": "implement", "worker": "owned", "timeout": "1s"}
    if deadline is not None:
        node["deadline_ms"] = deadline
    graph = child(svc, node, cap) if cap is not None else start(
        svc,
        [node, *extra],
        workers={"owned": {"tier": "fast"}},
        policy=policy,
    )
    actor = row(svc, graph)["actorNode"]
    change(svc, "UPDATE nodes SET flag=1 WHERE graph_id=? AND node_id=?", (graph, actor))
    svc._tick()
    assert row(svc, graph)["state"] == "requested"
    return graph, actor


def clocks(svc, graph):
    with closing(PacGraphStore(svc.database, read_only=True)) as store:
        return [
            tuple(r) for r in store._db.execute(
                "SELECT node_id,deadline_ms,guarded_by_node_id FROM nodes "
                "WHERE graph_id=? AND kind='clock' ORDER BY node_id", (graph,),
            )
        ]


def restart(svc, graph, actor, caller=USER):
    return svc.restart_worker(graph_id=graph, actor_name=actor, actor=caller)


def test_owner_restart_rearms_at_next_request_and_rejects_old_completion(service):
    svc, sender, clock = service
    graph, actor = launch(svc, extra=[
        {"id": "accept", "task": "accept", "owner": USER, "after": ["implement"]},
    ])
    original = row(svc, graph)
    assert original["deadlineMs"] == 2000
    clock[0] = 2001
    svc._tick()
    assert svc.status(run_id=graph)["state"] == "held"
    assert row(svc, graph)["reasonRef"] == "pac:deadline-expired"
    clock[0] = 5000
    svc._tick()
    before = len(sender.messages)
    assert row(svc, graph)["requestId"] == original["requestId"]
    assert row(svc, graph)["deadlineMs"] == 2000
    assert clocks(svc, graph) == [("_deadline.implement", 2000, "implement")]
    assert restart(svc, graph, actor)["state"] == "running"
    assert row(svc, graph)["deadlineMs"] is None
    assert clocks(svc, graph) == []
    clock[0] = 5600
    svc._tick()
    current = row(svc, graph)
    assert current["state"] == "requested"
    assert current["requestId"] and current["requestId"] != original["requestId"]
    assert current["deadlineMs"] == 6600
    assert clocks(svc, graph) == [("_deadline.implement", 6600, "implement")]
    assert row(svc, graph, "accept")["state"] == "pending"
    with closing(PacGraphStore(svc.database)) as store:
        assert store._db.execute(
            "SELECT generation FROM workflow_nodes WHERE graph_id=? AND node_id='implement'", (graph,),
        ).fetchone()[0] == 2
        with pytest.raises(PacError) as stale:
            PacReactor(store, clock=svc.clock).set_flag(
                graph, "implement", actor=original["owner"], expected_request=original["requestId"],
            )
        assert stale.value.code == "WORKFLOW_REQUEST_STALE"
    clock[0] = 6100
    svc._tick()
    assert len(sender.messages) == before + 1
    assert row(svc, graph)["requestId"] == current["requestId"]
    assert list(sender.messages.values())[-1]["expires_at_ms"] == 6600
    complete(svc, graph, "implement")
    assert row(svc, graph, "accept")["state"] == "requested"
    complete(svc, graph, "accept")
    assert svc.status(run_id=graph)["state"] == "completed"


@pytest.mark.parametrize("now", [1500, 2000])
def test_owner_restart_does_not_extend_live_or_exact_deadline(service, now):
    svc, _, clock = service
    graph, actor = launch(svc)
    first = row(svc, graph)
    clock[0] = now
    restart(svc, graph, actor)
    svc._tick()
    current = row(svc, graph)
    assert current["requestId"] != first["requestId"]
    assert current["deadlineMs"] == first["deadlineMs"]
    assert clocks(svc, graph) == [("_deadline.implement", 2000, "implement")]
    clock[0] = 2001
    svc._tick()
    assert svc.status(run_id=graph)["state"] == "held"


@pytest.mark.parametrize(("case", "code"), [
    ("absolute", "WORKFLOW_DEADLINE_EXPIRED"),
    ("mixed", "WORKFLOW_DEADLINE_EXPIRED"),
    ("legacy", "WORKFLOW_DEADLINE_EXPIRED"),
    ("cap", "WORKFLOW_DEADLINE_EXPIRED"),
    ("missing-spec", "WORKFLOW_ARTIFACT_UNAVAILABLE"),
    ("changed-spec", "WORKFLOW_ARTIFACT_CHANGED"),
    ("not-owner", "WORKFLOW_NOT_OWNER"),
    ("closed", "PAC_GRAPH_CLOSED"),
])
def test_irrecoverable_or_unauthorized_restart_is_atomic(service, case, code):
    svc, sender, clock = service
    extra = [{"id": "other", "task": "other", "worker": "owned", "deadline_ms": 2000}]
    graph, actor = launch(
        svc, deadline=2000 if case == "absolute" else None, extra=extra if case == "mixed" else (),
        cap=3000 if case == "cap" else None,
        policy="terminate" if case == "closed" else "hold",
    )
    clock[0] = 2001
    svc._tick()
    if case == "legacy":
        change(svc, "UPDATE workflow_nodes SET timeout_ms=NULL WHERE graph_id=?", (graph,))
    if case.endswith("-spec"):
        with closing(PacGraphStore(svc.database, read_only=True)) as store:
            path = Path(store._db.execute(
                "SELECT specification_ref FROM workflow_graphs WHERE graph_id=?", (graph,),
            ).fetchone()[0])
        if case == "missing-spec":
            path.unlink()
        else:
            path.write_bytes(path.read_bytes() + b" ")
    clock[0] = 3500
    snapshot = svc.status(run_id=graph)
    existing, sent = clocks(svc, graph), len(sender.messages)
    with pytest.raises(WorkflowServiceError) as refused:
        restart(svc, graph, actor, "user:other" if case == "not-owner" else USER)
    assert refused.value.code == code
    assert svc.status(run_id=graph) == snapshot
    assert clocks(svc, graph) == existing
    assert len(sender.messages) == sent


def test_explicit_rearm_is_bounded_by_parent_and_expires_again(service):
    svc, _, clock = service
    graph, actor = launch(svc, cap=3800)
    clock[0] = 2001
    svc._tick()
    clock[0] = 3500
    restart(svc, graph, actor)
    svc._tick()
    assert row(svc, graph)["state"] == "requested"
    assert row(svc, graph)["deadlineMs"] == 3800
    assert clocks(svc, graph) == [("_deadline.implement", 3800, "implement")]
    clock[0] = 3801
    svc._tick()
    assert svc.status(run_id=graph)["state"] == "cancelled"


def test_rearm_waits_for_replacement_worker_before_starting_the_clock(service, tmp_path):
    svc, sender, clock = service
    graph = start(svc, [{"id": "implement", "task": "implement", "timeout": "1s"}], policy="hold")
    runtime = Runtime()
    with closing(PacGraphStore(svc.database)) as store:
        coordinator = ActorCoordinator(
            store, runtime, daemon_epoch="test", resolver=FileLaunchResolver(tmp_path), clock=svc.clock,
        )
        coordinator.reconcile_all()
        svc._tick()
        original = row(svc, graph)
        actor = original["actorNode"]
        assert original["state"] == "requested" and original["deadlineMs"] == 2000
        clock[0] = 2001
        svc._tick()
        assert row(svc, graph)["reasonRef"] == "pac:deadline-expired"
        before = len(sender.messages)
        restart(svc, graph, actor)
        svc._tick()
        assert row(svc, graph)["state"] == "pending"
        assert row(svc, graph)["deadlineMs"] is None
        assert len(sender.messages) == before
        coordinator.reconcile_all()
        assert len(runtime.stops) == 1
        clock[0] = 8000
        svc._tick()
        assert row(svc, graph)["state"] == "pending"
        assert clocks(svc, graph) == []
        assert len(sender.messages) == before
        coordinator.reconcile_all()
        assert len(runtime.starts) == 2
        svc._tick()
        current = row(svc, graph)
        assert current["state"] == "requested"
        assert current["requestId"] != original["requestId"]
        assert current["deadlineMs"] == 9000
        assert len(sender.messages) == before + 1
        complete(svc, graph, "implement")
        assert svc.status(run_id=graph)["state"] == "completed"


def test_only_the_expired_clock_of_a_shared_worker_is_rearmed(service):
    svc, _, clock = service
    graph, actor = launch(svc, extra=[
        {"id": "still-live", "task": "ongoing", "worker": "owned", "timeout": "5s"},
        {"id": "finished", "task": "earlier", "worker": "owned", "timeout": "1s"},
    ])
    complete(svc, graph, "finished")
    finished = row(svc, graph, "finished")
    live = row(svc, graph, "still-live")
    clock[0] = 2001
    svc._tick()
    restart(svc, graph, actor)
    svc._tick()
    assert row(svc, graph)["deadlineMs"] == 3001
    assert row(svc, graph, "finished") == finished
    assert row(svc, graph, "still-live")["deadlineMs"] == live["deadlineMs"] == 6000
    assert row(svc, graph, "still-live")["requestId"] != live["requestId"]
    assert len(clocks(svc, graph)) == 3


def test_pruned_request_is_rearmable_but_cannot_fail_the_replacement(service):
    svc, _, clock = service
    graph, actor = launch(svc)
    original, message = row(svc, graph), bound_message(svc)
    clock[0] = 2001
    assert svc.record_request_pruned(message_id=message, recipient=original["owner"])
    svc._tick()
    assert row(svc, graph)["reasonRef"] == "pac:request-expired"
    restart(svc, graph, actor)
    svc._tick()
    current = row(svc, graph)
    assert current["state"] == "requested"
    assert current["deadlineMs"] == 3001
    assert not svc.record_request_pruned(message_id=message, recipient=original["owner"])
    assert row(svc, graph) == current


def test_restart_cannot_rearm_a_failure_from_a_different_cause(service):
    svc, _, clock = service
    graph, actor = launch(svc)
    svc.record_harness_outcome(
        message_id=bound_message(svc), recipient=row(svc, graph)["owner"],
        failed=True, failure_code="HARNESS_TURN_FAILED",
    )
    svc._tick()
    before = row(svc, graph)
    assert before["reasonRef"] == "harness:HARNESS_TURN_FAILED"
    clock[0] = 2100
    with pytest.raises(WorkflowServiceError) as refused:
        restart(svc, graph, actor)
    assert refused.value.code == "WORKFLOW_DEADLINE_EXPIRED"
    assert row(svc, graph) == before


@pytest.mark.parametrize("reported", ["pac:deadline-expired", "pac:request-expired"])
def test_explicit_failure_text_does_not_prove_expiry(service, reported):
    svc, _, clock = service
    graph, actor = launch(svc)
    original = row(svc, graph)
    clock[0] = 1500
    svc.fail(
        graph_id=graph, node_id="implement", actor=original["owner"],
        request_id=original["requestId"], reason_ref=reported,
    )
    svc._tick()
    assert row(svc, graph)["reasonRef"] == reported
    clock[0] = 2001
    with pytest.raises(WorkflowServiceError) as refused:
        restart(svc, graph, actor)
    assert refused.value.code == "WORKFLOW_DEADLINE_EXPIRED"
    assert row(svc, graph)["requestId"] == original["requestId"]
    assert row(svc, graph)["deadlineMs"] == 2000


def test_restart_refuses_non_workflow_actor(service):
    svc, _, _ = service
    with closing(PacGraphStore(svc.database)) as store:
        graph = create_graph(store, name="other", created_by=USER)["graphId"]
        add_node(
            store, svc.database.parent, graph_id=graph, node_id="actor", owner=USER,
            brief_ref="brief#worker", kind="actor", actor_name="other-worker",
            launch_ref="launch/worker.yaml", expect_version=1,
        )
    with pytest.raises(WorkflowServiceError) as refused:
        restart(svc, graph, "actor")
    assert refused.value.code == "WORKFLOW_NOT_FOUND"


def test_roster_mismatch_is_detected_before_any_restart_writes(service):
    svc, _, clock = service
    graph, actor = launch(svc)
    clock[0] = 2001
    svc._tick()
    change(svc, "UPDATE nodes SET launch_ref='wrong' WHERE graph_id=? AND node_id=?", (graph, actor))
    with closing(PacGraphStore(svc.database, read_only=True)) as store:
        sql = "SELECT * FROM workflow_nodes WHERE graph_id=?"
        snapshot = store._db.execute(sql, (graph,)).fetchall()
        with pytest.raises(WorkflowServiceError) as refused:
            restart(svc, graph, actor)
        assert refused.value.code == "WORKFLOW_WORKER_RECEIPT_MISMATCH"
        assert store._db.execute(sql, (graph,)).fetchall() == snapshot
        assert clocks(svc, graph) == [("_deadline.implement", 2000, "implement")]


@pytest.mark.parametrize("case", ["lost", "pending", "failed-replacement"])
def test_owner_can_recover_after_worker_loss_or_late_stop(service, tmp_path, case):
    svc, _, clock = service
    graph = start(svc, [{"id": "implement", "task": "implement", "timeout": "1s"}], policy="hold")
    runtime = Runtime()
    with closing(PacGraphStore(svc.database)) as store:
        coordinator = ActorCoordinator(
            store, runtime, daemon_epoch="test", resolver=FileLaunchResolver(tmp_path), clock=svc.clock,
        )
        coordinator.reconcile_all()
        svc._tick()
        initial = row(svc, graph)
        actor = initial["actorNode"]
        assert initial["deadlineMs"] == 2000
        if case == "pending":
            clock[0] = 1999
            restart(svc, graph, actor)
            svc._tick()
            assert row(svc, graph)["requestId"] is None
        clock[0] = 2001
        svc._tick()
        assert row(svc, graph)["reasonRef"] == "pac:deadline-expired"
        if case != "pending":
            runtime.running.clear()
            coordinator.reconcile_all()
            assert store._db.execute(
                "SELECT count(*) FROM journal WHERE graph_id=? AND type='actor_lost'", (graph,),
            ).fetchone()[0] == 1
        restart(svc, graph, actor)
        svc._tick()
        assert row(svc, graph)["state"] == "pending"
        if case == "failed-replacement":
            def rejected(*args, **kwargs):
                raise RuntimeError("fixture replacement failed")

            runtime.start = rejected
        coordinator.reconcile_all()
        if case == "pending":
            coordinator.reconcile_all()
        clock[0] = 3000
        svc._tick()
        current = row(svc, graph)
        if case == "failed-replacement":
            assert current["state"] == "failed"
            assert current["reasonRef"] == "pac:launch_failed"
        else:
            assert current["state"] == "requested"
            assert current["deadlineMs"] == 4000
            assert current["requestId"] != initial["requestId"]
            complete(svc, graph, "implement")
            assert svc.status(run_id=graph)["state"] == "completed"


def test_repeat_while_worker_is_starting_keeps_the_inflight_operation(service, tmp_path):
    svc, _, clock = service
    graph = start(svc, [{"id": "implement", "task": "implement", "timeout": "1s"}], policy="hold")
    runtime = Runtime()
    with closing(PacGraphStore(svc.database)) as store:
        coordinator = ActorCoordinator(
            store, runtime, daemon_epoch="test", resolver=FileLaunchResolver(tmp_path), clock=svc.clock,
        )
        coordinator.reconcile_all()
        svc._tick()
        actor = row(svc, graph)["actorNode"]
        clock[0] = 2001
        svc._tick()
        restart(svc, graph, actor)
        coordinator.reconcile_all()
        query = (
            "SELECT operation_id,identity_marker,effect_id FROM actor_activations "
            "WHERE graph_id=? AND node_id=? AND op='pending' AND desired='up'"
        )
        intent = store._db.execute(query, (graph, actor)).fetchone()
        assert intent is not None
        restart(svc, graph, actor)
        assert store._db.execute(query, (graph, actor)).fetchone() == intent
        coordinator.reconcile_all()
        svc._tick()
        assert len(runtime.starts) == 2
        assert row(svc, graph)["state"] == "requested"
