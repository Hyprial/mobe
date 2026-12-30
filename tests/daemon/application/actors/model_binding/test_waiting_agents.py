"""Waiting projection for Agents with and without a saved model."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.model_binding.admission import intent_digest, pin
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)

REFUSED = ("MODEL_CONFIGURATION_INCOMPLETE", {"phase": "bind", "reason": "model-not-chosen"})


@pytest.fixture(autouse=True)
def _programs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name, *, path=None: f"/usr/bin/{name}")


def _close(app: Any) -> None:
    _TEST_APPLICATIONS.remove(app)
    app._close()
    app._close_home_lease()


def _choose(app: Any, name: str) -> None:
    """The stored result of ``agent.model.configure``; saving it is covered with a whole daemon elsewhere."""
    agent, store = app.agents.require(name), app.desired_state.model_binding_store
    harness = agent.preferred_harness
    done = store.prepare(agent.agent_id, agent.uri, "chosen", 0, {
        "schemaVersion": 2, "harness": harness, "model": "group/work",
        "intentDigest": intent_digest(agent.uri, harness, "group/work")})
    store.finalize(agent.agent_id, agent.uri, "chosen", done.request_digest, 0)


def _make_agents(home: Path, chosen: tuple[str, ...] = ()) -> Any:
    """``ended`` has a row, ``stopped`` was stopped by its user and has none, ``other`` prefers Claude."""
    before = application(home)
    for name, harness in (("ended", "codex"), ("stopped", "pi"), ("other", "claude")):
        before.agents.create(name, preferred_harness=harness)
    before.desired_state.upsert_harness(HarnessLaunchSpec("codex", "ended", cwd=str(home), command=("/usr/bin/codex",)))
    for name in chosen:
        _choose(before, name)
    return before


def _refusal(call) -> tuple[str, Any] | None:
    try:
        call()
    except DaemonRequestError as error:
        return error.code, error.data
    return None


def _start(app: Any, name: str, harness: str) -> tuple[str, Any] | None:
    return _refusal(lambda: app.handle("agent.start", {"name": name, "harness": harness, "cwd": str(app.state_dir)}))


def _pinned(app: Any, name: str, harness: str) -> tuple[str, Any] | None:
    """The check every start passes first; what a start needs after it is not under test."""
    return _refusal(lambda: pin(app, HarnessLaunchSpec(harness, name)))


def _why(app: Any) -> dict[str, str | None]:
    return {row["actor"]: row.get("restoreStatus") for row in app.handle("agent.list", {})["agents"]}


@pytest.fixture
def short_home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("hc")


def test_an_agent_waits_with_or_without_a_start_record(short_home: Path) -> None:
    app = _make_agents(short_home)
    assert _start(app, "ended", "codex") == REFUSED
    assert _start(app, "stopped", "pi") == REFUSED
    assert _pinned(app, "other", "claude") == REFUSED
    assert _why(app) == dict.fromkeys(("ended", "stopped", "other"), "waiting-for-model")
    row, = app.desired_state.load().harnesses
    assert (row.name, row.status, row.cwd) == ("ended", "running", str(short_home))


def test_an_agent_with_unreadable_identity_still_waits(short_home: Path) -> None:
    app = _make_agents(short_home)
    _close(app)
    with closing(sqlite3.connect(short_home / "agents.sqlite3")) as db, db:
        assert db.execute("UPDATE agents SET entity_token='not-an-identity' WHERE actor='ended'").rowcount == 1
    app = application(short_home)
    assert _why(app)["ended"] == "waiting-for-model"
    assert _start(app, "ended", "codex") == (
        "MODEL_CONFIGURATION_INCOMPLETE", {"phase": "bind", "reason": "state-unreadable"},
    )
    assert _why(app)["other"] == "waiting-for-model"


def test_a_start_with_a_model_of_the_program_itself_is_no_choice(short_home: Path) -> None:
    app = _make_agents(short_home)
    assert _refusal(lambda: app.handle("agent.start", {
        "name": "ended", "harness": "codex", "cwd": str(short_home), "model": "own-model"})) == REFUSED


def test_an_agent_with_a_chosen_model_does_not_wait(short_home: Path) -> None:
    app = _make_agents(short_home, chosen=("stopped",))
    assert _why(app) == {"ended": "waiting-for-model", "stopped": None, "other": "waiting-for-model"}
    _choose(app, "ended")
    assert _why(app)["ended"] is None
