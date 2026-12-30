"""The first daemon after the update, on a home with Agents that ran without a terminal.

``agent list`` shows them as not running and opening the home starts none.  A
restored daemon starts the ones with unread messages, which
``tests/daemon/terminals/test_agent_notices.py`` checks; one plain
``agent.start`` brings each back in a terminal with its old folder, model and
arguments, and says once that the conversation is a new one.

Claude, Codex and Pi Agents without a model of Magpie are the exception (#3026):
``agent list`` says that they wait for one, and a plain start is refused.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest

from mobe.cli.output.status import render_agent_list
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.memory import MemoryDeliveryTransport
from mobe.core.domain.messaging.inbox.service import InboxService
from mobe.core.runtime.agent.interface import NEW_CONVERSATION_NOTE
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)

OLD = ("claude", "codex", "pi", "agy")
WAITING = {"old-claude", "old-codex", "old-pi"}


@pytest.fixture
def old_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    home = tmp_path_factory.mktemp("hc")
    monkeypatch.setattr("shutil.which", lambda name, *, path=None: f"/usr/bin/{name}")
    before = application(home)
    work = home / "work"
    work.mkdir()
    for name in (*(f"old-{harness}" for harness in OLD), "quiet", "terminal"):
        before.agents.create(name)
    before.desired_state.upsert_harness(
        HarnessLaunchSpec("claude", "terminal", cwd=str(work), command=("/usr/bin/claude",))
    )
    (work / "notes.txt").write_text("mine", encoding="utf-8")
    before._inbox = InboxService(home / "inbox.sqlite3", MemoryDeliveryTransport())
    assert before._inbox.receive(_message(before.agents.require("old-claude").uri)).accepted
    before._inbox.close()
    _TEST_APPLICATIONS.remove(before)
    before._close()
    before._close_home_lease()
    with closing(sqlite3.connect(home / "lifecycle-operations.sqlite3")) as db, db:
        db.executemany(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, cwd, command_json, "
            "model, session_ref, status) VALUES(?, ?, ?, 1, '[]', 'managed', ?, ?, 'model-1', 'old-session', 'running')",
            [(harness, f"old-{harness}", f"old-{harness}", str(work), json.dumps([f"/usr/bin/{harness}"]))
             for harness in OLD],
        )
    app = application(home)
    app._inbox = InboxService(home / "inbox.sqlite3", MemoryDeliveryTransport())  # type: ignore[assignment]
    yield app, work
    app._inbox.close()


def _message(recipient: str) -> InboxMessage:
    return InboxMessage(
        message_id="m-1", conversation_id="c-1", sender="agent:unit:other:peer", recipient=recipient,
        payload=json.dumps({"message": "hello"}).encode(), intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1, idempotency_key="m-1", summary="hello",
    )


def _row(app: Any, name: str) -> dict[str, Any]:
    return next(row for row in app.handle("agent.list", {})["agents"] if row["actor"] == name)


def test_the_first_daemon_keeps_the_agents_and_starts_none(old_home: Any) -> None:
    app, work = old_home
    rows = {row.name: row for row in app.desired_state.load().harnesses}
    assert {name for name, row in rows.items() if row.status == "running"} == {"terminal"}
    assert {name for name, row in rows.items() if row.status == "stopped"} == {f"old-{h}" for h in OLD}
    assert "quiet" not in rows
    for name in ("quiet", *(f"old-{harness}" for harness in OLD)):
        assert app.agents.get(name) is not None
        assert _row(app, name).get("restoreStatus") == ("waiting-for-model" if name in WAITING else None)
    waiting, = app._inbox.pending_messages(app.agents.require("old-claude").uri)
    assert waiting.message_id == "m-1"
    assert (work / "notes.txt").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_a_plain_start_without_a_chosen_model_is_refused_and_changes_nothing(
    old_home: Any, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    app, _work = old_home
    monkeypatch.setattr(app, "_run_lifecycle_operation", lambda _operation: pytest.fail("something was started"))
    before = app.desired_state.load().harnesses
    with pytest.raises(DaemonRequestError, match="在等选模型") as refused:
        app.handle("agent.start", {"name": f"old-{harness}", "harness": harness})
    assert refused.value.data == {"phase": "bind", "reason": "model-not-chosen"}
    assert app.desired_state.load().harnesses == before


@pytest.mark.parametrize("harness", ["agy"])
def test_a_plain_start_opens_a_new_conversation_and_says_so_once(
    old_home: Any, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    app, work = old_home
    name = f"old-{harness}"
    launched: list[Any] = []

    def run(operation: Any) -> Any:
        launched.append(operation.target.harness)
        return type("Settled", (), {"completed_effects": ("harness.ensure",)})()

    monkeypatch.setattr(app, "_run_lifecycle_operation", run)
    monkeypatch.setattr(app, "_observe_start_readiness", lambda *_args, **_kwargs: True)
    monkeypatch.setattr("mobe.core.app.application.actors.agent_start.check_member", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "mobe.core.app.application.actors.agent_start.preflight.check_codex_launch", lambda *_args: None
    )
    monkeypatch.setattr("mobe.core.app.terminals.members.started_member_refs", lambda *_args: {})

    result = app.handle("agent.start", {"name": name, "harness": harness})

    assert result["ok"] is True and NEW_CONVERSATION_NOTE in result["warnings"]
    spec, = launched
    assert (spec.cwd, spec.model, spec.session_ref) == (str(work), "model-1", None)
    assert tuple(spec.command) == (f"/usr/bin/{harness}",)
    assert _row(app, name)["restoreStatus"] == "new-session"

    again = app.handle("agent.start", {"name": name, "harness": harness})
    assert NEW_CONVERSATION_NOTE not in again.get("warnings", ())
    assert "restoreStatus" not in _row(app, name)


def test_agent_list_text_says_so_and_tolerates_unknown_values() -> None:
    def rendered(value: str) -> str:
        return str(render_agent_list({"agents": [{"actor": "a2", "restoreStatus": value}]}))

    assert "没有可以接续的会话，已新开" in rendered("new-session")
    assert "在等选模型" in rendered("waiting-for-model")
    assert "已新开" not in rendered("some-later-value") and "some-later-value" in rendered("some-later-value")
