"""Daemon restore and attach use the private host and the current durable member."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.naming import member_terminal_name, member_terminal_labels
from mobe.kernel import HarnessLaunchSpec, hc_core_socket_path, DaemonRequestError, ipc_errors
from tests.support.restore_round import restore_harnesses
from tests.daemon.application.restore.test_daemon_harness_recovery import _application, _RecordingHarnesses
from tests.daemon.terminals.fake_hc.server import FakeHcServer


@pytest.fixture(params=("claude", "pi", "codex", "agy"))
def member(request, tmp_path_factory, own_daemon_application, monkeypatch):
    from mobe.core.runtime.agent.interface import logical_configuration

    app = own_daemon_application(_application(tmp_path_factory.mktemp("hc")))
    row = HarnessLaunchSpec(request.param, "writer", False, member="editor", session_ref=uuid4().hex)
    app.desired_state.upsert_harness(row)
    agent = SimpleNamespace(agent_id="local-agent", actor="writer", uri="agent:owner:node:writer")
    if request.param != "agy":
        store = app.desired_state.model_binding_store
        config = logical_configuration(row.member, {"harness": request.param, "model": "group/work"})
        operation = f"seed-{request.param}"
        prepared = store.prepare(agent.agent_id, row.member, operation, 0, config.to_json())
        store.finalize(agent.agent_id, row.member, operation, prepared.request_digest, 0)
    monkeypatch.setattr(app.agents, "get", lambda name: agent if name == "writer" else None)
    monkeypatch.setattr(app, "_classify_restore_specs", lambda specs: specs)
    app._harnesses = _RecordingHarnesses()
    endpoint = hc_core_socket_path(app.mobe_home)
    parts = agent.agent_id, row.member, "tui"
    with FakeHcServer(endpoint) as server:
        def launch():
            labels = member_terminal_labels(*parts, "config")
            labels["mobe.launch_id"] = uuid4().hex
            return HcClient(endpoint).terminal_run([row.harness], labels=labels, name=member_terminal_name(*parts))
        yield app, row, launch, server


def test_supervisor_keeps_live_terminal_while_launch_receipt_is_pending(member):
    from mobe.core.app.terminals.members import member_supervisor
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from tests.daemon.lifecycle.lifecycle.ports.support import _request

    app, row, launch, _ = member
    app.desired_state.remove_harness(row.harness, row.name, row.member)
    request = _request("pending", 0, EnsureHarnessCommand("start", HarnessLaunchProjection(
        row.harness, row.name, False, member=row.member)))
    app.desired_state.apply_harness_lifecycle(request)
    terminal = launch()
    member_supervisor(app).ensure_running()
    assert HcClient(hc_core_socket_path(app.mobe_home)).terminal_get(terminal.address).state == "live"


def test_daemon_starts_a_member_again_whose_terminal_ended(member):
    """Which daemon run saw the end does not matter: only a user's stop keeps an Agent away (#2853)."""
    app, row, launch, server = member
    server.finish_terminal(launch().address, exit_code=0, reason="exited")
    restore_harnesses(app)
    assert app._harnesses.calls == 1
    assert app.desired_state.load().harnesses == (row,)


def test_daemon_defers_if_terminal_snapshot_unavailable(member):
    app, row, _, server = member
    server.close()
    restore_harnesses(app)
    assert app._harnesses.calls == 0
    assert app.desired_state.load().harnesses == (row,)


def test_cell_compares_the_configuration_used_by_the_live_terminal(member):
    app, row, launch, _ = member
    launch()
    intent = SimpleNamespace(agent_id="local-agent", fence=SimpleNamespace(member=row.member))
    desired = SimpleNamespace(env_ref=None, launch_member_name=row.member)
    effect = SimpleNamespace(_app=app)
    assert AppMemberEffectPort._digest_of(effect, intent, desired, row) == "config"


def test_member_process_cannot_query_or_open_an_operator_viewer(member):
    app, row, launch, _ = member
    launch()
    params = {"name": row.name, "member": row.member}
    ref = app.agent_tui_attach(params)["terminal"]
    app._member_terminal_connector = SimpleNamespace(owns_peer=lambda pid: pid == 27, close=lambda: None)
    app._ipc_peer.pid = 27
    with pytest.raises(DaemonRequestError, match="operator") as query:
        app.agent_tui_attach(params)
    assert query.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    with pytest.raises(DaemonRequestError, match="operator") as viewer:
        app._start_operator_tty_attach(params, ref, -1, 27)
    assert viewer.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED


def test_attach_ref_does_not_rebind_to_replacement(member):
    app, row, launch, server = member
    params = {"name": row.name, "member": row.member}
    first = launch()
    result = app.agent_tui_attach(params)
    assert result["state"] == "attach" and result["terminal"] != first.address
    assert app.agent_tui_attach(params) == result
    server.finish_terminal(first.address, exit_code=0, reason="exited")
    assert app.agent_tui_attach(params) == {"state": "ended"}
    launch()
    assert app.agent_tui_attach(params)["terminal"] != result["terminal"]
    with pytest.raises(DaemonRequestError):
        DaemonApplication._start_operator_tty_attach(app, params, result["terminal"], -1, 1)
