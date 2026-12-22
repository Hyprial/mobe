"""The main Agent is created once, by marker, on a home with a committed owner (#1518, #1875)."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.actors.agents_admin.main_agent import CLAIM_FILE
from mobe.core.app.daemon_wiring import daemon_dependencies
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.golden.app import OWNER, OWNER_UID, golden_daemon as golden_daemon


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


def test_failed_create_never_adopts_a_user_agent_created_before_retry(app, monkeypatch):
    claim = app.state_dir / CLAIM_FILE
    original_create = app.agents.create

    def fail_once(*args, **kwargs):
        raise RuntimeError("store failed")

    monkeypatch.setattr(app.agents, "create", fail_once)
    app._startup_ensure_main_agent()
    assert app._main_agent_retry is True
    assert claim.exists()
    assert app.agents.current("mobe") is None

    monkeypatch.setattr(app.agents, "create", original_create)
    call(app, "agent.create", {"name": "mobe"})
    user_token = app.agents.require("mobe").entity_token

    listed = rows(app)
    assert listed["mobe"]["main"] is False
    assert app.agents.require("mobe").entity_token == user_token
    assert listed["mobe-2"]["main"] is True
    assert app._main_agent_retry is False
    assert not claim.exists()


def test_public_create_cannot_smuggle_the_claim_identifier(app, monkeypatch):
    claim = app.state_dir / CLAIM_FILE
    original_create = app.agents.create
    monkeypatch.setattr(
        app.agents,
        "create",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("store failed")),
    )
    app._startup_ensure_main_agent()
    claim_data = json.loads(claim.read_text(encoding="utf-8"))
    assert isinstance(claim_data.get("entityToken"), str) and claim_data["entityToken"]

    monkeypatch.setattr(app.agents, "create", original_create)
    call(app, "agent.create", {"name": "mobe", "entityToken": claim_data["entityToken"]})
    assert app.agents.require("mobe").entity_token != claim_data["entityToken"]

    listed = rows(app)
    assert listed["mobe"]["main"] is False
    assert listed["mobe-2"]["main"] is True


def test_claim_recovers_a_created_but_unmarked_main_agent_across_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    home = tmp_path / "home"
    state = home / "state"
    state.mkdir(parents=True, mode=0o700)
    commit_test_account(
        home, owner=OWNER, issuer="https://issuer.example.test", user_id=OWNER_UID
    )

    def open_app() -> DaemonApplication:
        return DaemonApplication(
            state_dir=state,
            socket_path=state / "daemon.sock",
            node_id="node-1",
            owner=None,
            user_id=None,
            mobe_home=home,
            **daemon_dependencies(),
        )

    claim = state / CLAIM_FILE
    first = open_app()
    try:
        monkeypatch.setattr(
            first,
            "_mark_main_agent",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("crash before mark")),
        )
        with pytest.raises(RuntimeError, match="crash before mark"):
            first._ensure_main_agent()
        created = first.agents.require("mobe")
        assert created.is_main is False
        assert claim.exists()
        assert json.loads(claim.read_text(encoding="utf-8")).get("entityToken") == created.entity_token
    finally:
        first._close()
        first._close_home_lease()

    restarted = open_app()
    try:
        recovered = restarted._ensure_main_agent()
        assert recovered.actor == "mobe"
        assert recovered.entity_token == created.entity_token
        assert recovered.is_main is True
        assert not claim.exists()
        assert [agent.actor for agent in restarted.agents.list() if agent.is_main] == ["mobe"]
    finally:
        restarted._close()
        restarted._close_home_lease()


def test_claim_never_adopts_an_agent_older_than_the_claim(app):
    call(app, "agent.create", {"name": "mobe"})
    agent = app.agents.require("mobe")
    (app.state_dir / CLAIM_FILE).write_text(
        json.dumps({"actor": "mobe", "atMs": agent.created_at_ms + 1, "entityToken": agent.entity_token}),
        encoding="utf-8",
    )
    assert app._ensure_main_agent().actor == "mobe-2"
    assert rows(app)["mobe"]["main"] is False


def test_old_format_claim_without_identifier_never_adopts(app):
    claim = app.state_dir / CLAIM_FILE
    claim.write_text(json.dumps({"actor": "mobe", "atMs": 0}), encoding="utf-8")
    call(app, "agent.create", {"name": "mobe"})
    main = app._ensure_main_agent()
    assert main.actor == "mobe-2"
    assert main.is_main is True
    assert rows(app)["mobe"]["main"] is False
    assert not claim.exists()


def test_old_format_claim_without_existing_agent_creates_fresh_main_agent(app):
    claim = app.state_dir / CLAIM_FILE
    claim.write_text(json.dumps({"actor": "mobe", "atMs": 0}), encoding="utf-8")
    main = app._ensure_main_agent()
    assert main.actor == "mobe"
    assert main.is_main is True
    assert not claim.exists()


def test_registry_create_honors_prechosen_entity_token_without_home(tmp_path):
    from mobe.core.app.composition.domains import AgentSessionDomains
    from mobe.core.app.composition.events import CorrelatedDomainEvents
    from mobe.core.app.composition.views import AgentDirectoryFacade
    from mobe.identity import AgentActor, AgentRegistry
    from tests.support.actor_hosts import new_actor_host

    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    events = CorrelatedDomainEvents()
    actor = AgentActor(registry, event_sink=events.publish, actor_host=new_actor_host())
    domains = object.__new__(AgentSessionDomains)
    domains.agent, domains._registry, domains._agent_events = actor, registry, events
    port = AgentDirectoryFacade(domains)
    chosen = "a" * 32
    try:
        created = port.create("mobe", entity_token=chosen)
        assert created.entity_token == chosen
        assert registry.require("mobe").entity_token == chosen
    finally:
        assert actor.drain(3)
        events.close()
        registry.close()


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
