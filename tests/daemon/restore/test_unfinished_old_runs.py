"""The first daemon after the update, on a home whose last daemon died in the middle of a start or a stop.

The old journal rows name a run without a terminal, which no code writes any more. The journal is written with SQL in
the shape the old releases wrote: the request, the finished steps and the step under way. The daemon is the real
application with its real lifecycle coordinator, desired state, inbox and terminal connector; the terminal host and
the network are stand-ins.

- START is a restart that was under way, UNDOING_START one that was being taken back. Both had a saved row.
- STOP_EARLY died before the step that ends the program, so the saved row is still there. STOP_LATE died after that
  step had removed the row. UNDOING_STOP is a stop that an old restart was taking back.
- KEPT_STOP is a stop before a new start, which keeps the row; it was not meant to last.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleState
from mobe.core.app.lifecycle_manager.steps import _operation_json, _plan
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import start_ended_member
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.memory import MemoryDeliveryTransport
from mobe.core.domain.messaging.inbox.service import InboxService
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.actors.authority.support import _wait_for
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.ipc.contracts.agent.inventory.conftest import managed_lifecycle as managed_lifecycle
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)


class Old(NamedTuple):
    kind: str
    state: str
    done: int
    saved: bool
    keep: bool = False


START = Old("create", "running", 3, True)
UNDOING_START = Old("create", "compensating", 3, True)
STOP_EARLY = Old("deactivate", "running", 0, True)
STOP_LATE = Old("deactivate", "running", 1, False)
UNDOING_STOP = Old("deactivate", "compensating", 0, True)
KEPT_STOP = Old("deactivate", "running", 1, True, True)
STARTS = [pytest.param(START, id="start"), pytest.param(UNDOING_START, id="undoing-start")]
STOPS = [
    pytest.param(STOP_EARLY, id="stop-early"), pytest.param(STOP_LATE, id="stop-late"),
    pytest.param(UNDOING_STOP, id="undoing-stop"),
]
UNFINISHED = {LifecycleState.RUNNING, LifecycleState.COMPENSATING}


def _operation_id(name: str, old: Old) -> str:
    return f"lifecycle-{'down' if old.kind == 'deactivate' else 'start'}:{name}"


def _message(recipient: str, message_id: str) -> InboxMessage:
    return InboxMessage(
        message_id=message_id, conversation_id="c-1", sender="agent:unit:other:peer", recipient=recipient,
        payload=json.dumps({"message": message_id}).encode(), intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1, idempotency_key=message_id, summary=message_id,
    )


def _write_old_run(db: sqlite3.Connection, app: Any, name: str, old: Old, work: Path) -> None:
    spec = HarnessLaunchSpec("claude", name, cwd=str(work), command=("/usr/bin/claude",))
    operation = getattr(LifecycleOperation, old.kind)(_operation_id(name, old), app._lifecycle_spec(spec))
    request = json.loads(_operation_json(operation))
    request["target"]["harness"].update(headless=True, sessionRef="old-session")
    if old.keep:
        request["target"]["keepIntent"] = True
    db.execute(
        "INSERT INTO lifecycle_operations(operation_id, request_digest, request_json, state, error, error_code, "
        "updated_at) VALUES(?, 'digest', ?, ?, ?, ?, 1.0)",
        (operation.operation_id, json.dumps(request, sort_keys=True, separators=(",", ":")), old.state,
         *(("old daemon ended", "SAGA_INTERRUPTED_BY_RESTART") if old.state == "compensating" else (None, None))),
    )
    for ordinal, step in enumerate(_plan(operation)[:old.done + 1]):
        token = f"{operation.operation_id}:forward:{ordinal}"
        finished = ordinal < old.done
        db.execute(
            "INSERT INTO lifecycle_effects(operation_id, ordinal, effect_name, direction, correlation_id, "
            "attempt_token, status, changed, created_by_operation, resource_token, receipt_retired) "
            "VALUES(?, ?, ?, 'forward', ?, ?, ?, 1, ?, ?, 0)",
            (operation.operation_id, ordinal, step.name, f"lifecycle:{token}", token,
             "completed" if finished else "dispatched", 0 if finished else None, token if finished else None),
        )
    if old.saved:
        db.execute(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, cwd, command_json, "
            "session_ref, status) VALUES('claude', ?, ?, 1, '[]', 'managed', ?, '[\"/usr/bin/claude\"]', "
            "'old-session', 'running')", (name, name, str(work)),
        )


class Updated(NamedTuple):
    app: Any
    supervisor: Supervisor
    work: Path
    old: dict[str, str]

    def uri(self, name: str) -> str:
        return self.app.agents.require(name).uri

    def message(self, name: str, message_id: str) -> None:
        assert self.app._inbox.receive(_message(self.uri(name), message_id), now_ms=2).accepted
        start_ended_member(self.app, self.uri(name))

    def waiting(self, name: str) -> set[str]:
        return {item.message_id for item in self.app._inbox.pending_messages(self.uri(name))}

    def listed(self, name: str) -> dict[str, Any]:
        return next(row for row in self.app.handle("agent.list", {})["agents"] if row["actor"] == name)

    def saved(self) -> dict[str, str]:
        return {row.name: row.status for row in self.app.desired_state.load().harnesses}

    def result(self, name: str) -> Any:
        return self.app._lifecycle_manager.result(self.old[name])

    def settle(self, *names: str) -> None:
        manager = self.app._lifecycle_manager
        _wait_for(lambda: manager.crashed or all(
            self.result(name).state not in UNFINISHED for name in names))
        assert not manager.crashed, manager.last_error


@pytest.fixture
def update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed_lifecycle: Any) -> Iterator[Callable[..., Updated]]:
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_k: f"/usr/bin/{name}")
    monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
    supervisor = Supervisor()
    monkeypatch.setattr(members, "member_supervisor", lambda _: supervisor)
    home, work = tmp_path / "home", tmp_path / "work"
    work.mkdir()

    with ExitStack() as stack:
        def run(old: dict[str, Old], *, quiet: tuple[str, ...] = (), extra: Callable[..., None] | None = None) -> Updated:
            before = application(home)
            before._inbox = InboxService(home / "inbox.sqlite3", MemoryDeliveryTransport())
            for name in (*old, *quiet):
                before.agents.create(name)
            for name in old:
                uri = before.agents.require(name).uri
                assert before._inbox.receive(_message(uri, f"before-{name}"), now_ms=1).accepted
            before._inbox.close()
            with closing(sqlite3.connect(home / "lifecycle-operations.sqlite3")) as db, db:
                for name, run_ in old.items():
                    _write_old_run(db, before, name, run_, work)
                if extra is not None:
                    extra(db, before)
            _TEST_APPLICATIONS.remove(before)
            before._close()
            before._close_home_lease()

            app = application(home)
            app._expire_previous_generation_lifecycle_state()
            connector = MemberTerminalConnector(
                app, inbox=SimpleNamespace(has_pending_work=lambda _: False), drain_member_turns=lambda: None,
                supervisor_for=members.member_supervisor)
            launcher = HarnessLauncher(
                interactive_connectors={"claude": connector}, python_delivery_gate=python_worker_delivery_gate,
                worker_channel_factory=lambda spec: build_worker_channel(
                    actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()), mobe_home=app.mobe_home,
                    state_dir=app.state_dir))
            stack.enter_context(managed_lifecycle(
                app, launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed))
            stack.callback(connector.close)
            app._inbox = InboxService(home / "inbox.sqlite3", MemoryDeliveryTransport())
            stack.callback(app._inbox.close)
            return Updated(app, supervisor, work, {
                "damaged": "damaged", **{name: _operation_id(name, run_) for name, run_ in old.items()}})

        yield run


@pytest.mark.parametrize("old", [*STARTS, *STOPS, pytest.param(KEPT_STOP, id="kept-stop")])
def test_the_agent_is_shown_as_not_running(update: Any, old: Old) -> None:
    home = update({"worker": old})
    home.settle("worker")
    home.app._restore_harnesses()
    row = home.listed("worker")
    assert "startupFailure" not in row and row["status"] == "offline"
    assert row["runState"]["state"] == "stopped"
    assert "running" not in home.saved().values() and "failed" not in home.saved().values()
    assert not home.supervisor.launches


@pytest.mark.parametrize("old", [*STARTS, pytest.param(KEPT_STOP, id="kept-stop")])
def test_a_new_message_starts_it_with_a_new_conversation(update: Any, old: Old) -> None:
    home = update({"worker": old})
    home.settle("worker")
    home.message("worker", "after")
    (argv, _), = home.supervisor.launches
    assert "--session-id" in argv and "--resume" not in argv and "old-session" not in argv
    assert home.saved() == {"worker": "running"}
    assert home.listed("worker")["restoreStatus"] == "new-session"


@pytest.mark.parametrize("old", STOPS)
def test_an_agent_that_was_being_stopped_for_good_stays_stopped(update: Any, old: Old) -> None:
    home = update({"worker": old})
    home.settle("worker")
    home.app._restore_harnesses()
    home.message("worker", "after")
    assert not home.supervisor.launches and home.saved() == {}


@pytest.mark.parametrize("old", [*STARTS, *STOPS])
def test_messages_from_before_and_after_the_update_are_kept(update: Any, old: Old) -> None:
    home = update({"worker": old})
    home.settle("worker")
    home.message("worker", "after")
    assert home.waiting("worker") == {"before-worker", "after"}


@pytest.mark.parametrize("old", [*STARTS, *STOPS])
def test_the_user_can_start_it_again(update: Any, old: Old) -> None:
    home = update({"worker": old})
    home.settle("worker")
    assert home.result("worker").state is LifecycleState.FAILED
    started = home.app.handle("agent.start", {"name": "worker", "harness": "claude", "cwd": str(home.work)})
    assert started["ok"] is True and len(home.supervisor.launches) == 1
    assert home.saved() == {"worker": "running"}


def test_a_first_start_that_never_finished_waits_for_the_user(update: Any) -> None:
    home = update({"worker": Old("create", "running", 3, False)})
    home.settle("worker")
    row = home.listed("worker")
    assert "startupFailure" not in row and row["runState"]["state"] == "stopped" and home.saved() == {}
    home.message("worker", "after")
    assert not home.supervisor.launches and home.waiting("worker") == {"before-worker", "after"}
    started = home.app.handle("agent.start", {"name": "worker", "harness": "claude", "cwd": str(home.work)})
    assert started["ok"] is True and len(home.supervisor.launches) == 1
    assert home.waiting("worker") == {"before-worker", "after"}


@pytest.mark.parametrize("old", [*STARTS, *STOPS])
def test_other_agents_start_stop_and_come_back(update: Any, tmp_path: Path, old: Old) -> None:
    def saved_terminal(db: sqlite3.Connection, _app: Any) -> None:
        db.execute(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, cwd, command_json, status) "
            "VALUES('claude', 'back', 'back', 0, '[]', 'managed', ?, '[\"/usr/bin/claude\"]', 'running')",
            (str(tmp_path / "work"),))

    home = update({"worker": old}, quiet=("other", "back"), extra=saved_terminal)
    home.settle("worker")
    home.app._restore_harnesses()
    _wait_for(lambda: len(home.supervisor.launches) == 1)
    assert home.app.handle("agent.start", {"name": "other", "harness": "claude", "cwd": str(home.work)})["ok"]
    assert len(home.supervisor.launches) == 2 and home.saved()["other"] == "running"
    assert home.app.handle("agent.stop", {"name": "other"})["ok"]
    assert "other" not in home.saved()


def test_several_old_runs_are_settled_one_by_one(update: Any) -> None:
    def damaged(db: sqlite3.Connection, _app: Any) -> None:
        db.execute(
            "INSERT INTO lifecycle_operations(operation_id, request_digest, request_json, state, error, error_code, "
            "updated_at) VALUES('damaged', 'digest', '{not-json', 'running', NULL, NULL, 0.5)")

    home = update({"one": START, "two": STOP_EARLY, "three": UNDOING_START}, extra=damaged)
    home.settle("one", "two", "three", "damaged")
    results = {name: home.result(name) for name in ("one", "two", "three", "damaged")}
    assert {item.state for item in results.values()} == {LifecycleState.FAILED}
    assert {item.error_code for item in results.values()} == {"LEGACY_OPERATION_UNSUPPORTED"}
    for name in ("one", "two", "three"):
        home.message(name, f"after-{name}")
        assert home.waiting(name) == {f"before-{name}", f"after-{name}"}
    assert home.saved() == {"one": "running", "three": "running"} and len(home.supervisor.launches) == 2
