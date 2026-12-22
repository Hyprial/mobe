"""CLI deletion resume against the real organization lifecycle service."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as cli_root_app
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.ipc import _build_service, ipc_org_create
from mobe.core.domain.cells.kinds.org.network.lifecycle import deletion
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.api.request_catalog.registry import _build_registry
from mobe.core.domain.cells.kinds.org.network.state import add_left_org
from mobe.kernel import DaemonRequestError

from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    _OrgApp,
)
from tests.support.org_keys import create_params, org_key

import mobe.cli.runtime.entry  # noqa: F401


ORG = org_key("acme")
UNKNOWN_ORG = org_key("ghost")


@pytest.fixture
def app(tmp_path: Path):
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    yield app
    app.close()


def _journal(app: _OrgApp) -> dict[str, Any]:
    path = app.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _wire_cli(monkeypatch: pytest.MonkeyPatch, app: _OrgApp) -> None:
    monkeypatch.setenv("MOBE_HOME", str(app.mobe_home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(app.state_dir))
    registry = _build_registry()

    def request(method: str, params: Any = None, **_kwargs: Any) -> Any:
        try:
            return registry.invoke(app, method, dict(params or {}))
        except DaemonRequestError as error:
            raise cli_support.CliError(error.code, str(error), error.data) from error

    monkeypatch.setattr(cli_support, "_daemon_request", request)


def _run_delete(selector: str) -> Any:
    return CliRunner().invoke(
        cli_root_app, ["org", "delete", selector, "--yes", "--json"]
    )


def _interrupt_after_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    original = OrgFsDirectoryStore.put_org_meta
    interrupted = False

    def put_org_meta(store, org: str, record: dict[str, Any]) -> None:
        nonlocal interrupted
        original(store, org, record)
        if not interrupted and record.get("state") == "deleted":
            interrupted = True
            raise OrgNetworkError("AUTHORITY_UNREACHABLE", "simulated interruption")

    monkeypatch.setattr(OrgFsDirectoryStore, "put_org_meta", put_org_meta)


def _interrupt_after_journal_write(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp, target: str
) -> None:
    original = deletion._durable_write
    interrupted = False
    journal = app.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    deleted_record = app.mobe_home / "state" / "org" / "deleted-orgs" / f"{ORG}.json"

    def durable_write(path: Path, payload: dict[str, Any]) -> None:
        nonlocal interrupted
        original(path, payload)
        matches = (
            target == "tailnet-pending"
            and path == journal
            and payload.get("phase") == "tailnet-pending"
        ) or (
            target == "cleanup-pending"
            and path == journal
            and payload.get("phase") == "cleanup-pending"
        ) or (target == "deleted-record" and path == deleted_record) or (
            target == "complete"
            and path == journal
            and payload.get("phase") == "complete"
        )
        if matches and not interrupted:
            interrupted = True
            raise OrgNetworkError("AUTHORITY_UNREACHABLE", "simulated interruption")

    monkeypatch.setattr(deletion, "_durable_write", durable_write)


@pytest.mark.parametrize(
    "interrupt_at",
    ["marker", "tailnet-pending", "cleanup-pending", "deleted-record", "complete"],
)
@pytest.mark.parametrize("selector", [ORG, ORG.removeprefix("group-")])
def test_cli_delete_resumes_real_durable_phases(
    monkeypatch: pytest.MonkeyPatch,
    app: _OrgApp,
    interrupt_at: str,
    selector: str,
) -> None:
    created = ipc_org_create(app, create_params(ORG))
    _wire_cli(monkeypatch, app)
    if interrupt_at == "marker":
        _interrupt_after_marker(monkeypatch)
    else:
        _interrupt_after_journal_write(monkeypatch, app, interrupt_at)

    first = _run_delete(selector)

    assert first.exit_code == 1, first.output
    first_journal = _journal(app)
    operation_id = first_journal["operationId"]
    assert first_journal["phase"] in {
        "orgfs-pending",
        "tailnet-pending",
        "cleanup-pending",
        "complete",
    }
    state = json.loads(
        app._runtime.facade.read_text(created["spaceId"], "directory/org.json")[0]
    )
    assert state["state"] == "deleted"

    resumed = _run_delete(selector)
    repeated = _run_delete(selector)

    assert resumed.exit_code == 0, resumed.output
    assert repeated.exit_code == 0, repeated.output
    resumed_payload = json.loads(resumed.stdout)
    repeated_payload = json.loads(repeated.stdout)
    assert resumed_payload["phase"] == "complete"
    assert repeated_payload["phase"] == "complete"
    assert resumed_payload["operationId"] == operation_id
    assert repeated_payload["operationId"] == operation_id
    assert _journal(app)["phase"] == "complete"
    assert _journal(app)["operationId"] == operation_id
    assert app._forwarding_supervisor.tailnets[created["spaceId"]]["closed"] is True


def test_exact_unknown_uuid_is_refused_without_a_journal(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp
) -> None:
    ipc_org_create(app, create_params(ORG))
    _wire_cli(monkeypatch, app)

    result = _run_delete(UNKNOWN_ORG)

    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert payload["code"] == "INVALID_ARGUMENT"
    assert "organization is not active on this home" in payload["error"]
    assert not (
        app.mobe_home / "state" / "org" / "deletions" / f"{UNKNOWN_ORG}.json"
    ).exists()


@pytest.mark.parametrize("state", ["creating", "partial"])
def test_incomplete_org_is_refused_without_a_journal(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp, state: str
) -> None:
    ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(
        ORG, {"state": state}
    )
    _wire_cli(monkeypatch, app)

    result = _run_delete(ORG)

    assert result.exit_code == 1
    assert json.loads(result.stdout)["ok"] is False
    assert not (
        app.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    ).exists()


def test_left_org_is_refused_without_a_journal(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp
) -> None:
    ipc_org_create(app, create_params(ORG))
    add_left_org(app.mobe_home, ORG)
    _wire_cli(monkeypatch, app)

    result = _run_delete(ORG)

    assert result.exit_code == 1
    assert json.loads(result.stdout)["ok"] is False
    assert not (
        app.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    ).exists()


@pytest.mark.parametrize("selector_index", [0, 1])
def test_legacy_uuid_selectors_keep_migration_guidance(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp, selector_index: int
) -> None:
    created = _build_service(app).create("group-legacy")
    space_id = created["spaceId"]
    selectors = [space_id, f"group-{space_id}"]
    _wire_cli(monkeypatch, app)

    result = _run_delete(selectors[selector_index])

    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert payload["code"] == "INVALID_ARGUMENT"
    assert "organization key does not match its UUID" in payload["error"]
    assert any("Legacy keys require migration." in notice for notice in payload["data"]["notices"])
    assert not (
        app.mobe_home / "state" / "org" / "deletions" / f"group-{space_id}.json"
    ).exists()


@pytest.mark.parametrize(
    "selector",
    ["name:Test organization", "Test organization", f"id:{ORG.removeprefix('group-')[:8]}"],
)
def test_non_uuid_selectors_do_not_resume_deleted_org(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp, selector: str
) -> None:
    ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(ORG, {"state": "deleted"})
    _wire_cli(monkeypatch, app)

    result = _run_delete(selector)

    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert payload["code"] == "INVALID_ARGUMENT"
    assert "full organization UUID" in payload["error"]
    assert not (
        app.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    ).exists()


def test_deleted_org_on_non_authority_is_refused_without_a_journal(
    monkeypatch: pytest.MonkeyPatch, app: _OrgApp
) -> None:
    created = ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(
        ORG, {"state": "deleted"}
    )
    other = _OrgApp(
        app.mobe_home.parent,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-z",
        device_uid=ALICE_DEVICE_UID.replace("a", "c"),
        runtime=app._runtime,
        sidecar=app._forwarding_supervisor.for_device(ALICE_OWNER, "node-z"),
    )
    try:
        _wire_cli(monkeypatch, other)
        result = _run_delete(ORG)
    finally:
        other.close()

    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "AUTHORITY_REQUIRED"
    assert not (
        other.mobe_home / "state" / "org" / "deletions" / f"{ORG}.json"
    ).exists()
    assert not app._forwarding_supervisor.tailnets[created["spaceId"]].get("closed")
