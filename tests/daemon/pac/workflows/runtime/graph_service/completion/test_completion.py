import pytest
from mobe.error.pac import PacError
from mobe.core.domain.pac.graphs.reactor import PacReactor
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.domain.pac.workflows.outputs import MAX_WORKFLOW_OUTPUT_TEXT_BYTES

from ..support import (
    AGENT,
    USER,
    bound_message,
    complete,
    service as service,
    start,
)
from tests.support.pac import load_authored_workflow


def test_failure_inline_output_survives_reopen_and_reaches_graph_sender(service):
    from types import SimpleNamespace

    from mobe.core.domain.messaging.dispatch.workflow_observation import observe_node

    svc, sender, _ = service
    graph = start(
        svc,
        [{"id": "review", "task": "review it", "owner": AGENT}],
        policy="hold",
    )
    svc._tick()
    request = svc.status(run_id=graph)["nodes"][0]["requestId"]
    verdict = "NEEDS-CHANGES\n1. The durable result is missing."

    svc.fail(
        graph_id=graph,
        node_id="review",
        actor=AGENT,
        request_id=request,
        reason_ref="output:review",
        output_text=verdict,
    )

    reopened = GraphWorkflowService(
        state_dir=svc.database.parent,
        owner="test",
        machine="machine",
        sender=sender,
        clock_ms=svc.clock,
        start_thread=False,
        load_authored=load_authored_workflow,
    )
    try:
        node = reopened.status(run_id=graph)["nodes"][0]
        assert node["outputText"] == verdict
        inspected = observe_node(
            reopened.database,
            reopened.status(run_id=graph),
            node,
            SimpleNamespace(list_progress_events=lambda *args, **kwargs: ()),
            recipient="agent:test:machine:dispatch-coordinator",
            at=2000,
            epoch="test",
        )
        assert inspected["results"]["outputText"] == verdict
    finally:
        reopened.close()
    assert any(
        item["recipient"] == USER and verdict in item["text"]
        for item in sender.messages.values()
    )


def test_interactive_agent_creator_receives_completion_output_not_machine_owner(service):
    svc, sender, _ = service
    creator = "agent:test:machine:interactive-creator"
    graph = svc.start(
        yaml_text=(
            "version: 2\n"
            "name: interactive-creator\n"
            f"nodes: [{{id: work, task: do it, owner: {AGENT}}}]\n"
        ),
        sender=creator,
        operation_key="interactive-creator",
    )["graphId"]
    svc._tick()
    node = svc.status(run_id=graph)["nodes"][0]

    store = PacGraphStore(svc.database)
    try:
        PacReactor(store, clock=svc.clock).set_flag(
            graph,
            "work",
            actor=AGENT,
            expected_request=node["requestId"],
            reason_ref="output:interactive",
            output_text="interactive result",
        )
    finally:
        store.close()
    svc._tick()

    assert svc.status(run_id=graph)["sender"] == creator
    completion = next(
        item for item in sender.messages.values() if "interactive result" in item["text"]
    )
    assert completion["recipient"] == creator
    assert completion["recipient"] != USER


def test_completion_inline_output_is_request_bound_and_not_truncated(service):
    svc, sender, _ = service
    graph = start(svc, [{"id": "work", "task": "do it", "owner": AGENT}])
    svc._tick()
    node = svc.status(run_id=graph)["nodes"][0]
    output = "completed output\n" + ("x" * 4096)
    store = PacGraphStore(svc.database)
    try:
        PacReactor(store, clock=svc.clock).set_flag(
            graph,
            "work",
            actor=AGENT,
            expected_request=node["requestId"],
            reason_ref="output:work",
            output_text=output,
        )
    finally:
        store.close()
    svc._tick()

    assert svc.status(run_id=graph)["nodes"][0]["outputText"] == output
    assert any(
        item["recipient"] == USER and output in item["text"]
        for item in sender.messages.values()
    )


def test_oversized_inline_output_is_refused_without_mutation(service):
    svc, _, _ = service
    graph = start(svc, [{"id": "work", "task": "do it", "owner": AGENT}])
    svc._tick()
    node = svc.status(run_id=graph)["nodes"][0]
    store = PacGraphStore(svc.database)
    try:
        with pytest.raises(PacError, match="maximum.*65536"):
            PacReactor(store, clock=svc.clock).set_flag(
                graph,
                "work",
                actor=AGENT,
                expected_request=node["requestId"],
                reason_ref="output:work",
                output_text="x" * (MAX_WORKFLOW_OUTPUT_TEXT_BYTES + 1),
            )
    finally:
        store.close()
    unchanged = svc.status(run_id=graph)["nodes"][0]
    assert unchanged["flag"] is False
    assert "outputText" not in unchanged


def test_stale_completion_is_refused_after_upstream_aba_even_before_tick(service):
    svc, _, _ = service
    graph = start(
        svc,
        [
            {"id": "a", "task": "a", "owner": AGENT},
            {"id": "b", "task": "b", "owner": AGENT, "after": ["a"]},
        ],
        policy="hold",
    )
    svc._tick()
    complete(svc, graph, "a")
    old_request = next(
        n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == "b"
    )["requestId"]
    store = PacGraphStore(svc.database)
    try:
        reactor = PacReactor(store, clock=svc.clock)
        reactor.reset_flag(graph, "a", actor=AGENT)
        with pytest.raises(PacError, match="currently requested"):
            reactor.set_flag(
                graph,
                "b",
                actor=AGENT,
                expected_request=old_request,
                output_text="stale output",
            )
        svc._tick()
        complete(svc, graph, "a")
        with pytest.raises(PacError, match="currently requested"):
            reactor.set_flag(graph, "b", actor=AGENT, expected_request=old_request)
        fresh = next(
            n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == "b"
        )["requestId"]
        assert fresh != old_request
        assert "outputText" not in next(
            n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == "b"
        )
    finally:
        store.close()


def test_flag_without_request_cannot_bypass_workflow_completion_fence(service):
    svc, _, _ = service
    graph = start(svc, [{"id": "a", "task": "a", "owner": AGENT}])
    svc._tick()
    store = PacGraphStore(svc.database)
    try:
        with pytest.raises(PacError) as error:
            PacReactor(store, clock=svc.clock).set_flag(graph, "a", actor=AGENT)
        assert error.value.code == "WORKFLOW_REQUEST_STALE"
        assert store.node(graph, "a").flag is False
    finally:
        store.close()


def test_transitive_stale_approval_cannot_authorize_downstream_completion(service):
    svc, _, _ = service
    graph = start(
        svc,
        [
            {"id": "a", "task": "a", "owner": AGENT},
            {"id": "b", "task": "review a", "owner": AGENT, "after": ["a"]},
            {"id": "c", "task": "accept b", "owner": AGENT, "after": ["b"]},
        ],
    )
    svc._tick()
    complete(svc, graph, "a")
    complete(svc, graph, "b")
    old = next(n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == "c")[
        "requestId"
    ]
    store = PacGraphStore(svc.database)
    try:
        reactor = PacReactor(store, clock=svc.clock)
        reactor.reset_flag(graph, "a", actor=AGENT)
        with pytest.raises(PacError) as error:
            reactor.set_flag(graph, "c", actor=AGENT, expected_request=old)
        assert error.value.code == "WORKFLOW_REQUEST_STALE"
        svc._tick()
        complete(svc, graph, "a")
        snapshot = svc.status(run_id=graph)
        assert snapshot["state"] == "running"
        assert (
            next(n for n in snapshot["nodes"] if n["nodeId"] == "b")["state"] == "stale"
        )
        assert (
            next(n for n in snapshot["nodes"] if n["nodeId"] == "c")["state"]
            == "pending"
        )
        reactor.reset_flag(graph, "b", actor=AGENT)
        svc._tick()
        complete(svc, graph, "b")
        fresh = next(
            n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == "c"
        )["requestId"]
        assert fresh != old
        complete(svc, graph, "c")
        assert svc.status(run_id=graph)["state"] == "completed"
    finally:
        store.close()


def _node(svc, graph, name):
    return next(n for n in svc.status(run_id=graph)["nodes"] if n["nodeId"] == name)


def _hand_in(svc, graph, name, actor, request_id, **result):
    store = PacGraphStore(svc.database)
    try:
        PacReactor(store, clock=svc.clock).set_flag(
            graph, name, actor=actor, expected_request=request_id, **result)
    finally:
        store.close()


def _sent_back(service, *, policy="terminate", late=0):
    """plan, build and review are done; then reject sends build back."""

    svc, _sender, clock = service
    graph = start(
        svc,
        [
            {"id": "plan", "task": "plan", "owner": AGENT},
            {"id": "build", "task": "build", "owner": AGENT, "after": ["plan"]},
            {"id": "review", "task": "review", "owner": USER, "kind": "approval", "after": ["build"]},
            {"id": "reject", "task": "request rework", "owner": USER, "kind": "approval",
             "after": ["review"], "timeout": "3h"},
            {"id": "accept", "task": "accept", "owner": USER, "kind": "end", "after": ["review"], "timeout": "3h"},
        ],
        policy=policy,
        edges=[{"from": "reject", "to": "build", "kind": "back"}],
    )
    svc._tick()
    complete(svc, graph, "plan")
    old = _node(svc, graph, "build")["requestId"]
    complete(svc, graph, "build")
    complete(svc, graph, "review")
    clock[0] += late
    complete(svc, graph, "reject")
    svc._tick()
    return graph, old


def test_back_edge_resets_only_the_returned_step_and_asks_again(service):
    svc, sender, _clock = service
    graph, old = _sent_back(service)

    [rework] = [m["text"] for m in sender.messages.values()
                if "Explicit rework" in m["text"] and m["recipient"] == AGENT]
    assert "mobe workflow reset" not in rework
    assert 0 < rework.index("workflow_complete tool") < rework.index("mobe workflow inspect")
    build = _node(svc, graph, "build")
    assert build["state"] == "requested" and build["requestId"] != old
    store = PacGraphStore(svc.database)
    try:
        assert {name: store.node(graph, name).flag for name in ("plan", "build", "review", "reject")} == {
            "plan": True, "build": False, "review": True, "reject": True}
    finally:
        store.close()

    with pytest.raises(PacError) as late:
        _hand_in(svc, graph, "build", AGENT, old, reason_ref="late")
    assert late.value.code == "WORKFLOW_OUTCOME_CONFLICT"
    _hand_in(svc, graph, "build", AGENT, old, reason_ref="result:test")
    assert _node(svc, graph, "build") == build


def test_back_edge_does_not_start_another_round_by_itself(service):
    svc, sender, _clock = service
    graph, _old = _sent_back(service)
    complete(svc, graph, "build")
    count = len(sender.messages)
    for _ in range(3):
        svc._tick()
    assert len(sender.messages) == count
    assert svc.status(run_id=graph)["state"] == "running"


def test_a_returned_step_is_redone_reviewed_again_and_the_workflow_completes(service):
    svc, sender, clock = service
    graph, _old = _sent_back(service)
    complete(svc, graph, "build")
    assert {name: _node(svc, graph, name)["state"] for name in ("review", "reject", "accept")} == {
        "review": "stale", "reject": "stale", "accept": "pending"}

    store = PacGraphStore(svc.database)
    try:
        reactor = PacReactor(store, clock=svc.clock)
        with pytest.raises(PacError) as refused:
            reactor.reset_flag(graph, "review", actor=AGENT)
        assert refused.value.code == "PAC_FLAG_NOT_OWNER"
        before = set(sender.messages)
        reactor.reset_flag(graph, "review", actor=USER)
    finally:
        store.close()
    svc._tick()
    [again] = [m for key, m in sender.messages.items() if key not in before]
    assert again["recipient"] == USER and again["text"].startswith("review")
    complete(svc, graph, "review")
    complete(svc, graph, "accept")
    assert svc.status(run_id=graph)["state"] == "completed"


def test_a_step_returned_after_its_deadline_fails_and_says_so(service):
    svc, sender, _clock = service
    graph, _old = _sent_back(service, policy="hold", late=2 * 3_600_000)
    build = _node(svc, graph, "build")
    assert (build["state"], build["reasonRef"]) == ("failed", "pac:deadline-expired")
    assert any(m["recipient"] == USER and "node build failed: pac:deadline-expired" in m["text"]
               for m in sender.messages.values())


def test_native_completed_turn_is_not_completion_and_failed_turn_does_not_retry(
    service,
):
    svc, sender, _ = service
    graph = start(svc, [{"id": "work", "task": "work", "owner": AGENT}])
    svc._tick()
    message = bound_message(svc)
    assert svc.record_harness_outcome(message_id=message, recipient=AGENT, failed=False)
    assert svc.status(run_id=graph)["state"] == "running"
    assert not svc.status(run_id=graph)["nodes"][0]["flag"]
    assert svc.record_harness_outcome(
        message_id=message,
        recipient=AGENT,
        failed=True,
        failure_code="PROVIDER_AUTHENTICATION_FAILED",
    )
    svc._tick()
    assert svc.status(run_id=graph)["state"] == "failed"
    count = len(sender.messages)
    svc._tick()
    assert len(sender.messages) == count


def test_node_observation_reads_only_correlated_progress_and_never_completes_work(
    service,
):
    from types import SimpleNamespace
    from mobe.core.domain.messaging.inbox.tracking.progress import ProgressEvent, encode_progress_event
    from mobe.core.domain.messaging.dispatch.workflow_observation import observe_node

    svc, _, _ = service
    graph_id = start(svc, [{"id": "work", "owner": AGENT, "task": "work"}])
    svc._tick()
    snapshot = svc.status(run_id=graph_id)
    node = snapshot["nodes"][0]
    recipient = "agent:test:machine:dispatch-coordinator"
    event = ProgressEvent(
        node["messageId"],
        "pac-" + graph_id,
        AGENT,
        "codex",
        "tool",
        0,
        1000,
        "Read the specification",
    )
    # The fixture sender returns its effect key; the real durable binding is
    # the inbox UUID reserved before IO, so progress uses that binding.
    message_id = bound_message(svc)
    event = ProgressEvent(
        message_id,
        "pac-" + graph_id,
        AGENT,
        "codex",
        "tool",
        0,
        1000,
        "Read the specification",
    )
    valid = SimpleNamespace(
        payload=encode_progress_event(event),
        sender=AGENT,
        recipient=recipient,
        conversation_id="pac-" + graph_id,
    )
    forged = SimpleNamespace(
        payload=valid.payload,
        sender="agent:test:machine:other",
        recipient=recipient,
        conversation_id=valid.conversation_id,
    )
    inbox = SimpleNamespace(
        list_progress_events=lambda *args, **kwargs: (valid, forged)
    )
    result = observe_node(
        svc.database, snapshot, node, inbox, recipient=recipient, at=2000, epoch="test"
    )
    assert [e["summary"] for e in result["progress"]["events"]] == [
        "Read the specification"
    ]
    assert result["requestId"] == node["requestId"]
    assert result["results"]["evidenceRef"] is None
    assert svc.status(run_id=graph_id) == snapshot
