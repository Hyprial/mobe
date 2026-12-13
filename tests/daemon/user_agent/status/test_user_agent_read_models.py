"""Ordinary listings exclude a legacy user agent; explicit inventory lookups retain its record."""

from __future__ import annotations

from pathlib import Path
from threading import current_thread

import pytest

from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from tests.support.user_cell.retained import install_retained_user_agent
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.golden.app import ALPHA, OWNER_TARGET, OWNER_USER, golden_daemon as golden_daemon


def _ensured(tmp_path: Path, *, plain: bool = True):  # type: ignore[no-untyped-def]
    app = application(tmp_path)
    install_retained_user_agent(app)
    if plain:
        app.handle("agent.create", {"name": "plain"})
    return app, app.agents.get(USER_AGENT_NAME)


def test_the_default_list_of_a_user_with_no_agents_is_empty(tmp_path: Path) -> None:
    app, _agent = _ensured(tmp_path, plain=False)

    assert app.handle("agent.list", {}) == {
        "ok": True, "agents": [], "agentsWithoutRoutine": [],
    }
    assert app.handle("agent.list", {"includeUserAgent": "yes"})["agents"] == []


def test_default_and_opt_in_list_with_an_installed_owner_agent(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)
    default = app.handle("agent.list", {})
    listed = app.handle("agent.list", {"includeUserAgent": True})
    assert [row["actor"] for row in default["agents"]] == ["plain"]
    assert default["agentsWithoutRoutine"] == listed["agentsWithoutRoutine"] == [app.agents.get("plain").uri]
    assert app.agents.get(USER_AGENT_NAME).uri == agent.uri
    rows = {row["actor"]: row for row in listed["agents"]}
    assert set(rows) == {"plain"}


def test_the_inactive_listing_leaves_the_user_agent_out_even_on_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _agent = _ensured(tmp_path)
    later = app._agent_registry.now_ms() + 2 * 3_600_000
    monkeypatch.setattr(app._agent_registry, "now_ms", lambda: later)

    for params in ({"inactiveSince": "1h"}, {"inactiveSince": "1h", "includeUserAgent": True}):
        actors = {row["actor"] for row in app.handle("agent.list", params)["agents"]}
        assert actors == {"plain"}


def test_an_explicit_lookup_by_name_answers_marked(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    for name in (USER_AGENT_NAME, agent.uri):
        row = app.handle("agent.get", {"name": name})["agent"]
        assert row["uri"] == agent.uri and row["userAgent"] is True


def test_ps_reports_only_ordinary_agents(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    status = app.handle("ps", {})
    assert {row["uri"] for row in status["agents"]} == {app.agents.get("plain").uri}
    assert "userAgent" not in status
    assert app.agents.get(USER_AGENT_NAME).uri == agent.uri


def test_the_home_census_counts_no_user_agent_unless_selected(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    census = app.handle("agent.home-census", {})
    assert {row["actor"] for row in census["agents"]} == {"plain"}
    assert census["totals"]["agents"] == 1
    selected = app.handle("agent.home-census", {"actor": USER_AGENT_NAME})
    assert [row["uri"] for row in selected["agents"]] == [agent.uri]
    assert selected["totals"]["agents"] == 1


def test_the_activity_view_leaves_the_user_agent_out(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    snapshot = app.handle("top.snapshot", {})
    rows = snapshot["actors"]
    assert agent.uri not in {row.get("actor") for row in rows}
    assert any(row.get("actor") == app.agents.get("plain").uri for row in rows)


def test_target_inventory_does_not_claim_a_delivery_address(golden_daemon, monkeypatch) -> None:
    from tests.daemon.acceptance.acceptance_support import boot_like_services

    daemon, _ = boot_like_services(golden_daemon(bound_owner=True), monkeypatch)
    app = daemon.app
    install_retained_user_agent(app)
    for target in (OWNER_USER, OWNER_TARGET):
        assert app._local_delivery._local_receiver(target) is None

    agents = app.handle("targets", {"kind": "agent"})["targets"]
    assert ALPHA in {row["targetUri"] for row in agents}
    assert app._local_delivery._local_receiver(OWNER_USER) is None
    monkeypatch.setattr(app, "_build_worker_status_snapshot",
                        lambda **kwargs: pytest.fail("a user lookup inspected worker status"))
    request_thread = current_thread()
    list_agents = app.agents.list

    def list_outside_request():
        assert current_thread() is not request_thread, "a bound inbox read the Agent directory"
        return list_agents()

    monkeypatch.setattr(app.agents, "list", list_outside_request)
    users = app.handle("targets", {"kind": "user"})["targets"]
    assert users == [{"targetKind": "user", "targetUri": OWNER_TARGET, "actor": OWNER_TARGET,
                      "status": "local-inbox", "deliverable": True}]
    assert app._local_delivery._local_receiver(OWNER_USER) is None
    assert app._local_delivery._local_receiver(OWNER_TARGET) is None
