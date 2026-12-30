"""What the user reads when an Agent with a bound model cannot continue a conversation (#2873).

mobe keeps the model of a conversation only in the saved launch row, and a stop by
the user removes that row.  Until that changes the start is refused.  The refusal
must arrive as the code and reason that ``agent.start`` declares, or the request
layer replaces it with a sentence that says nothing.

Every case does what its message says: the commands are taken out of the text and
carried out as requests, and the start at the end has to succeed.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.core.domain.cells.model import CellMember, thaw_json
from mobe.core.runtime.ports.interface import LifecycleKind, binding_directory
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.support.members.model_binding import write_bound_session

from ..test_gateway import Provider

HARNESSES = ("claude", "codex", "pi")
OLD, OTHER = "old-id", "never-seen"
FIRST, SECOND = "group/work", "group/other"


class Bound:
    """An Agent with a bound model that ran, has the conversation ``old-id``, and whose program then ended by itself."""

    def __init__(self, app, launcher, harness: str, member: str | None) -> None:
        self.app, self.launcher, self.harness, self.member = app, launcher, harness, member
        self.target = {"name": "chooser", **({"member": member} if member else {})}
        app.handle("agent.create", {"name": "chooser", "harness": harness})
        if member:
            self.add(member)
        app.model_provider = Provider()
        self.revision = 0
        self.bind(FIRST)
        self.start_params = {**self.target, "harness": harness, "cwd": app.test_workspace}
        assert self.start()["running"]
        self.launch[2].session_ref = OLD
        app._harnesses.reconcile_session_refs()
        assert self.row.session_ref == OLD
        self.save_the_conversation()
        self.launch[2].running = False

    def add(self, member: str) -> None:
        cells = self.app._cell_runtime
        cell = cells.lookup(self.app.agents.get("chooser").cell_id)
        params = thaw_json(cell.params)
        params.setdefault("cell.members", {})[member] = {"kind": self.harness}
        cells.update(cell.cell_id, members=(*cell.members, CellMember(member, "harness")), params=params,
                     expect_revision=cell.revision)

    @property
    def launch(self):
        return self.launcher.launches[-1]

    @property
    def row(self):
        row, = self.app.desired_state.load().harnesses
        return row

    def save_the_conversation(self) -> None:
        root = binding_directory(self.row, self.app._agent_registry.home_receipt("chooser").path)
        write_bound_session(root, self.harness, OLD, self.app.test_workspace)

    def store_as_stopped(self) -> None:
        """As a terminal program that ended by itself leaves its row: a plain start takes the conversation up."""
        row = self.row
        self.app.desired_state.remove_harness(row.harness, row.name, row.member)
        self.app.desired_state.upsert_harness(replace(row, status="stopped"))
        assert self.row.status == "stopped"

    def bind(self, model: str) -> None:
        status = self.app.handle("agent.model.status", self.target, _trusted_message_origin="ipc")
        self.app.handle("agent.model.configure", {
            **self.target, "operationId": f"select-{self.revision}", "expectedBindingRevision": self.revision,
            "expectedCellRevision": status["cell"]["revision"],
            "configuration": {"harness": self.harness, "model": model},
        }, _trusted_message_origin="ipc")
        self.revision += 1

    def start(self, **more):
        return self.app.handle("agent.start", {**self.start_params, **more})

    def refusal(self, reason: str, **more) -> str:
        with pytest.raises(DaemonRequestError) as caught:
            self.start(**more)
        print("MEASURED", {"code": caught.value.code, "data": caught.value.data, "text": str(caught.value)})
        assert caught.value.code == "MODEL_RESUME_MISMATCH"
        assert caught.value.data == {"phase": "resume", "reason": reason}
        return str(caught.value)

    def follow(self, command: str) -> None:
        """Carry out one command of the message, with exactly the options it names."""
        words = shlex.split(command)
        assert words[:2] == ["mobe", "agent"]
        if words[2] == "stop":
            name, = words[3:]
            self.app.handle("agent.stop", {"name": name})
            return
        assert words[2:4] == ["start", self.harness]
        params = {"harness": words[3], "cwd": self.app.test_workspace}
        rest = iter(words[4:])
        for word in rest:
            params[{"--name": "name", "--member": "member", "--resume": "sessionRef"}[word]] = next(rest)
        assert self.app.handle("agent.start", params)["running"]
        assert self.launch[0].member in (self.member, None if self.member else "chooser")


def commands(text: str) -> list[str]:
    return re.findall(r"`(mobe [^`]+)`", text)


@pytest.fixture
def make(rig, tmp_path, monkeypatch):
    app, launcher = rig
    submit = app._lifecycle_manager.submit

    def carry_out(operation):
        """The stand-in knows create and stop.  A resume, also the first start of a named member, starts the program the same way."""
        if operation.kind is LifecycleKind.RESUME:
            operation = replace(operation, kind=LifecycleKind.CREATE)
        return submit(operation)

    monkeypatch.setattr(app._lifecycle_manager, "submit", carry_out)
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cell_registrar = registrar
    app._agent_cells_detach = registrar.detach
    return lambda harness, member=None: Bound(app, launcher, harness, member)


@pytest.fixture(params=HARNESSES)
def bound(make, request) -> Bound:
    return make(request.param)


def test_after_a_stop_a_plain_start_begins_a_new_conversation(bound) -> None:
    bound.app.handle("agent.stop", {"name": "chooser"})
    text = bound.refusal("provenance-missing", sessionRef=OLD)
    start, = commands(text)
    assert "begins a new conversation" in text
    bound.follow(start)
    assert bound.launch[0].session_ref is None


@pytest.mark.parametrize("kept", ["asked for by its id", "stored as stopped"])
def test_after_a_model_change_the_old_model_brings_the_conversation_back(bound, kept) -> None:
    asked = {"sessionRef": OLD}
    if kept == "stored as stopped":
        bound.store_as_stopped()
        asked = {}
    bound.bind(SECOND)
    text = bound.refusal("model-changed", **asked)
    resume, _, _ = commands(text)
    assert f"set the model back to {FIRST}" in text and text.index("set the model back") < text.index("agent stop")
    bound.bind(FIRST)
    bound.follow(resume)
    assert bound.launch[0].session_ref == OLD


@pytest.mark.parametrize("kept", ["asked for by its id", "stored as stopped"])
def test_after_a_model_change_a_stop_leads_to_a_new_conversation(bound, kept) -> None:
    asked = {"sessionRef": OLD}
    if kept == "stored as stopped":
        bound.store_as_stopped()
        asked = {}
    bound.bind(SECOND)
    text = bound.refusal("model-changed", **asked)
    _, stop, start = commands(text)
    assert "After the stop, the saved conversation cannot be continued." in text
    bound.follow(stop)
    bound.follow(start)
    assert bound.launch[0].session_ref is None


def test_another_conversation_beside_one_that_cannot_continue_needs_a_stop(bound) -> None:
    """A plain start would take up the kept conversation and be refused again."""
    bound.store_as_stopped()
    bound.bind(SECOND)
    stop, start = commands(bound.refusal("provenance-missing", sessionRef=OTHER))
    bound.follow(stop)
    bound.follow(start)
    assert bound.launch[0].session_ref is None


def test_another_conversation_beside_a_good_one_leads_to_the_good_one(bound) -> None:
    bound.store_as_stopped()
    text = bound.refusal("provenance-missing", sessionRef=OTHER)
    start, = commands(text)
    assert "continues its last conversation" in text
    bound.follow(start)
    assert bound.launch[0].session_ref == OLD


def test_the_commands_name_a_member_whose_name_has_a_space(make) -> None:
    """The name of an Agent itself cannot hold a space."""
    bound = make("claude", "second desk")
    bound.bind(SECOND)
    _, stop, start = commands(bound.refusal("model-changed", sessionRef=OLD))
    assert "--member 'second desk'" in start
    bound.follow(stop)
    bound.follow(start)
    assert (bound.launch[0].member, bound.launch[0].session_ref) == ("second desk", None)


def test_stale_running_with_explicit_model_still_pins_and_refuses_resume(make) -> None:
    bound = make("claude")
    bound.bind(SECOND)
    text = bound.refusal("model-changed", model=SECOND, provider="magpie", sessionRef=OLD)
    assert f"set the model back to {FIRST}" in text


def test_truly_running_member_with_different_harness_refuses_already_running(make) -> None:
    bound = make("claude")
    bound.launch[2].running = True
    with pytest.raises(DaemonRequestError) as caught:
        bound.app.handle(
            "agent.start",
            {"name": "chooser", "harness": "codex", "cwd": bound.app.test_workspace},
        )
    assert caught.value.code == "AGENT_ALREADY_RUNNING"
