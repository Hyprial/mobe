"""Expansion preview contracts with the real PAC graph store and producer."""
from mobe.core.app.actor_custody import standalone_actor_host_registry

import json

import pytest

from mobe.identity import PacError
from tests.support.golden.app import golden_daemon as golden_daemon

import mobe.core.domain.pac.graphs.authority.expansion as expansion_authority
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.integration.pac.expansion.support import (
    PLANNER,
    assert_expansion_unpublished,
    child_document,
    parent_graph,
)
from tests.integration.pac.expansion.test_e2e import _PreviewApplication
from tests.support.pac import load_authored_workflow


@pytest.fixture
def local_expansion(tmp_path):
    store, graph_id, _token, home, _work_root, _base_oid = parent_graph(tmp_path, child_nodes=1)
    database = store.path
    store.close()
    service = GraphWorkflowService(
        state_dir=database.parent, owner="test", machine="machine",
        sender=NullSender(), start_thread=False, load_authored=load_authored_workflow,
    )
    app = _PreviewApplication(database, home, None)
    app._workflow_service = service
    app._pac_graph_authority = None
    params = {"graphId": graph_id, "nodeId": "planner", "requestId": "request-1",
              "reasonRef": "evidence:b5a", "expansion": child_document(1), "actingPrincipal": "user:forged"}
    try:
        yield app, database, params
    finally:
        assert service.close()


def test_expansion_plan_registry_returns_the_real_preview(local_expansion):
    app, database, complete_params = local_expansion
    graph_id = complete_params["graphId"]
    params = {"graphId": graph_id, "nodeId": "slot", "yaml": complete_params["expansion"]}

    result = METHOD_REGISTRY.invoke(app, "workflow.expansion.plan", params)

    assert result["ok"] is True
    assert result["graphId"] == graph_id
    assert result["nodeId"] == "slot"
    assert result["expansionDigest"]
    assert result["deadlineMs"] > 0
    assert result["plan"]["nodes"][0]["id"] == "work1"
    assert_expansion_unpublished(database, graph_id, complete_params["requestId"])


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("failure", ["policy", "base-resolution", "worktree-identity"])
def test_complete_preserves_preflight_error_data(local_expansion, monkeypatch, registered, failure):
    app, _database, params = local_expansion
    if failure == "policy":
        policy = app.mobe_home / "pac-expansion.json"
        policy.rename(policy.with_suffix(".disabled"))
        expected = ("PAC_EXPANSION_POLICY_UNAVAILABLE", {"field": str(policy), "reason": "unavailable"})
    elif failure == "base-resolution":
        git_dir = app.mobe_home.parent / "repo" / ".git"
        git_dir.rename(git_dir.with_name(".git-disabled"))
        expected = ("PAC_WORKTREE_PREPARE_FAILED", {"stage": "base-resolution"})
    else:
        real_resolve_base = expansion_authority.resolve_base

        def swap_to_symlink_before_resolve(repo, base_ref, *, timeout_s):
            target = repo.with_name("repo-real")
            if not repo.is_symlink():
                repo.rename(target)
                repo.symlink_to(target)
            return real_resolve_base(repo, base_ref, timeout_s=timeout_s)

        monkeypatch.setattr(expansion_authority, "resolve_base", swap_to_symlink_before_resolve)
        expected = ("PAC_WORKTREE_IDENTITY_MISMATCH", {"stage": "base-resolution"})
    with pytest.raises(DaemonRequestError) as caught:
        if registered:
            METHOD_REGISTRY.invoke(app, "workflow.complete", params)
        else:
            app._ipc_workflow_complete_or_fail("workflow.complete", params)
    assert (caught.value.code, caught.value.data) == expected


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("method", ["workflow.expansion.plan", "workflow.complete"])
@pytest.mark.parametrize(
    ("corruption", "expected_code"),
    [
        ("missing", "WORKFLOW_ARTIFACT_UNAVAILABLE"),
        ("changed", "WORKFLOW_ARTIFACT_CHANGED"),
    ],
)
def test_expansion_methods_preserve_spec_artifact_errors(
    local_expansion, registered, method, corruption, expected_code
):
    app, database, complete_params = local_expansion
    spec_path = next((database.parent / "workflow-artifacts").glob("*/specification.json"))
    if corruption == "missing":
        spec_path.unlink()
    else:
        spec_path.write_text("{}", encoding="utf-8")
    if method == "workflow.expansion.plan":
        params = {
            "graphId": complete_params["graphId"],
            "nodeId": "slot",
            "yaml": complete_params["expansion"],
        }
    else:
        params = complete_params
    with pytest.raises(DaemonRequestError) as caught:
        if registered:
            METHOD_REGISTRY.invoke(app, method, params)
        elif method == "workflow.expansion.plan":
            app._ipc_workflow_expansion_plan(params)
        else:
            app._ipc_workflow_complete_or_fail("workflow.complete", params)
    assert (caught.value.code, caught.value.data) == (expected_code, None)


def test_complete_replays_durable_expansion_after_writer_closes(local_expansion, monkeypatch):
    app, database, params = local_expansion
    authority = PacGraphAuthority(database, NullSender(), actor_host_fallback=standalone_actor_host_registry)
    app._pac_graph_authority = authority
    try:
        first = METHOD_REGISTRY.invoke(app, "workflow.complete", params)
    finally:
        assert authority.close()

    replay_app = _PreviewApplication(database, app.mobe_home, None)
    replay_app._workflow_service = app._workflow_service
    replay_app._pac_graph_authority = None
    replay = METHOD_REGISTRY.invoke(replay_app, "workflow.complete", params)
    assert first["actingPrincipal"] == replay["actingPrincipal"] == PLANNER
    assert first["event"] == replay["event"]
    assert first["childGraphId"] == replay["childGraphId"]
    assert first["expansionDigest"] == replay["expansionDigest"]
    assert replay["eventId"] == first["event"]["eventId"]
    assert replay["requestId"] == params["requestId"]
    assert "notifications" in first and "notifications" not in replay

    with pytest.raises(DaemonRequestError) as conflict:
        METHOD_REGISTRY.invoke(replay_app, "workflow.complete", {**params, "reasonRef": "evidence:changed"})
    assert conflict.value.code == "WORKFLOW_OUTCOME_CONFLICT"

    for key in ("actingPrincipal", "childGraphId", "expansionDigest"):
        invalid = {name: value for name, value in replay.items() if name != key}
        with monkeypatch.context() as patch:
            patch.setattr(replay_app, "_ipc_workflow_complete_or_fail", lambda *_: invalid)
            with pytest.raises(DaemonRequestError) as rejected:
                METHOD_REGISTRY.invoke(replay_app, "workflow.complete", params)
        assert rejected.value.code == ipc_errors.DAEMON_ERROR


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
def test_invalid_expansion_keeps_structured_producer_error(tmp_path, registered):
    store, graph_id, _token, home, _work_root, _base_oid = parent_graph(tmp_path, child_nodes=1)
    database = store.path
    store.close()
    app = _PreviewApplication(database, home, None)
    app._pac_graph_authority = None
    raw = child_document(1, launch={"harness": "codex", "provider": "other", "model": "gpt-5.6-luna"})
    params = {"graphId": graph_id, "nodeId": "slot", "yaml": raw}
    with pytest.raises(DaemonRequestError) as caught:
        if registered:
            METHOD_REGISTRY.invoke(app, "workflow.expansion.plan", params)
        else:
            app._ipc_workflow_expansion_plan(params)
    assert caught.value.code == "PAC_EXPANSION_INVALID"
    assert caught.value.data == {"field": "nodes[0].launch", "reason": "syntax"}


@pytest.mark.parametrize("registered", [False, True], ids=["legacy-wire", "registry-wire"])
@pytest.mark.parametrize(
    ("case", "code"),
    [("missing", "PAC_EXPANSION_INVALID"), ("unauthorized", "CALLER_NOT_AUTHORIZED"),
     ("stale", "WORKFLOW_REQUEST_STALE"), ("deadline", "WORKFLOW_DEADLINE_EXPIRED")],
)
def test_early_pac_error_survives_ipc_envelope(tmp_path, golden_daemon, monkeypatch, registered, case, code):
    store, graph_id, _token, home, _work_root, _base_oid = parent_graph(tmp_path, child_nodes=1)
    database = store.path
    if case == "stale":
        with store.write() as db:
            db.execute("UPDATE workflow_nodes SET request_id=NULL WHERE graph_id=? AND node_id='planner'", (graph_id,))
    elif case == "deadline":
        with store.write() as db:
            db.execute("UPDATE workflow_nodes SET deadline_ms=1 WHERE graph_id=? AND node_id='planner'", (graph_id,))
    store.close()
    preview = _PreviewApplication(database, home, None)
    if case == "unauthorized":
        monkeypatch.setattr(preview, "_workflow_caller", lambda params: "user:intruder")
        monkeypatch.setattr(preview, "_workflow_creator", lambda source: source)
    params = {"graphId": graph_id, "nodeId": "missing" if case == "missing" else "slot", "yaml": child_document(1)}
    with pytest.raises(PacError) as raw:
        preview._ipc_workflow_expansion_plan(params)
    assert raw.value.code == code
    app = golden_daemon().app
    monkeypatch.setattr(app, "_ipc_workflow_expansion_plan", preview._ipc_workflow_expansion_plan)
    if registered:
        monkeypatch.setattr(app, "_timed_handle", lambda method, params, **kwargs: METHOD_REGISTRY.invoke(app, method, params))
    request = {"version": 1, "id": "b5a", "method": "workflow.expansion.plan", "params": params}
    response = app._response(json.dumps(request).encode())
    assert response["error"]["code"] == raw.value.code
    assert response["error"].get("data") == raw.value.data
