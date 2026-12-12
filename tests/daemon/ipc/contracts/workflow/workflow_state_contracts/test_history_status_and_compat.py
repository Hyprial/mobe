"""Historic archive status, history-list compatibility, and prefix narrowing."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import PAC_PRINCIPAL_UNVERIFIED
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.golden.app import (
    ALPHA,
    BETA,
    OWNER_USER,
    GoldenDaemon,
    golden_daemon as golden_daemon,
)

from .support import (
    STATE_METHODS,
    caller_claims,
    seed_full_legacy_archive,
    seed_minimal_legacy_archive,
    sqlite_db,
    wire,
)

UNKNOWN_HISTORY_NAMES = (
    "workflow.history.bogus",
    "workflow.history.otherlist",
    "workflow.history.list.extra",
    "workflow.history.status.extra",
)


def test_real_history_status_producer_control_full_cutover_and_terminal_archive(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    seed_full_legacy_archive(app.state_dir)

    active = app._ipc_workflow_status_group(
        "workflow.history.status",
        {"actor": OWNER_USER, "runId": "legacy-active"},
    )
    assert active["runId"] == "legacy-active"
    assert active["backend"] == "legacy-archive"
    assert active["readOnly"] is True
    assert active["state"] == "cancelled"
    assert active["priorState"] == "running"
    assert (
        active["cutoverReason"]
        == "unfinished tracking terminated without replay"
    )
    assert active["yaml_text"] == "version: 1\nname: active-flow\n"
    assert active["nonce"] == "nonce-active"
    assert active["createdAtMs"] == 1_700_000_001_000
    assert active["targets"][0]["conversationId"] == "conv-active"
    assert active["targets"][0]["replyExcerpt"] == "partial result"
    assert active["targets"][0]["deadlineMs"] == 1_700_000_100_000
    assert active["targets"][0]["extendCount"] == 1
    assert active["deliveries"] == [
        {
            "deliveryId": "msg-active-1",
            "actor": BETA,
            "targetRef": "work",
        }
    ]

    owner_done = app._ipc_workflow_status_group(
        "workflow.history.status",
        {"actor": OWNER_USER, "runId": "legacy-done"},
    )
    alpha_done = app._ipc_workflow_status_group(
        "workflow.history.status",
        {**caller_claims("alpha"), "runId": "legacy-done"},
    )
    assert owner_done == alpha_done
    assert owner_done["state"] == "completed"
    assert owner_done["priorState"] == "completed"
    assert owner_done["cutoverReason"] is None
    assert owner_done["deliveries"] == [
        {
            "deliveryId": "msg-done-1",
            "actor": ALPHA,
            "targetRef": "work",
        }
    ]

    for foreign_params in (
        {**caller_claims("alpha"), "runId": "legacy-active"},
        {**caller_claims("beta"), "runId": "legacy-done"},
    ):
        with pytest.raises(DaemonRequestError) as denied:
            app._ipc_workflow_status_group(
                "workflow.history.status", dict(foreign_params)
            )
        assert denied.value.code == "WORKFLOW_NOT_FOUND"
        assert denied.value.data is None


def test_real_history_status_registered_matches_producer_for_cutover_and_minimal(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    seed_full_legacy_archive(app.state_dir)

    for params in (
        {"actor": OWNER_USER, "runId": "legacy-active"},
        {"actor": OWNER_USER, "runId": "legacy-done"},
        {**caller_claims("alpha"), "runId": "legacy-done"},
    ):
        expected = app._ipc_workflow_status_group(
            "workflow.history.status", dict(params)
        )
        assert (
            METHOD_REGISTRY.invoke(app, "workflow.history.status", params)
            == expected
        )
        assert app.handle("workflow.history.status", params) == expected


def test_real_history_status_minimal_and_dynamic_sqlite_scalars_registered(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    seed_minimal_legacy_archive(
        app.state_dir,
        rows=[
            ("dyn", None, None, OWNER_USER, "legacy-time", 1.5),
        ],
    )
    params = {"actor": OWNER_USER, "runId": "dyn"}
    expected = app._ipc_workflow_status_group(
        "workflow.history.status", dict(params)
    )
    assert expected["name"] is None
    assert expected["state"] is None
    assert expected["createdAtMs"] == "legacy-time"
    assert expected["finished_at_ms"] == 1.5
    assert expected["targets"] == []
    assert expected["deliveries"] == []
    assert expected["priorState"] is None
    assert expected["cutoverReason"] is None

    assert (
        METHOD_REGISTRY.invoke(app, "workflow.history.status", params)
        == expected
    )
    assert app.handle("workflow.history.status", params) == expected


def test_real_history_status_archive_errors_and_error_data_control_and_registered(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None

    missing_params = {"actor": OWNER_USER, "runId": "absent"}
    with pytest.raises(DaemonRequestError) as absent_producer:
        app._ipc_workflow_status_group(
            "workflow.history.status", dict(missing_params)
        )
    assert absent_producer.value.code == "WORKFLOW_NOT_FOUND"
    assert str(absent_producer.value) == "legacy workflow not found"
    assert absent_producer.value.data is None

    with pytest.raises(DaemonRequestError) as absent_registered:
        METHOD_REGISTRY.invoke(app, "workflow.history.status", missing_params)
    assert absent_registered.value.code == "WORKFLOW_NOT_FOUND"
    assert absent_registered.value.data is None

    with sqlite_db(app.state_dir / "workflows.sqlite3") as db:
        db.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")

    with pytest.raises(DaemonRequestError) as empty_producer:
        app._ipc_workflow_status_group(
            "workflow.history.status", dict(missing_params)
        )
    assert empty_producer.value.code == "WORKFLOW_NOT_FOUND"
    assert (
        str(empty_producer.value)
        == "legacy workflow not found or not owned by caller"
    )
    assert empty_producer.value.data is None

    with pytest.raises(DaemonRequestError) as empty_registered:
        METHOD_REGISTRY.invoke(app, "workflow.history.status", missing_params)
    assert empty_registered.value.code == "WORKFLOW_NOT_FOUND"
    assert empty_registered.value.data is None

    with pytest.raises(DaemonRequestError) as unauth_registered:
        METHOD_REGISTRY.invoke(app, "workflow.history.status", {})
    assert unauth_registered.value.code == PAC_PRINCIPAL_UNVERIFIED
    assert unauth_registered.value.data == {
        "cause": ipc_errors.CALLER_NOT_AUTHORIZED
    }


def test_real_history_status_corrupt_archive_and_prior_json_wire_errors_control(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    archive = app.state_dir / "workflows.sqlite3"
    archive.write_bytes(b"not a sqlite database")

    corrupt_status = wire(
        app,
        "workflow.history.status",
        {"actor": OWNER_USER, "runId": "legacy-active"},
    )
    assert corrupt_status["error"]["code"] == ipc_errors.DAEMON_ERROR
    assert "data" not in corrupt_status["error"]

    corrupt_list = wire(app, "workflow.history.list", {"actor": OWNER_USER})
    assert corrupt_list["error"]["code"] == ipc_errors.DAEMON_ERROR
    assert "data" not in corrupt_list["error"]

    archive.unlink()
    seed_minimal_legacy_archive(
        app.state_dir,
        rows=[("broken-prior", "n", "cancelled", OWNER_USER, 1, 2)],
    )
    with sqlite_db(archive) as db:
        db.execute(
            "CREATE TABLE pac_prior_states("
            "table_name TEXT, row_key TEXT, prior_json TEXT)"
        )
        db.execute(
            "INSERT INTO pac_prior_states VALUES ('runs', '1', '{broken')"
        )
    malformed_prior = wire(
        app,
        "workflow.history.status",
        {"actor": OWNER_USER, "runId": "broken-prior"},
    )
    assert malformed_prior["error"]["code"] == ipc_errors.DAEMON_ERROR
    assert "data" not in malformed_prior["error"]


def test_already_registered_history_list_compatibility_control(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    assert METHOD_REGISTRY.get("workflow.history.list") is not None

    assert METHOD_REGISTRY.invoke(
        app, "workflow.history.list", {"actor": OWNER_USER}
    ) == {"runs": []}

    seed_full_legacy_archive(app.state_dir)
    owner_params = {"actor": OWNER_USER}
    expected_owner = app._ipc_workflow_status_group(
        "workflow.history.list", dict(owner_params)
    )
    registered_owner = METHOD_REGISTRY.invoke(
        app, "workflow.history.list", owner_params
    )
    handled_owner = app.handle("workflow.history.list", owner_params)
    assert registered_owner == expected_owner == handled_owner
    assert [row["runId"] for row in registered_owner["runs"]] == [
        "legacy-done",
        "legacy-active",
    ]

    limited = METHOD_REGISTRY.invoke(
        app, "workflow.history.list", {"actor": OWNER_USER, "limit": 1}
    )
    assert [row["runId"] for row in limited["runs"]] == ["legacy-done"]

    alpha_rows = METHOD_REGISTRY.invoke(
        app, "workflow.history.list", caller_claims("alpha")
    )["runs"]
    assert [row["runId"] for row in alpha_rows] == ["legacy-done"]

    invalid = wire(app, "workflow.history.list", [])
    assert invalid["error"]["code"] == ipc_errors.INVALID_ARGUMENT
    assert invalid["error"]["message"] == "params must be an object"


@pytest.mark.parametrize("unknown", UNKNOWN_HISTORY_NAMES)
def test_unknown_history_names_are_refused_by_dispatch_and_registry(
    golden_daemon: Callable[..., GoldenDaemon],
    unknown: str,
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    seed_full_legacy_archive(app.state_dir)
    params = {"actor": OWNER_USER, "runId": "legacy-active"}

    with pytest.raises(DaemonRequestError) as handled:
        app.handle(unknown, dict(params))
    assert handled.value.code == ipc_errors.METHOD_NOT_FOUND

    with pytest.raises(DaemonRequestError) as registry_call:
        METHOD_REGISTRY.invoke(app, unknown, params)
    assert registry_call.value.code == ipc_errors.METHOD_NOT_FOUND


def test_existing_golden_manifest_pins_the_workflow_state_methods_control() -> (
    None
):
    root = Path(__file__).resolve().parents[4] / "golden" / "snapshots"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    for method in (*STATE_METHODS, "workflow.history.list"):
        entry = manifest["methods"][method]
        assert entry["covered"] is True, method
        assert "control/workflows-live" in entry["scenarios"], method
        assert "control/workflows" in entry["scenarios"], method
