"""The user chooses a model for an Agent that waited for one (#3026).

The old program ends first, then the start record is set to stopped without its
conversation, then the model is saved; a message that waits then starts the Agent as any
message starts an ended one.  When it is not certain that the old program ended, nothing
changes at all and the user can try again.

``restart_world`` says which parts are real, ``released_home`` where the rows come from.
The terminal host here ends the process of a terminal it is told to kill, after ``ends_after``
seconds; until then the terminal stays live and cannot be removed.  ``forgets`` drops the
terminal at once and leaves the process alone.  Two more stand-ins: the model gateway knows
the models of ``Provider``, and the cells live in a local file tree, because a model is also
written into the cell of its Agent.
"""

from __future__ import annotations

import shutil
import time
from threading import Thread
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.core.app.terminals.notices import NOTICE
from mobe.core.runtime.agent.desired_state.bindings.models import ModelBindingError
from mobe.core.runtime.agent.desired_state.bindings.store import ModelBindingStore
from mobe.kernel import secure_private_directory
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.daemon.terminals.fake_hc import server as fake_hc

from .. import restart_world
from ..restart_world import World
from .released_home import released_world

CONVERSATION = "the earlier conversation\n"
CONFIGURE = "mobe.core.app.application.model_binding.configure"


class EndingHost(restart_world.Host):
    ends_after = 0.0
    forgets = False

    def _dispatch(self, method, params, stream):
        if method == "terminal.rm" and self._terminals[str(params["terminal"])].state == "live" and not self.forgets:
            raise fake_hc._FakeError("invalid_state", "the terminal is live")
        return super()._dispatch(method, params, stream)

    def _finish(self, address, exit_code, signal, reason):
        if reason != "killed" or self.forgets:
            super()._finish(address, exit_code, signal, reason)
            return
        program = next(item for item in self.processes if item.pid == self._terminals[address].pid)

        def end():
            time.sleep(self.ends_after)
            program.kill()
            program.wait()
            super(EndingHost, self)._finish(address, exit_code, signal, reason)

        if self.ends_after:
            Thread(target=end, daemon=True).start()
        else:
            end()


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []
    monkeypatch.setattr(restart_world, "Host", EndingHost)

    def make(harness: str, ran_in: str, **more) -> World:
        world = released_world(tmp_path_factory.mktemp("hc"), harness, ran_in, **more)
        built.append(world)
        app = world.app
        files, _ = org_fs(f"user:{app.owner}")
        monkeypatch.setattr(
            app,
            "_require_orgfs_runtime",
            lambda: SimpleNamespace(
                facade=files, bind_transport=lambda *_args, **_kwargs: None
            ),
        )
        app._cell_runtime, _ = runtime(app.state_dir, files, name="cells-of-the-case.sqlite3")
        app._agent_cell_registrar = registrar = attach_agent_cells(app, app._cell_runtime)
        app._agent_cells_detach = registrar.detach
        app.model_provider = Provider()
        world.restart_daemon()
        registrar.settle("writer")
        return world

    yield make
    for world in built:
        world.close()


def _choose(world: World, operation: str = "choose", harness: str | None = None) -> dict:
    state = world._answer("agent.model.status", {"name": "writer"})
    return world._answer("agent.model.configure", {
        "name": "writer", "operationId": operation, "expectedBindingRevision": 0,
        "expectedCellRevision": state["cell"]["revision"],
        "configuration": {"harness": harness or world.harness, "model": "group/work"},
    })


def _record(world: World):
    row, = world.app.desired_state.load().harnesses
    return row


def _earlier_conversation(world: World):
    """Keep a conversation file in the harness session directory."""
    from pathlib import Path

    from mobe.core.runtime.ports import AgentRuntimeContext

    row, = world.app.handle("agent.list", {})["agents"]
    waiting, = row["waitingForModel"]
    assert waiting["member"] == world.agent.uri
    home = Path(world.app._agent_registry.home_receipt(world.agent.actor, require_ready=False).path)
    folder = AgentRuntimeContext.session_root_for(home, world.harness)
    current = home
    for part in folder.relative_to(home).parts:
        current = current / part
        secure_private_directory(current, create=True)
    file = folder / "earlier.jsonl"
    file.write_text(CONVERSATION, encoding="utf-8")
    return file


def _records(world: World) -> list[str]:
    """The daemon ends the host together with its last terminal."""
    return world.records() if world.host.socket_alive else []


def _notices(world: World) -> int:
    return sum(frame["method"] == "terminal.send" and NOTICE in frame["params"]["text"]
               for host in world.hosts for frame in tuple(host.frames))


@pytest.mark.parametrize("ran_in", ["background", "terminal"])
@pytest.mark.parametrize("harness", ["codex", "pi"])
def test_the_waiting_message_starts_a_new_conversation_once(make_world, harness, ran_in) -> None:
    world = make_world(harness, ran_in)
    file, before = _earlier_conversation(world), _record(world)
    answer = world.send("hello")
    assert answer["deliveries"][0]["reason"] == "waiting-for-model", answer
    world.start_host()

    saved = _choose(world)
    ran = world.wait(world.running)
    if ran:
        terminal, = [address for address, record in world.host._terminals.items() if record.state == "live"]
        world.host.emit_status(terminal, {"state": "idle"})
        world.wait(lambda: _notices(world) > 0)
    seen = world.measure("after the choice", saved=saved, notices=_notices(world))
    after = _record(world)
    assert saved["ok"] and ran and len(world.starts()) == 1 and _notices(world) == 1, seen
    assert world.session not in world.starts()[0] and after.session_ref != world.session, seen
    assert (after.cwd, after.args, after.command) == (before.cwd, before.args, before.command), seen
    assert (after.model, after.status) == ("group/work", "running"), seen
    assert file.read_text(encoding="utf-8") == CONVERSATION
    assert [item.message_id for item in world.app._inbox.pending_messages(world.address)] == [
        answer["deliveries"][0]["messageId"]], seen
    row, = seen["agentList"]
    assert "waitingForModel" not in row and row.get("restoreStatus") != "waiting-for-model", seen


def test_without_a_message_the_choice_starts_nothing_and_keeps_the_record(make_world) -> None:
    world = make_world("pi", "terminal")
    world.start_host()
    before = _record(world)
    saved = _choose(world)
    after = _record(world)
    seen = world.measure("after the choice", saved=saved, before=before)
    assert saved["ok"] and not world.wait(lambda: bool(world.starts()), 3), seen
    assert (after.status, after.session_ref) == ("stopped", None), seen
    assert "--approve" in after.args and (after.cwd, after.args) == (before.cwd, before.args), seen


def test_the_old_program_ends_before_the_model_is_saved(make_world) -> None:
    world = make_world("pi", "terminal", runs=True)
    assert world.wait(world.running), world.measure("not taken over")
    saved = _choose(world)
    seen = world.measure("after the choice", saved=saved, records=_records(world))
    assert saved["ok"] and "live" not in _records(world) and not world.starts(), seen
    assert (_record(world).status, _record(world).session_ref) == ("stopped", None), seen
    assert world.programs[0].poll() is not None, seen


def test_a_program_that_needs_a_moment_to_end_is_waited_for(make_world) -> None:
    world = make_world("pi", "terminal", runs=True)
    assert world.wait(world.running), world.measure("not taken over")
    world.host.ends_after = 1.5
    saved = _choose(world)
    ended = world.programs[0].poll()
    seen = world.measure("after the choice", saved=saved, records=_records(world))
    assert saved["ok"] and ended is not None and "live" not in _records(world) and not world.starts(), seen
    assert (_record(world).status, _record(world).session_ref) == ("stopped", None), seen


def test_a_process_that_outlives_its_terminal_is_not_called_ended(make_world, monkeypatch) -> None:
    world = make_world("pi", "terminal", runs=True)
    assert world.wait(world.running), world.measure("not taken over")
    before = _record(world)
    world.host.forgets = True
    monkeypatch.setattr(f"{CONFIGURE}.choice.END_SECONDS", 1.0, raising=False)
    answer = _choose(world)
    seen = world.measure("after the choice", answer=answer, records=_records(world))
    assert world.programs[0].poll() is None and not _records(world), seen
    assert not answer["ok"] and "请稍后再试" in answer["error"], seen
    again = _choose(world, "again")
    after = _record(world)
    assert not again["ok"] and "请稍后再试" in again["error"], world.measure("hc has forgotten it", again=again)
    assert (after.session_ref, after.cwd, after.args) == (before.session_ref, before.cwd, before.args), seen
    assert not world.wait(lambda: bool(world.starts()), 3), world.measure("something started")
    world.programs[0].kill()
    world.programs[0].wait()
    assert _choose(world, "at last")["ok"] and _record(world).status == "stopped", world.measure("at last")


@pytest.mark.parametrize(("old", "new"), [("codex", "pi"), ("pi", "codex")])
def test_a_model_for_another_program_brings_the_message_to_that_program_once(make_world, monkeypatch, old, new) -> None:
    world = make_world(old, "terminal")
    program, folder = world.add_program(new), _record(world).cwd
    which = shutil.which
    monkeypatch.setattr(
        "shutil.which",
        lambda name, *arguments, **more: str(program) if name == new else which(name, *arguments, **more),
    )
    answer = world.send("hello")
    world.start_host()

    saved = _choose(world, harness=new)
    world.harness = new
    ran = world.wait(world.running)
    if ran:
        terminal, = [address for address, record in world.host._terminals.items() if record.state == "live"]
        world.host.emit_status(terminal, {"state": "idle"})
        world.wait(lambda: _notices(world) > 0)
    only_the_new = world.wait(lambda: [row.harness for row in world.app.desired_state.load().harnesses] == [new])
    seen = world.measure("after the choice", saved=saved, notices=_notices(world),
                         rows=[row.to_json() for row in world.app.desired_state.load().harnesses])
    assert saved["ok"] and ran and only_the_new and len(world.starts()) == 1 and _notices(world) == 1, seen
    assert str(program) in world.starts()[0] and f"program/{old}" not in world.starts()[0], seen
    assert (_record(world).status, _record(world).cwd, _record(world).model) == ("running", folder, "group/work"), seen
    assert [item.message_id for item in world.app._inbox.pending_messages(world.address)] == [
        answer["deliveries"][0]["messageId"]], seen
    row, = seen["agentList"]
    assert "waitingForModel" not in row and row.get("restoreStatus") != "waiting-for-model", seen


def test_a_save_that_is_refused_after_the_old_program_ended_can_be_repeated(make_world, monkeypatch) -> None:
    world = make_world("pi", "terminal", runs=True)
    assert world.wait(world.running), world.measure("not taken over")
    before = _record(world)

    def full(*_arguments, **_more):
        raise ModelBindingError("MODEL_OPERATION_CAPACITY_EXCEEDED", "operation-capacity")

    with monkeypatch.context() as patch:
        patch.setattr(ModelBindingStore, "prepare", full)
        refused = _choose(world)
    after = _record(world)
    seen = world.measure("the save was refused", refused=refused)
    row, = seen["agentList"]
    assert not refused["ok"] and row["restoreStatus"] == "waiting-for-model" and not world.starts(), seen
    assert (after.status, after.session_ref) == ("stopped", None), seen
    assert (after.cwd, after.args, after.command) == (before.cwd, before.args, before.command), seen
    world.send("hello")
    assert not world.wait(lambda: bool(world.starts()), 3), world.measure("a message started it")
    again = _choose(world, "again")
    assert again["ok"] and world.wait(world.running) and len(world.starts()) == 1, world.measure("again", again=again)


@pytest.mark.parametrize("why", ["it cannot be stopped", "nobody can tell"])
def test_nothing_changes_while_the_old_program_may_still_run(make_world, monkeypatch, why) -> None:
    world = make_world("pi", "terminal", runs=True)
    assert world.wait(world.running), world.measure("not taken over")
    before, host = _record(world), world.host
    monkeypatch.setattr(f"{CONFIGURE}.choice.END_SECONDS", 1.0, raising=False)

    def refused(*_arguments):
        raise fake_hc._FakeError("unavailable", "the program does not end")

    with monkeypatch.context() as patch:
        if why == "nobody can tell":
            patch.setattr(host, "silent", True)
        else:
            patch.setattr(host, "_finish", refused)
        answer = _choose(world)
        after = _record(world)
    state = world._answer("agent.model.status", {"name": "writer"})
    seen = world.measure(why, answer=answer, state=state)
    assert (answer["ok"], answer["code"]) == (False, "MODEL_CONFIGURATION_INCOMPLETE") and "请稍后再试" in answer["error"], seen
    assert after == before and state["binding"] is None and state["operation"] is None and not world.starts(), seen
    again = _choose(world, "again")
    assert again["ok"] and "live" not in _records(world) and _record(world).status == "stopped", world.measure("again", again=again)
