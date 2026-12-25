"""#2992: an Agent registered with ``mobe agent attach`` earlier still receives messages.

A message waits in its inbox and starts nothing, next to what was already
there.  The list shows it like an Agent that was created and never started.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.daemon.acceptance.acceptance_support import boot_like_services, send
from tests.support.golden.app import OWNER_TARGET, golden_daemon as golden_daemon


def _waiting(app: Any, actor: str) -> list[str]:
    listed = app.handle("message.query", {"actor": actor, "view": "inbox"})
    return [str(item["message"]) for item in listed["entries"]]


def _shown(app: Any, name: str) -> dict[str, Any]:
    [row] = [item for item in app.handle("agent.list", {})["agents"] if item["actor"] == name]
    return {key: row[key] for key in ("status", "runtime", "sessionId")}


@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_a_message_waits_and_starts_nothing(golden_daemon, monkeypatch, attached: bool) -> None:
    daemon, _recorder = boot_like_services(
        golden_daemon(bypass=False, links=False, bound_owner=True), monkeypatch
    )
    app = daemon.app
    app.agents.create("plain")
    agent = app.agents.create("ext", capabilities={"custody": "external", "attached": attached})
    assert send(app, OWNER_TARGET, agent.uri, "first")["deliveries"][0]["accepted"] is True

    app._restore_persona_routes()
    app._seed_agent_bindings()
    app._wake_pending_dormant_agents()
    assert send(app, OWNER_TARGET, agent.uri, "second")["deliveries"][0]["accepted"] is True

    assert _waiting(app, agent.uri) == ["body first ☃", "body second ☃"]
    assert all(row.name != "ext" for row in app.desired_state.load().harnesses)
    assert _shown(app, "ext") == _shown(app, "plain")
    assert _shown(app, "ext")["status"] == "offline"
