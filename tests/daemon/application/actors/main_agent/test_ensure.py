"""The main Agent is created once, by marker, on a home with a committed owner (#1518)."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.actors.agents_admin.main_agent import CLAIM_FILE
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def app(golden_daemon, monkeypatch):
    daemon, _ = boot_like_services(golden_daemon(bound_owner=True, id_form=True), monkeypatch)
    return daemon.app


def call(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def rows(app):
    return {row["actor"]: row for row in call(app, "agent.list", {})["agents"]}


def test_creates_mobe_in_the_fresh_create_state(app):
    call(app, "agent.create", {"name": "fresh"})
    main = app._ensure_main_agent()
    listed = rows(app)
    assert main.actor == "mobe" and main.is_main
    assert listed["mobe"]["main"] is True and listed["fresh"]["main"] is False
    volatile = {"agent", "actor", "uri", "agentId", "cwd", "createdAtMs", "activityHints", "main", "displayName",
                "config", "runState"}
    assert {k: v for k, v in listed["mobe"].items() if k not in volatile} == {
        k: v for k, v in listed["fresh"].items() if k not in volatile
    }
    assert listed["mobe"]["preferredHarness"] is None


def test_is_idempotent(app):
    first = app._ensure_main_agent()
    second = app._ensure_main_agent()
    assert (first.actor, first.entity_token) == (second.actor, second.entity_token)
    assert [actor for actor, row in rows(app).items() if row["main"]] == ["mobe"]


def test_name_clash_uses_the_next_name_and_never_adopts(app):
    call(app, "agent.create", {"name": "mobe"})
    call(app, "agent.create", {"name": "mobe-2"})
    main = app._ensure_main_agent()
    assert main.actor == "mobe-3"
    listed = rows(app)
    assert listed["mobe"]["main"] is False and listed["mobe-2"]["main"] is False


def test_claim_recovers_a_created_but_unmarked_main_agent(app):
    claim = app.state_dir / CLAIM_FILE
    claim.write_text(json.dumps({"actor": "mobe", "atMs": 0}))
    call(app, "agent.create", {"name": "mobe"})
    assert app._ensure_main_agent().actor == "mobe"
    assert not claim.exists()


def test_claim_never_adopts_an_agent_older_than_the_claim(app):
    call(app, "agent.create", {"name": "mobe"})
    created = app.agents.require("mobe").created_at_ms
    (app.state_dir / CLAIM_FILE).write_text(json.dumps({"actor": "mobe", "atMs": created + 1}))
    assert app._ensure_main_agent().actor == "mobe-2"
    assert rows(app)["mobe"]["main"] is False


def test_create_cannot_ask_for_the_marker(app):
    try:
        call(app, "agent.create", {"name": "sneaky", "main": True})
    except Exception:  # noqa: BLE001 - a refusal is as good as an ignored key
        pass
    assert "sneaky" not in rows(app) or rows(app)["sneaky"]["main"] is False


def test_rename_keeps_the_marker(app):
    app._ensure_main_agent()
    call(app, "agent.rename", {"name": "mobe", "displayName": "helper"})
    assert rows(app)["mobe"]["main"] is True


def test_main_agent_is_a_deliverable_chat_target(app):
    main = app._ensure_main_agent()
    targets = call(app, "targets", {"kind": "agent"})["targets"]
    [row] = [row for row in targets if row["targetUri"] == main.uri]
    assert row["deliverable"] is True and row["status"] == "offline"


def test_startup_failure_is_not_fatal_and_the_next_list_retries(app, monkeypatch):
    original = app._ensure_main_agent
    monkeypatch.setattr(app, "_ensure_main_agent", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    app._startup_ensure_main_agent()
    assert app._main_agent_retry is True
    monkeypatch.setattr(app, "_ensure_main_agent", original)
    assert rows(app)["mobe"]["main"] is True
    assert app._main_agent_retry is False


def test_no_committed_owner_creates_nothing(app, monkeypatch):
    monkeypatch.setattr(app, "_bound_inbox_uid", lambda: None)
    assert app._ensure_main_agent() is None
    assert "mobe" not in rows(app)



def test_skipping_without_a_committed_owner_is_logged(app, monkeypatch):
    events = []
    monkeypatch.setattr(app, "_bound_inbox_uid", lambda: None)
    monkeypatch.setattr(app, "_log", lambda level, area, event, **fields: events.append((level, event, fields)))
    app._startup_ensure_main_agent()
    [(level, event, fields)] = [row for row in events if row[1].startswith("agent.main.")]
    assert (level, event, fields["reason"]) == ("info", "agent.main.skipped", "no-committed-owner")
    assert app._main_agent_retry is False
