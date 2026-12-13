"""Member turn receipts carry the agent URI; the daemon's hook config lookup must accept it."""

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.hooks import DaemonHookService
from mobe.kernel import HookBus


class _Receipts:
    def __init__(self, actor: str) -> None:
        self.rows = {
            "event": dict(
                actor=actor,
                member="author",
                launchId="launch",
                reportId="report",
                eventId="event",
                atMs=150,
                startedAtMs=100,
                phase="completed",
                deliveryId="d-1",
                seq=1,
            )
        }

    def pending_member_turns(self):
        return tuple(self.rows.values())

    def ack_member_turn(self, event_id):
        return self.rows.pop(event_id, None) is not None


class _Consumer:
    def __init__(self) -> None:
        self.actors: list[str] = []

    def observe(self, event, options) -> None:
        self.actors.append(event.actor)


@pytest.fixture
def app() -> Iterator[DaemonApplication]:
    with tempfile.TemporaryDirectory(prefix="mobe-hook-uri-") as directory:
        root = Path(directory)
        application = DaemonApplication(
            state_dir=root,
            socket_path=root / "daemon.sock",
            node_id="node",
            owner="owner",
            **daemon_dependencies(),
        )
        try:
            yield application
        finally:
            application._close()
            application._close_home_lease()


def test_hook_config_path_resolves_name_and_id_form_uri_to_the_same_home(app):
    agent = app.agents.create("worker")
    home = Path(app._agent_session_domains.agent.prevalidate_home("worker").path)

    assert agent.uri.rsplit(":", 1)[1].startswith("a.")
    assert app._hook_config_path("worker") == home / "config" / "hooks.json"
    assert app._hook_config_path(agent.uri) == home / "config" / "hooks.json"


def test_member_turn_receipt_with_agent_uri_reaches_routes_and_settles(app, actor_host):
    agent = app.agents.create("worker")
    config = Path(app._agent_session_domains.agent.prevalidate_home("worker").path) / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "hooks.json").write_text(
        json.dumps({"schemaVersion": 2, "hooks": [{"events": ["turn.completed"], "consumer": "probe"}]}),
        encoding="utf-8",
    )
    receipts, consumer, logged = _Receipts(agent.uri), _Consumer(), []
    bus = HookBus(actor_host=actor_host)
    try:
        hooks = DaemonHookService(
            bus=bus,
            config_path_for_agent=app._hook_config_path,
            consumers={"probe": consumer},
            handler_notifier=lambda *_, **__: None,
            member_turn_inbox=receipts,
            logger=lambda level, component, event, **fields: logged.append((event, fields)),
        )
        hooks.drain_member_turns()
    finally:
        assert bus.close()

    assert [event for event, _ in logged if event == "hooks.member_turn_retry"] == []
    assert consumer.actors == [agent.uri]
    assert receipts.rows == {}
