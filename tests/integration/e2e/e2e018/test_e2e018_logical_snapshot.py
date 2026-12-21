from __future__ import annotations

import ast
import importlib.util
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, call

import pytest


SCENARIO = (
    Path(__file__).resolve().parents[4] / 'contract/e2e/run-pac-graph-slice.py'
)


def _load_scenario() -> ModuleType:
    spec = importlib.util.spec_from_file_location("e2e018_scenario", SCENARIO)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_logical_database_digest_ignores_checkpoint_but_detects_row_change(
    tmp_path: Path,
) -> None:
    scenario = _load_scenario()
    database = tmp_path / "graph.sqlite3"

    with closing(sqlite3.connect(database)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        writer.execute("INSERT INTO facts(value) VALUES ('first')")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        writer.execute("INSERT INTO facts(value) VALUES ('second')")
        writer.commit()
        logical_before = scenario.logical_database_digest(database)
        raw_before = database.read_bytes()

        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        raw_after = database.read_bytes()
        logical_after = scenario.logical_database_digest(database)

        assert raw_after != raw_before, "the old raw-byte invariant must fail"
        assert logical_after == logical_before

        writer.execute("INSERT INTO facts(value) VALUES ('third')")
        writer.commit()

    assert scenario.logical_database_digest(database) != logical_after


def test_every_post_flag_assert_has_an_explicit_failure_detail() -> None:
    tree = ast.parse(SCENARIO.read_text(encoding="utf-8"))
    main = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    flag_helper = next(
        candidate
        for node in main.body
        if isinstance(node, ast.With)
        for statement in node.body
        if isinstance(statement, ast.Try)
        for candidate in statement.body
        if isinstance(candidate, ast.FunctionDef) and candidate.name == "flag"
    )
    first_flag_call = min(
        node.lineno
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "flag"
    )
    missing = [
        node.lineno
        for node in ast.walk(main)
        if isinstance(node, ast.Assert)
        and node.lineno > first_flag_call
        and node.msg is None
    ]
    post_flag_helpers = [
        flag_helper,
        *[
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in {"public_events", "workflow_status"}
        ],
    ]
    missing.extend(
        node.lineno
        for helper in post_flag_helpers
        for node in ast.walk(helper)
        if isinstance(node, ast.Assert) and node.msg is None
    )

    assert missing == [], f"post-flag asserts missing failure detail at lines={missing}"


def _notices(monkeypatch, rows, result):
    scenario = _load_scenario()
    clock = Mock()
    clock.monotonic.side_effect = range(20)
    monkeypatch.setattr(scenario, "time", clock)
    monkeypatch.setattr(scenario, "pending_for", Mock(side_effect=rows))
    monkeypatch.setattr(scenario, "run_cli_as", Mock(return_value=(0, result, "")))
    return scenario


def test_settle_only_current_workflow_dispatches(monkeypatch) -> None:
    first = {
        "messageId": "workflow-1", "conversationId": "pac-wf-a", "intent": "request",
        "summary": "brief #build (event 1)",
    }
    untouched = [
        dict(first, messageId="workflow-2", conversationId="pac-wf-b"),
        dict(first, messageId="workflow-3", summary="brief #build-extra"),
        dict(first, messageId="workflow-4", intent="reply"),
    ]
    ack = {"ok": True, "messageId": "workflow-1", "acknowledged": True}
    scenario = _notices(monkeypatch, [untouched, [first, *untouched], untouched, untouched], ack)
    env = {"MOBE_WORKER_SESSION_REF": "session"}
    daemon = object()
    scenario.settle_notices(daemon, "wf-a", "build", "actor", env)
    assert scenario.run_cli_as.call_args_list == [
        call(daemon, env, "message", "ack", "workflow-1", "--from", "actor", "--json")
    ]
    assert scenario.pending_for.call_args_list == [call(daemon, "actor")] * 4


@pytest.mark.parametrize("mid,acknowledged", [("workflow-1", False), ("workflow-2", True)])
def test_settle_rejects_unconfirmed_or_mismatched_ack(monkeypatch, mid, acknowledged) -> None:
    row = {
        "messageId": "workflow-1", "conversationId": "pac-wf-a",
        "intent": "request", "summary": "brief #build",
    }
    result = {"ok": True, "messageId": mid, "acknowledged": acknowledged}
    scenario = _notices(monkeypatch, [[row], [], []], result)
    with pytest.raises(AssertionError, match="workflow-1"):
        scenario.settle_notices(object(), "wf-a", "build", "actor", {})
    assert scenario.run_cli_as.call_count == 1


def test_still_pending_after_ack_does_not_pass_or_resend(monkeypatch) -> None:
    row = {
        "messageId": "workflow-1", "conversationId": "pac-wf-a",
        "intent": "request", "summary": "brief #build",
    }
    ack = {"ok": True, "messageId": "workflow-1", "acknowledged": True}
    scenario = _notices(monkeypatch, [[row]] * 10, ack)
    with pytest.raises(AssertionError, match="still pending"):
        scenario.settle_notices(object(), "wf-a", "build", "actor", {})
    assert scenario.run_cli_as.call_count == 1


@pytest.mark.parametrize(
    "result",
    [
        {"ok": False, "messages": []},
        {"ok": True},
        {"ok": True, "messages": None},
        {"ok": True, "messages": {}},
        {"ok": True, "messages": [None]},
        {"ok": True, "messages": [{}]},
    ],
)
def test_failed_pending_query_never_counts_as_quiet(monkeypatch, result) -> None:
    scenario = _load_scenario()
    monkeypatch.setattr(scenario, "run_cli_as", Mock())
    daemon = Mock()
    daemon.request.return_value = result
    with pytest.raises(AssertionError, match="message.pending.list"):
        scenario.settle_notices(daemon, "wf-a", "build", "actor", {})
    daemon.request.assert_called_once_with("message.pending.list", {"actor": "actor"})
    scenario.run_cli_as.assert_not_called()
