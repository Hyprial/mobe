"""Managed starts share the same durable model selection, regardless of how the Agent was created."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from time import time_ns
from uuid import uuid4

import pytest

from mobe.core.domain.messaging.inbox.memory import MemoryDeliveryTransport
from mobe.core.domain.messaging.inbox.service import InboxService
from mobe.core.domain.pac.actors.coordinator import LaunchSpec
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.identity.agents.registry.entity.support import message_for
from tests.support.members.model_binding import MODEL as MODEL
from tests.support.members.model_binding import configure_cells as configure_cells
from tests.support.members.model_binding import request as request
from tests.support.members.model_binding import select_model as select_model

HARNESSES = ("claude", "codex", "pi")


def queue(app, recipient):
    now_ms = time_ns() // 1_000_000
    message = replace(message_for(recipient, uuid4().hex), created_at_ms=now_ms)
    assert app._inbox.receive(message, now_ms=now_ms).accepted
    return message.message_id


def pending(app, recipient):
    return [message.message_id for message in app._inbox.pending_messages(recipient)]


@pytest.fixture
def managed(rig, tmp_path, monkeypatch):
    app, launcher = rig
    app._inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    assert configure_cells(app, monkeypatch) is not None
    yield app, launcher
    app._inbox.close()


def add_harness_member(app, target, member, harness):
    cell = request(app, "agent.cell.get", target)["cell"]
    assert request(app, "agent.cell.update", {
        **target, "expectedRevision": cell["revision"],
        "members": [*cell["members"], {"ref": member, "role": "harness"}],
        "params": {**cell["params"], "cell.members": {
            **cell["params"].get("cell.members", {}), member: {"kind": harness},
        }},
    })["ok"]


def test_failed_first_start_keeps_the_agent_and_its_running_sibling(managed, monkeypatch):
    """Finish seeding the new sibling's rules before racing the two model selections."""
    from mobe.core.app.application.model_binding.configure import service

    app, launcher = managed
    target = {"name": "writer"}
    member = "reviewer"
    start = {**target, "harness": "claude", "cwd": app.test_workspace}
    first_created = Event()
    release_first = Event()
    configure = service.handle

    def wait_before_first_selection(application, method, params):
        if method == "status" and params.get("member") == app.agents.require("writer").uri:
            first_created.set()
            assert release_first.wait(30), "the first start never resumed"
        return configure(application, method, params)

    monkeypatch.setattr(service, "handle", wait_before_first_selection)
    assert app.agents.get("writer") is None
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(request, app, "agent.start", {**start, "model": "group/missing"})
        try:
            assert first_created.wait(15), "the first start never reached model selection"
            agent = app.agents.require("writer")
            add_harness_member(app, target, member, "claude")
            app._agent_cell_registrar.settle(agent.actor)
            sibling = {**target, "member": member}
            answer = request(app, "agent.start", {**start, **sibling, "model": MODEL})
            assert answer["ok"] and answer["running"], answer
            before = request(app, "agent.model.status", sibling)
            [(launch, _, program)] = launcher.launches
            assert program.running and (launch.member, launch.model) == (member, MODEL)
            assert before["binding"]["configuration"]["model"] == MODEL
            assert before["cell"]["intentMatches"] is True
        finally:
            release_first.set()
        with pytest.raises(DaemonRequestError) as refused:
            first.result(timeout=15)

    assert refused.value.code == "TARGET_NOT_FOUND"
    surviving = app.agents.get("writer")
    assert surviving is not None and surviving.entity_token == agent.entity_token
    after = request(app, "agent.model.status", sibling)
    assert after["binding"] == before["binding"] and after["cell"]["intentMatches"] is True
    assert len(launcher.launches) == 1 and program.running
    saved_row, = [row for row in app.desired_state.load().harnesses if row.name == agent.actor]
    assert (saved_row.member, saved_row.model, saved_row.model_binding) == (member, MODEL, launch.model_binding)


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("entry", ["manual", "created", "added-member", "main"])
@pytest.mark.parametrize("bound", [False, True], ids=["no-model", "saved-model"])
def test_managed_start_requires_a_saved_model(managed, harness, entry, bound):
    app, launcher = managed
    name = "mobe" if entry == "main" else "writer"
    target = {"name": name}
    create = {**target, "cwd": app.test_workspace}
    if entry == "created":
        create["preferredHarness"] = harness
    assert request(app, "agent.create", create)["ok"]
    agent = app.agents.require(name)
    if entry == "main":
        app.agents.mark_main(name, expected_entity_token=agent.entity_token)
    if entry == "added-member":
        member = "reviewer"
        add_harness_member(app, target, member, harness)
        target = {**target, "member": member}
    recipient = app._canonical_harness_uri(name, HarnessLaunchSpec(harness, name, member=target.get("member")))
    message = queue(app, recipient)
    if bound:
        if entry == "added-member" and harness == "claude":
            assert app._agent_cell_registrar.settle(agent.actor)["state"] == "recorded"
        select_model(app, target, harness)
    start = {**target, "harness": harness, "cwd": app.test_workspace}
    if harness == "pi":
        start["approve"] = True

    try:
        answer = request(app, "agent.start", start)
    except DaemonRequestError as error:
        answer = {"ok": False, "code": error.code, "data": error.data}

    assert pending(app, recipient) == [message]
    if bound:
        assert answer["ok"] and answer["running"], answer
        [(launch, _, program)] = launcher.launches
        assert program.running and (launch.harness, launch.model) == (harness, MODEL)
    else:
        assert not launcher.launches, answer
        assert answer == {"ok": False, "code": "MODEL_CONFIGURATION_INCOMPLETE",
                          "data": {"phase": "bind", "reason": "model-not-chosen"}}
        if entry in {"created", "added-member"}:
            row, = [row for row in request(app, "agent.list", {})["agents"] if row["actor"] == name]
            assert row["restoreStatus"] == "waiting-for-model"
            assert {"member": target.get("member", agent.uri)} in row["waitingForModel"]


def start_scheduled(app, source, name, harness, model):
    args = ("--approve",) if harness == "pi" else ()
    if source == "workflow":
        return DaemonActorRuntime(app).start(
            name, LaunchSpec(harness, None, model, app.test_workspace, args),
            operation_id="work", identity_marker="pac:g:n:1:effect",
        )
    app._restore_done.set()
    return app._ensure_routine_coordinator({
        "name": "daily", "produces": app._agent_address(name),
        "launch": {"harness": harness, "cwd": app.test_workspace, "args": list(args),
                   **({"model": model} if model is not None else {})},
    }, recovering=False)


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("source", ["workflow", "routine"])
@pytest.mark.parametrize("bound", [False, True], ids=["no-model", "saved-model"])
def test_existing_scheduled_agent_requires_a_saved_model(managed, harness, source, bound):
    app, launcher = managed
    name = "writer"
    assert request(app, "agent.create", {"name": name})["ok"]
    recipient = app.agents.require(name).uri
    message = queue(app, recipient)
    if bound:
        select_model(app, {"name": name}, harness)
        start_scheduled(app, source, name, harness, MODEL)
        [(launch, _, program)] = launcher.launches
        assert program.running and (launch.harness, launch.model) == (harness, MODEL)
    else:
        with pytest.raises(DaemonRequestError):
            start_scheduled(app, source, name, harness, None)
        assert not launcher.launches
    assert pending(app, recipient) == [message]
