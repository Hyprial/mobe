"""What the user reads when an Agent with a bound model cannot continue a conversation (#2873).

mobe keeps the model of a conversation only in the saved launch row, and a stop by
the user removes that row.  Until that changes the start is refused.  The refusal
must arrive as the code and reason that ``agent.start`` declares, or the request
layer replaces it with a sentence that says nothing, and it names the command that works.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime

from ..test_gateway import Provider

HARNESSES = ("claude", "codex", "pi")
TARGET = {"name": "chooser"}


class Bound:
    """An Agent with a bound model that ran and has the conversation ``old-id``."""

    def __init__(self, app, launcher, harness: str) -> None:
        self.app, self.launcher, self.harness = app, launcher, harness
        app.handle("agent.create", {**TARGET, "harness": harness})
        app.model_provider = Provider()
        self.bind("group/work", 0)
        self.start_params = {**TARGET, "harness": harness, "mode": "headless", "cwd": app.test_workspace}
        assert self.start()["running"]
        launcher.launches[-1][2].session_ref = "old-id"
        app._harnesses.reconcile_session_refs()
        assert app.desired_state.load().harnesses[0].session_ref == "old-id"

    def bind(self, model: str, revision: int) -> None:
        status = self.app.handle("agent.model.status", TARGET, _trusted_message_origin="ipc")
        self.app.handle("agent.model.configure", {
            **TARGET, "operationId": f"select-{revision}", "expectedBindingRevision": revision,
            "expectedCellRevision": status["cell"]["revision"],
            "configuration": {"harness": self.harness, "mode": "headless", "model": model},
        }, _trusted_message_origin="ipc")

    def start(self, **more):
        return self.app.handle("agent.start", {**self.start_params, **more})

    def end_by_itself(self) -> None:
        """The program ended without a stop by the user: the row stays, with its conversation."""
        self.launcher.launches[-1][2].running = False
        row, = self.app.desired_state.load().harnesses
        assert row.session_ref == "old-id"

    def refusal(self, **more) -> DaemonRequestError:
        with pytest.raises(DaemonRequestError) as caught:
            self.start(**more)
        print("MEASURED", {"code": caught.value.code, "data": caught.value.data, "text": str(caught.value)})
        return caught.value


@pytest.fixture(params=HARNESSES)
def bound(rig, tmp_path, monkeypatch, request) -> Bound:
    app, launcher = rig
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cell_registrar = registrar
    app._agent_cells_detach = registrar.detach
    return Bound(app, launcher, request.param)


def test_after_a_stop_the_refusal_names_the_start_that_works(bound) -> None:
    bound.app.handle("agent.stop", TARGET)
    refused = bound.refusal(sessionRef="old-id")
    assert refused.code == "MODEL_RESUME_MISMATCH"
    assert refused.data == {"phase": "resume", "reason": "provenance-missing"}
    assert f"`mobe agent start {bound.harness} --name chooser --headless`" in str(refused)
    assert "new conversation" in str(refused) and "agent stop" not in str(refused)
    assert bound.start()["running"]
    assert bound.launcher.launches[-1][0].session_ref is None


@pytest.mark.parametrize("kept", ["asked for by its id", "stored as stopped"])
def test_after_a_model_change_the_refusal_says_to_stop_first(bound, kept) -> None:
    """A plain start continues only a row stored as stopped, as a terminal program that ended by itself leaves it."""
    bound.end_by_itself()
    if kept == "stored as stopped":
        row, = bound.app.desired_state.load().harnesses
        bound.app.desired_state.remove_harness(row.harness, row.name, row.member)
        bound.app.desired_state.upsert_harness(replace(row, status="stopped"))
    bound.bind("group/other", 1)
    refused = bound.refusal(**({"sessionRef": "old-id"} if kept == "asked for by its id" else {}))
    assert refused.code == "MODEL_RESUME_MISMATCH"
    assert refused.data == {"phase": "resume", "reason": "model-changed"}
    assert "`mobe agent stop chooser`" in str(refused) and "new conversation" in str(refused)
    bound.app.handle("agent.stop", TARGET)
    assert bound.start()["running"]
    assert bound.launcher.launches[-1][0].session_ref is None


def test_asking_for_another_conversation_does_not_promise_a_new_one(bound) -> None:
    bound.end_by_itself()
    refused = bound.refusal(sessionRef="never-seen")
    assert refused.data == {"phase": "resume", "reason": "provenance-missing"}
    assert f"`mobe agent start {bound.harness} --name chooser --headless`" in str(refused)
    assert "new conversation" not in str(refused) and "agent stop" not in str(refused)
