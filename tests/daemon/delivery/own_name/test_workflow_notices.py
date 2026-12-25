"""``workflow notify resend`` sends as whoever runs it (#2992).

The notice is planned for the Agent that finished the step and its first
delivery fails, as when the daemon was away.  The real command then runs
against a real store and a real inbox.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.workflow import control
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.domain.pac.graphs.edits import activate_graph, add_edge, add_node, create_graph
from mobe.core.domain.pac.graphs.reactor import PacReactor
from mobe.core.domain.pac.storage.store import PacGraphStore, default_database_path
from tests.daemon.delivery.message import test_authenticated_message_sender as seeded
from tests.daemon.delivery.message.test_authenticated_message_sender import SESSION, _actor, _close_app, _reader

OWNER = "u.11111111-1111-4111-8111-111111111111"
USER = f"user:{OWNER}"


class _Away:
    def send(self, **_notice: object) -> str:
        raise ConnectionError("daemon is away")


@pytest.fixture
def isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The seeded app for a signed-in user: an answer to a user needs a stable uid."""

    monkeypatch.setattr(seeded, "OWNER", OWNER)
    yield from seeded._seeded_app(tmp_path, monkeypatch)


@pytest.fixture
def notice(isolated_app, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """One undelivered notice for ``reader``; the call returns the command's result."""

    app = isolated_app
    state = tmp_path / "pac"
    state.mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    monkeypatch.setattr(control, "actor_owner", lambda: USER)
    monkeypatch.setattr(
        _cli_support, "_daemon_request",
        lambda method, params, **_options: app.handle(method, params, _trusted_message_origin="ipc"),
    )

    def plan(finished_by: str) -> str:
        store = PacGraphStore(default_database_path(state))
        try:
            graph = create_graph(store, name="notice", created_by=USER)["graphId"]
            version = 1
            for node, owner in (("first", finished_by), ("second", _reader(app))):
                version = add_node(store, state, graph_id=graph, node_id=node, owner=owner, brief_ref=f"ref#{node}",
                                   kind="task", deadline_ms=None, expect_version=version)["version"]
            add_edge(store, graph_id=graph, from_node="first", to_node="second", expect_version=version)
            activate_graph(store, graph, actor=USER)
            assert len(PacReactor(store, sender=_Away()).set_flag(graph, "first", actor=finished_by).undelivered) == 1
        finally:
            store.close()
        return graph

    def resend(graph: str) -> dict:
        result = CliRunner().invoke(_cli_root_app, ["workflow", "notify", "resend", graph, "--json"])
        return {"exit": result.exit_code, **json.loads(result.stdout)}

    return plan, resend


def _received(app):
    return app.handle(
        "message.pending.list", {"from": _reader(app), "sessionRef": "session-reader"},
    )["messages"]


def _body(app, message_id: str) -> str:
    return app.handle(
        "message.read_body", {"from": _reader(app), "sessionRef": "session-reader", "messageId": message_id},
    )["message"]


def test_the_user_resends_as_themselves_and_gets_the_answer(isolated_app, notice, tmp_path) -> None:
    app = isolated_app
    plan, resend = notice
    graph = plan(_actor(app))

    done = resend(graph)

    assert (done["exit"], done["delivered"], done["undelivered"]) == (0, 1, 0)
    [row] = _received(app)
    assert (row["from"], row["origin"]) == (USER, {"via": "operator"})
    text = _body(app, row["messageId"])
    assert text.startswith("轮到你:second ref#second")
    assert text.endswith(f"原来由 {_actor(app)} 触发，现在补发。")
    assert resend(graph)["delivered"] == 0 and len(_received(app)) == 1

    app.handle("message.reply", {"from": _reader(app), "sessionRef": "session-reader",
                                 "messageId": row["messageId"], "summary": "s", "message": "on it"})
    [answer] = app._inbox.pending_messages(USER)
    assert (answer.sender, json.loads(answer.payload)["message"]) == (_reader(app), "on it")

    _close_app(app)
    reopened = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    try:
        [kept] = reopened.pending_messages(USER)
        assert kept.message_id == answer.message_id
    finally:
        reopened.close()


def test_an_agent_resends_anothers_notice_from_its_own_session(isolated_app, notice, monkeypatch) -> None:
    app = isolated_app
    plan, resend = notice
    graph = plan(_reader(app))
    monkeypatch.setenv("MOBE_WORKER_ACTOR", _actor(app))
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", SESSION)

    assert resend(graph)["delivered"] == 1

    [row] = _received(app)
    assert (row["from"], row["origin"]) == (_actor(app), {"via": "session"})
    assert _body(app, row["messageId"]).endswith(f"原来由 {_reader(app)} 触发，现在补发。")


def test_a_notice_that_arrived_unrecorded_is_not_sent_twice_by_someone_else(isolated_app, notice, monkeypatch) -> None:
    """The message id comes from the step and the recipient, not from who resends."""

    app = isolated_app
    plan, resend = notice
    graph = plan(_actor(app))
    assert resend(graph)["delivered"] == 1
    [first] = _received(app)
    store = PacGraphStore(default_database_path(Path(os.environ["HARNESS_STATE_DIR"])))
    try:
        db = store.write()
        assert db.execute("UPDATE notifications SET message_id = NULL, delivered_at = NULL").rowcount == 1
        db.commit()
    finally:
        store.close()
    monkeypatch.setenv("MOBE_WORKER_ACTOR", _actor(app))
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", SESSION)

    assert resend(graph)["delivered"] == 1

    [only] = _received(app)
    assert (only["messageId"], only["from"]) == (first["messageId"], USER)


@pytest.mark.parametrize("session", [None, "session-of-nobody"], ids=["missing", "stale"])
def test_an_agent_without_its_session_never_sends_as_the_user(isolated_app, notice, monkeypatch, session) -> None:
    app = isolated_app
    plan, resend = notice
    graph = plan(_actor(app))
    monkeypatch.setenv("MOBE_AGENT_SESSION", "1")
    monkeypatch.setenv("MOBE_WORKER_ACTOR", _actor(app))
    if session is not None:
        monkeypatch.setenv("MOBE_WORKER_SESSION_REF", session)

    refused = resend(graph)

    assert refused.get("delivered", 0) == 0 and refused["error"]
    assert _received(app) == []


def test_a_notice_the_user_caused_carries_no_note(isolated_app, notice) -> None:
    app = isolated_app
    plan, resend = notice

    assert resend(plan(USER))["delivered"] == 1

    [row] = _received(app)
    assert row["from"] == USER and "现在补发" not in _body(app, row["messageId"])
