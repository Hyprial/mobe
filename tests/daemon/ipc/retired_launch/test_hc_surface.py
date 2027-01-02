"""Retired agent calls stay absent while the hc, Jev and external paths still work."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from time import time_ns
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.agent import tui
from mobe.cli.commands.common.root import app as cli
from mobe.cli.runtime.machine_argv import resolve_machine_compatibility
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.terminals.members import _resolve_attach, started_member_refs
from mobe.core.edge.adapters.harness import pi
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, daemon_catalog, daemon_openapi
from mobe.core.edge.api.request_catalog.agent.connector.member import COMMUNICATION_REGISTRY, invoke_member_action
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.model.examples import CONFIGURE
from mobe.core.domain.messaging import interface as messaging
from mobe.core.domain.pac import interface as pac
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.harness.external.protocol import Call
from mobe.core.runtime.harness.runtime import launcher as launch_runtime
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import WorkerChannel
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.desired_state.state.process.test_retired_runs import _assert_ended, _saved
from tests.daemon.harnesses.interactive.claude_connector import test_production
from tests.daemon.harnesses.pi.extension import test_pi_mobe_extension
from tests.daemon.inbox.authority.full_writer import support as inbox_support
from tests.daemon.workers import test_worker_relay
from tests.daemon.workers.test_worker_relay import frame, request
from tests.shell.cli.agents.tui import test_attach

authority = inbox_support.authority
hc_rig = test_production.rig
rig = test_pi_mobe_extension.rig
isolated = test_worker_relay.isolated
requests = test_attach.requests

ROOT = Path(__file__).resolve().parents[4]
RETIRED = (
    "agent.attach", "agent.detach", "agent.member.carrier.hello", "agent.member.turn.started",
    "agent.member.turn.ended", "agent.member.turn.refresh", "session.register", "session.register_guarded",
    "session.refresh", "session.heartbeat", "session.unregister", "session.turn.started", "session.turn.ended",
    "session.turn.refresh", "lifecycle.start", "lifecycle.resume.preflight", "agent.start.preflight",
    "agent.resume.restore", "agent.runtime-launch.acquire", "agent.runtime-launch.custody", "agent.runtime-launch.release",
)
MEMBER_METHODS = {f"agent.connector.{action}" for action in (
    "list", "preview", "result", "send", "reply", "ack", "wake", "acceptance",
)}


@pytest.mark.parametrize("words", [
    ["start", "pi", "--name", "sample", "--headless"],
    ["start", "pi", "--name", "sample", "--headless=true"],
    ["start", "pi", "--name", "sample", "--replace-interactive"],
    ["start", "pi", "--name", "sample", "--replace-interactive=true"],
    ["model", "configure", "sample", "--model", "group/work", "--binding-revision", "1",
     "--cell-revision", "4", "--operation-id", "configure-1", "--mode", "headless"],
    ["attach", "sample"], ["detach", "sample"],
])
def test_old_cli_spelling_cannot_submit_a_request(requests, isolated, words):
    _, daemon, _, _ = isolated
    before = daemon.desired_state.load(), daemon._inbox.outbox_count()
    calls = requests([])
    result = CliRunner().invoke(cli, ["agent", *words, "--json"])
    assert result.exit_code in {1, 2}, result.output
    expected = next((word.split("=")[0] for word in words if word.startswith(("--headless", "--replace", "--mode"))), words[0])
    assert expected in result.output
    assert calls == []
    assert (daemon.desired_state.load(), daemon._inbox.outbox_count()) == before


@pytest.mark.parametrize("method", (*RETIRED, *sorted(MEMBER_METHODS)))
def test_restored_ipc_and_bound_worker_refuse_the_old_or_private_method(isolated, method):
    _, daemon, relay, binding = isolated
    before = daemon.desired_state.load(), daemon._inbox.outbox_count()
    assert daemon._restore_done.is_set()
    assert request(relay.socket_path, frame())["result"]["actor"] == binding.actor
    for endpoint, document in (
        (daemon.socket_path, frame(method)),
        (relay.socket_path, frame(method)),
        (daemon.socket_path, frame("worker.channel.request", binding.envelope(frame(method)))),
    ):
        assert request(endpoint, document)["error"]["code"] == ipc_errors.METHOD_NOT_FOUND
    assert (daemon.desired_state.load(), daemon._inbox.outbox_count()) == before


def test_restore_refusal_is_distinct_from_method_absence(isolated):
    _, daemon, _, _ = isolated
    daemon._restore_done.clear()
    try:
        with pytest.raises(ipc_errors.DaemonRestoringError):
            daemon.handle("agent.attach", {}, _trusted_message_origin="ipc")
    finally:
        daemon._restore_done.set()


@pytest.mark.parametrize("method,params", [
    ("agent.start", {"name": "sample", "harness": "pi", "mode": "headless"}),
    ("agent.start", {"name": "sample", "harness": "pi", "headless": True}),
    ("agent.start", {"name": "sample", "harness": "pi", "replaceInteractive": True}),
    ("agent.model.configure", {**CONFIGURE, "configuration": {**CONFIGURE["configuration"], "mode": "headless"}}),
])
def test_current_request_with_only_a_retired_field_is_invalid(isolated, monkeypatch, method, params):
    _, daemon, _, _ = isolated
    before = daemon.desired_state.load(), daemon._inbox.outbox_count()
    if method == "agent.start":
        valid = {"name": "sample", "harness": "pi"}
        business_method = "start_agent"
    else:
        valid = CONFIGURE
        business_method = "dispatch_model_action"
    assert METHOD_REGISTRY._params_validator(method).is_valid(valid)
    business = Mock(side_effect=AssertionError("a rejected request reached business dispatch"))
    monkeypatch.setattr(daemon, business_method, business)
    reply = request(daemon.socket_path, frame(method, params))
    assert reply["error"]["code"] == ipc_errors.INVALID_ARGUMENT
    business.assert_not_called()
    assert (daemon.desired_state.load(), daemon._inbox.outbox_count()) == before


def test_live_and_generated_catalogs_exclude_retired_and_private_members():
    hidden = set(RETIRED) | MEMBER_METHODS
    assert hidden.isdisjoint(METHOD_REGISTRY.names)
    assert hidden.isdisjoint(MIGRATED_METHODS)
    assert hidden.isdisjoint(row["name"] for row in daemon_catalog()["methods"])
    snapshot = ROOT / "contract/daemon-request/openapi.json"
    for doc in (daemon_openapi(), json.loads(snapshot.read_text(encoding="utf-8"))):
        assert hidden.isdisjoint(row["name"] for row in doc["x-mobe-methods"])
        assert hidden.isdisjoint(path.rsplit("/", 1)[-1] for path in doc["paths"])
    mock = json.loads((ROOT / "gui/src/dev/contract-mock/contract.generated.json").read_text(encoding="utf-8"))
    assert hidden.isdisjoint(mock["methods"])
    assert {"agent.start", "agent.model.configure"} <= set(mock["methods"])
    assert "agent.connector.prepare" in METHOD_REGISTRY.names


def test_current_agent_channel_machine_entry_is_preserved():
    argv = ("mcp", "agent-channel", "--actor", "sample")
    entry = resolve_machine_compatibility(argv)
    assert entry is not None
    assert entry.argv == argv[1:]


def test_pi_only_ships_current_tool_resources():
    resources = pi.PI_TERMINAL_EXTENSION.parent
    assert pi.PI_TERMINAL_EXTENSION.is_file()
    assert not (resources / "pi_harness_attach.ts").exists()
    assert not (resources / "pi_inbox_watch.ts").exists()
    assert not hasattr(pi, "PI_HARNESS_ATTACH_EXTENSION")


@pytest.mark.skipif(
    test_pi_mobe_extension.NODE is None or test_pi_mobe_extension.TYPEBOX is None
    or not test_pi_mobe_extension.TYPEBOX.is_dir(),
    reason="node and a Pi installation (bundled typebox) are required",
)
def test_managed_pi_registers_only_current_tools_even_without_the_terminal_flag(rig):
    daemon, invoke = rig
    probe = invoke("__missing__", {}, env={"MOBE_PI_TERMINAL": ""})
    assert set(probe["have"]) == set(MOBE_MESSAGE_TOOLS)
    assert daemon.frames == []


def _recorded_pi(hc_rig, tmp_path):
    spec, context = test_production._pi_launch_inputs(hc_rig, tmp_path)
    spec = replace(spec, session_ref=str(uuid4()))
    hc_rig.desired.remove_harness(hc_rig.spec.harness, spec.name, spec.member)
    hc_rig.desired.upsert_harness(spec)
    connector, launcher = hc_rig.boot("pi", context)
    return spec, connector, launcher


def test_detached_start_and_tui_attach_use_the_current_cli_routes(requests, hc_rig, tmp_path, monkeypatch):
    spec, _, launcher = _recorded_pi(hc_rig, tmp_path)
    process = launcher.start(spec)
    monkeypatch.setattr(hc_rig.app, "_member_terminal_supervisor", hc_rig.host, raising=False)
    name, member = spec.name, spec.member
    target = {"name": name, "member": member}
    launch_receipt = started_member_refs(hc_rig.app, spec)
    attach_receipt, observed = _resolve_attach(hc_rig.app, target)
    assert observed is not None and (observed.ref, observed.launch_id) == (process.observed.ref, process.observed.launch_id)
    terminal = launch_receipt["terminal"]
    assert launch_receipt["sessionRef"] == spec.session_ref
    assert attach_receipt == {"state": "attach", "terminal": terminal}

    calls = requests([launch_receipt, attach_receipt, attach_receipt])
    monkeypatch.setattr(tui, "operator_tty", lambda quiet: nullcontext(None if quiet else 7))
    detached = CliRunner().invoke(cli, ["agent", "start", "pi", "--name", name, "--member", member, "--detach"])
    assert detached.exit_code == 0, detached.output
    assert f"mobe agent tui attach {name} --member {member}" in detached.stdout
    assert len(calls) == 1 and {key: calls[0][1][key] for key in target} == target
    assert "detach" not in calls[0][1]
    attached = CliRunner().invoke(cli, ["agent", "tui", "attach", name, "--member", member])
    assert attached.exit_code == 0, attached.output
    assert [method for method, _, _ in calls] == ["agent.start", "agent.tui.attach", "agent.tui.attach"]
    assert [params for _, params, _ in calls[1:]] == [target, {**target, "previousTerminal": terminal}]
    assert all(options["tty_fd"] == 7 for _, _, options in calls[1:])
    assert len(hc_rig.host.launches) == 1


def test_pi_hc_launch_and_wake_use_the_one_current_terminal(hc_rig, tmp_path, monkeypatch):
    spec, connector, launcher = _recorded_pi(hc_rig, tmp_path)
    monkeypatch.setattr(hc_rig.app, "_harness_entry_member", lambda agent: None, raising=False)
    body, summary = "BODY-SENTINEL", "SUMMARY-SENTINEL"
    delivery = replace(inbox_support._message("pi-notice"), recipient="agent:owner:node:worker",
                       payload=json.dumps({"message": body}).encode(), summary=summary,
                       created_at_ms=time_ns() // 1_000_000)
    assert connector.inbox.receive(delivery).accepted
    assert connector.inbox.has_pending_native_work(delivery.recipient)
    (pending,) = connector.inbox.pending_messages(delivery.recipient)
    assert body.encode() in pending.payload and pending.summary == summary
    process = launcher.start(spec)
    (argv, launch), = hc_rig.host.launches
    assert [Path(argv[index + 1]).name for index, arg in enumerate(argv) if arg == "-e"] == ["pi_mobe.ts"]
    assert launch["env"]["MOBE_WORKER_SESSION_REF"] == spec.session_ref
    assert "MOBE_PI_MEMBER_CONFIG" not in launch["env"]
    test_production.assert_one_line_after_the_first_state(hc_rig.host, process)
    assert all(body not in text and summary not in text for _, text in hc_rig.host.sent)


def test_tui_is_operator_local_and_external_communication_is_separately_bound():
    process = Mock()
    process.agent_tui_attach.return_value = {"state": "pending"}
    assert METHOD_REGISTRY.invoke(process, "agent.tui.attach", {"name": "sample"}, trusted_message_origin="ipc") == {
        "state": "pending",
    }
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(process, "agent.tui.attach", {"name": "sample"}, trusted_message_origin="worker")
    assert refused.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    process.agent_tui_attach.assert_called_once()

    assert set(COMMUNICATION_REGISTRY.names) == MEMBER_METHODS
    call = Call("list", "list-1", b"{}")
    handle = Mock(return_value={"deliveries": [], "cursor": None})
    with pytest.raises(DaemonRequestError) as refused:
        COMMUNICATION_REGISTRY.invoke(handle, "agent.connector.list", {"operation": "list-1", "params": {}},
                                      trusted_message_origin="connector")
    assert refused.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    handle.assert_not_called()
    with pytest.raises(DaemonRequestError) as refused:
        COMMUNICATION_REGISTRY.invoke(object(), "agent.connector.list", {"operation": "list-1", "params": {}},
                                      trusted_message_origin="connector")
    assert refused.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    handle.assert_not_called()
    assert invoke_member_action(handle, call) == {"deliveries": [], "cursor": None}
    handle.assert_called_once_with(call)


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy", "jev"])
def test_launcher_selects_one_receiver_for_each_harness(harness):
    terminal = Mock(startup_warnings=())
    worker = Mock()
    worker.wait_ready.return_value = True
    connector, make_worker = Mock(return_value=terminal), Mock(return_value=worker)
    launcher = HarnessLauncher(interactive_connectors={harness: connector}, python_worker_factory=make_worker,
                               python_delivery_gate=python_worker_delivery_gate)
    spec = HarnessLaunchSpec(harness, "sample")
    if harness == "jev":
        assert launcher.start(spec) is worker
        make_worker.assert_called_once_with(spec)
        connector.assert_not_called()
    else:
        assert launcher.start(spec) is terminal
        connector.assert_called_once()
        assert connector.call_args.args[0] == spec
        make_worker.assert_not_called()


@pytest.mark.parametrize("current,state,verdict", [
    (True, messaging.ConsumptionState.PENDING, ("admit", None)),
    (None, messaging.ConsumptionState.PENDING, ("defer", None)),
    (False, messaging.ConsumptionState.PENDING, ("withdrawn", pac.WITHDRAWN)),
    (True, messaging.ConsumptionState.CONSUMED, ("skipped", pac.ALREADY_CONSUMED)),
])
def test_jev_process_receives_the_delivery_gate(monkeypatch, tmp_path, current, state, verdict):
    def currency(*args):
        if current is None:
            raise pac.RemoteWorkflowUnavailable("offline")
        return current

    monkeypatch.setattr(pac, "delivery_current", currency)
    monkeypatch.setattr(messaging, "delivery_pending", lambda *args, **kwargs: state)
    process = Mock()
    process.wait_ready.return_value = True
    constructor = Mock(return_value=process)
    monkeypatch.setattr(launch_runtime, "PythonHarnessProcess", constructor)
    channel = WorkerChannel("agent", "session", tmp_path, tmp_path, {}, ())
    channel_factory = Mock(return_value=channel)
    child_environment = Mock(return_value=SimpleNamespace(model_execution=object()))
    launcher = HarnessLauncher(worker_channel_factory=channel_factory, child_environment_factory=child_environment,
                               python_delivery_gate=python_worker_delivery_gate)
    spec = HarnessLaunchSpec("jev", "sample")
    assert launcher.start(spec) is process
    channel_factory.assert_called_once_with(spec)
    child_environment.assert_called_once_with(spec, channel)
    assert constructor.call_args.kwargs["worker_channel"] is channel
    gate = constructor.call_args.kwargs["delivery_gate"]
    assert gate is python_worker_delivery_gate
    delivery = SimpleNamespace(delivery_id="delivery-1", notice=False, recipient="sample")
    assert gate(tmp_path, delivery, warn=Mock()) == verdict


def test_opening_the_same_old_state_twice_still_ends_retired_runs(tmp_path):
    state = _saved(tmp_path)
    for _ in range(2):
        _assert_ended(DesiredStateStore(state).load())
