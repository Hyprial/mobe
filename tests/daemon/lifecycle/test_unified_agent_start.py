"""Unified start through the registered daemon request.

Decision record (S4 unified start, 2026-11-27 design; merge 2026-12-03)
- The application's home is a short directory made with
  ``tmp_path_factory.mktemp``, never the test's own ``tmp_path``.  An
  interactive start checks that the private core's holder socket path
  fits the local IPC limit (107 bytes on Linux), and the path grows from
  the home: a home under ``/home/runner/work/_temp/pytest-tmp/...`` with
  pytest's 30-character test directory name made the path 114 bytes, so
  every interactive case was refused with ``TERMINAL_SOCKET_PATH_TOO_LONG``
  on CI while passing on a short local temporary directory.  The socket
  limit itself is covered by ``test_socket_length_refusal_precedes_creation``,
  which sets the limit explicitly.

Provider retirement (2026-12-09; coordinator rule): a harness member starts
only with a logical model binding, so every test binds the members it starts
through the public ``agent.model.configure`` path (``_bound``), or names
``modelConfiguration`` when start creates the agent, and still reaches the
check it was written for. Start no longer accepts a model other than the bound
one and no longer writes the record's ``model``, so the ``model`` values the
tests used to mark their own write are gone; each test keeps its assertions on
the record, the desired rows and the launch.

With a logical binding the gateway supplies the model, so a model key (a
routed or private model grant, a stored model key) no longer blocks an
interactive start; only a grant for another service does (the rule on the
dev base since 925730489c). The interactive key test therefore refuses on
two service grants and accepts the model-key sources; the old ``binding``
source, a finalized binding as the credential, is every case's base state
now. A resume needs the saved stopped row a bound run leaves (``_saved``), and
a session ref with no saved row is refused, so the stopped-member override
case keeps its cwd and args overrides on the saved session.
"""

from pathlib import Path
import shutil

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import AgentSecretStore, SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application
from tests.support.model_binding import TEST_MODEL, bind_model, install_gateway, save_session
from tests.support.runtime.environment import UNIT_USER_ID


@pytest.fixture
def app(tmp_path_factory, monkeypatch):
    original = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd, *a, **kw: "/fake/pi" if cmd == "pi" else original(cmd, *a, **kw),
    )
    instance = _application(tmp_path_factory.mktemp("hc"), user_id=UNIT_USER_ID)
    try:
        yield instance
    finally:
        close_cell_runtime(instance)
        instance._close()
        instance._close_home_lease()


def _invoke(app, method, params):
    return METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")


def _bound(app, *members, mode="headless", harness="pi"):
    assert cell_runtime(app) is not None
    if app.agents.current("worker") is None:
        app.agents.create("worker")
    for member in members:
        shown = _invoke(app, "agent.cell.get", {"name": "worker"})["cell"]
        _invoke(app, "agent.cell.update", {
            "name": "worker", "expectedRevision": shown["revision"],
            "members": [*shown["members"], {"ref": member, "role": "harness"}],
        })
    for member in members or (None,):
        bind_model(app, "worker", member=member, harness=harness, mode=mode)
    return app.agents.current("worker")


def _saved(app, session_ref, member=None, **fields):
    save_session(app, "worker", session_ref, member=member, **fields)


def _selection(app, mode, harness="pi"):
    install_gateway(app)
    return {"modelConfiguration": {"harness": harness, "mode": mode, "model": TEST_MODEL}}


def start(app, **params):
    return METHOD_REGISTRY.invoke(
        app, "agent.start", {"name": "worker", "harness": "pi", **params}
    )


def test_unknown_resume_never_creates_agent(app):
    with pytest.raises(DaemonRequestError) as failure:
        start(app, sessionRef="absent")
    assert failure.value.code == ipc_errors.AGENT_NOT_FOUND
    assert app.agents.get("worker") is None
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("concurrent", [False, True])
def test_resume_failure_restores_only_its_own_write(app, monkeypatch, concurrent):
    before = _bound(app)
    _saved(app, "retained", cwd=str(app.state_dir))
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, ref: None)

    def fail(method, params, *, expected_entity_token, **launch):
        assert expected_entity_token == before.entity_token
        if concurrent:
            app.agents.rename("worker", "newer")
        raise DaemonRequestError(ipc_errors.HARNESS_START_FAILED, "controlled failure")

    monkeypatch.setattr(app, "_ipc_lifecycle_start", fail)
    with pytest.raises(DaemonRequestError) as failure:
        start(app, sessionRef="retained")
    assert failure.value.code == ipc_errors.HARNESS_START_FAILED
    if concurrent:
        assert (
            failure.value.data["restoreError"]["code"]
            == ipc_errors.RESUME_AGENT_RESTORE_FAILED
        )
        assert app.agents.get("newer").agent_id == before.agent_id
    else:
        assert app.agents.get("worker") == before


def test_member_and_runtime_options_reach_launch(app, monkeypatch):
    _bound(app, "editor")
    launches = []
    monkeypatch.setattr(
        app,
        "_ipc_lifecycle_start",
        lambda method, params: launches.append(params) or {"readiness": "unconfirmed"},
    )
    assert start(
        app, member="editor", args=["--approve"], nickname="Editor", effort="low"
    ) == {"ok": True, "running": False, "accepted": True}
    assert {
        key: launches[0][key] for key in ("member", "args", "nickname", "effort")
    } == {
        "member": "editor",
        "args": ["--approve"],
        "nickname": "Editor",
        "effort": "low",
    }


@pytest.mark.parametrize("recreated", [False, True])
def test_resume_pins_incarnation_across_transcript_check(app, monkeypatch, recreated):
    original = _bound(app)
    _saved(app, "checked", cwd=str(app.state_dir))
    rows = app.desired_state.load().harnesses
    replacement = []

    def preflight(spec, ref):
        assert app.agents.destroy(
            original.actor, expected_entity_token=original.entity_token
        )
        if recreated:
            replacement.append(app.agents.create("worker"))

    monkeypatch.setattr(app, "_require_resumable_session", preflight)
    with pytest.raises(DaemonRequestError) as failure:
        start(app, sessionRef="checked")
    assert failure.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH
    assert app.agents.current("worker") == (replacement[0] if recreated else None)
    assert app.desired_state.load().harnesses == rows


@pytest.mark.parametrize("overrides", [False, True])
def test_stopped_member_retains_its_own_settings_with_headless_default(
    app, monkeypatch, overrides
):
    _bound(app, "author", "editor")
    for member in ("author", "editor"):
        _saved(app, member, member, headless=False, command=(f"/{member}/pi",),
               args=(member,), cwd=str(app.state_dir))
    launches = []
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, ref: None)

    def launch(method, params, **kwargs):
        launches.append(params)
        return {"sessionRef": params["sessionRef"]}

    monkeypatch.setattr(app, "_ipc_lifecycle_start", launch)
    cwd = Path(app.state_dir) / "other"
    cwd.mkdir()
    options = {"cwd": str(cwd), "args": []} if overrides else {}
    result = METHOD_REGISTRY.invoke(
        app, "agent.start", {"name": "worker", "member": "editor", **options}
    )
    assert result == {
        "ok": True,
        "running": True,
        "accepted": True,
        "sessionRef": "editor",
    }
    assert launches[0]["headless"] is True
    assert launches[0]["args"] == ([] if overrides else ["editor"])
    assert launches[0]["command"] == ["/editor/pi"]
    assert launches[0]["cwd"] == str(cwd if overrides else app.state_dir)


def test_running_member_projection_is_scoped_to_member(app, monkeypatch):
    _bound(app, "author", "editor")
    statuses = [{"runtime": "pi", "id": "pi:author", "name": "worker", "running": True}]
    monkeypatch.setattr(app._harnesses, "status", lambda: statuses)
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    assert start(app, member="editor")["running"]
    with pytest.raises(DaemonRequestError) as refusal:
        start(app, member="author")
    assert refusal.value.code == "AGENT_ALREADY_RUNNING"
    statuses.clear()
    assert start(app, member="author")["running"]


_GRANTS = {
    "route": (SecretSource.USER_PROVIDER, "test", "key", ("DEEPSEEK_API_KEY",), True),
    "private": (SecretSource.AGENT_PRIVATE, "test", "key", ("DEEPSEEK_API_KEY",), False),
    "service": (SecretSource.USER_PROVIDER, "forgejo", "FORGEJO_TOKEN", ("FORGEJO_TOKEN",), False),
    "private-service": (SecretSource.AGENT_PRIVATE, "test", "key", ("SERVICE_TOKEN",), False),
}


@pytest.mark.parametrize(
    "source", ["route", "private", "store", "gateway", "native", "service", "private-service"]
)
def test_interactive_credentials_checked_before_mutation(app, monkeypatch, source):
    agent = _bound(app, mode="interactive")
    receipt = app._agent_registry.ensure_home(agent.actor)
    home = Path(receipt.path)
    if source == "native":
        auth = home / ".claude" / "credentials.json"
        auth.parent.mkdir(exist_ok=True)
        auth.write_text("{}")
    elif source in {"gateway", "store"}:
        field, value = (
            ("OPENAI_BASE_URL", "http://127.0.0.1:8080/v1")
            if source == "gateway"
            else ("OPENAI_API_KEY", "fixture-value")
        )
        AgentSecretStore(home).set(
            service="test",
            field=field,
            value=value,
            actor=agent.actor,
            via="daemon",
            at_ms=1,
        )
    else:
        kind, entry, field, names, route = _GRANTS[source]
        app._agent_registry.grant_secret(
            agent.actor,
            grant_id="g",
            source=kind,
            entry_id=entry,
            field_name=field,
            environment_names=names,
            revision=1,
            prevalidated_route_required=route,
        )
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    if source not in {"service", "private-service"}:
        assert start(app, mode="interactive")["mode"] == "interactive"
    else:
        with pytest.raises(DaemonRequestError) as refusal:
            start(app, mode="interactive")
        assert refusal.value.code == ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
        assert app.agents.current("worker") == agent
        assert app.desired_state.load().harnesses == ()


def test_fresh_interactive_refuses_inherited_setup_token_before_create(app, tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    registry = app._agent_registry
    app.agents.create("custodian")
    home = Path(registry.ensure_home("custodian").path)
    AgentSecretStore(home).set(service="claude", field="CLAUDE_CODE_OAUTH_TOKEN", value="fixture-only", actor="custodian", via="daemon", at_ms=1)
    registry.set_default_claude_credential("custodian", "claude")
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/claude")
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    with pytest.raises(DaemonRequestError) as refused:
        start(app, harness="claude", mode="interactive", cwd=str(tmp_path / "work"),
              **_selection(app, "interactive", "claude"))
    assert refused.value.code == ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    assert app.agents.current("worker") is None
    assert not app.desired_state.load().harnesses


def test_terminal_finishing_blocks_until_that_member_exits(app, monkeypatch):
    from types import SimpleNamespace
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals.supervisor.naming import member_terminal_labels

    agent = _bound(app, "author", "editor")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "pi", agent.actor, False, cwd=str(app.state_dir), member="editor", status="stopped",
    ))
    socket = Path(app.state_dir) / "core.test"
    socket.touch()
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _: socket)
    terminals = [SimpleNamespace(state="live", labels=member_terminal_labels(agent.agent_id, "editor", "tui", "digest"))]
    monkeypatch.setattr(preflight, "HcClient", lambda _: SimpleNamespace(terminal_list=lambda **kwargs: terminals))
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    with pytest.raises(DaemonRequestError) as failure:
        start(app, member="editor")
    assert failure.value.code == ipc_errors.TERMINAL_STILL_FINISHING
    assert app.agents.current("worker") == agent
    assert start(app, member="author")["running"]
    app.desired_state.remove_harness("pi", agent.actor, "editor")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "pi", agent.actor, False, cwd=str(app.state_dir), member="editor",
    ))
    with pytest.raises(DaemonRequestError) as running:
        start(app, member="editor")
    assert running.value.code == "AGENT_ALREADY_RUNNING"
    terminals.clear()
    assert start(app, member="editor")["running"]


def test_headless_start_without_desired_row_waits_for_same_member_terminal_to_exit(app, monkeypatch):
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals import HcClient
    from mobe.core.app.terminals.supervisor.naming import member_terminal_labels
    from tests.daemon.terminals.fake_hc import FakeHcServer

    agent = _bound(app, "editor")
    endpoint = Path(app.state_dir) / "test-hc.sock"
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _: endpoint)
    launches = []
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda _, params: launches.append(params) or {})
    with FakeHcServer(endpoint):
        client = HcClient(endpoint)
        draining = client.terminal_run(
            ["pi"], labels=member_terminal_labels(agent.agent_id, "editor", "tui", "digest"),
        )
        sibling = client.terminal_run(
            ["pi"], labels=member_terminal_labels(agent.agent_id, "author", "tui", "digest"),
        )
        assert not app.desired_state.load().harnesses
        with pytest.raises(DaemonRequestError) as denied:
            start(app, member="editor", mode="headless")
        assert denied.value.code == ipc_errors.TERMINAL_STILL_FINISHING
        assert app.agents.current(agent.actor) == agent
        assert not app.desired_state.load().harnesses and not launches
        client.terminal_kill(draining.address)
        assert client.terminal_get(sibling.address).state == "live"
        assert start(app, member="editor", mode="headless")["running"]
        assert len(launches) == 1


@pytest.mark.parametrize("prior_headless", [None, True, False], ids=["no-row", "headless", "previous-interactive"])
def test_headless_terminal_probe_depends_on_target_member_history(app, monkeypatch, prior_headless):
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals import HcTransportError

    agent = _bound(app, "author", "editor")
    if prior_headless is not None:
        app.desired_state.upsert_harness(HarnessLaunchSpec(
            "pi", agent.actor, prior_headless, member="editor", status="stopped",
        ))
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "pi", agent.actor, False, member="author", status="stopped",
    ))
    socket = Path(app.state_dir) / "core.test"
    socket.touch()
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _: socket)
    probes = []
    launches = []

    def unavailable(path):
        probes.append(path)
        raise HcTransportError()

    def launch(_, params, *, retained_stopped_launch=None, exclude_stored_pi_approval=False):
        launches.append((params, retained_stopped_launch, exclude_stored_pi_approval))
        return {}

    monkeypatch.setattr(preflight, "HcClient", unavailable)
    monkeypatch.setattr(app, "_ipc_lifecycle_start", launch)
    if prior_headless is not False:
        assert start(app, member="editor")["running"]
        assert len(launches) == 1
        params, retained, excluded = launches[0]
        assert params["headless"] is True and params["member"] == "editor"
        if prior_headless is None:
            assert retained is None and excluded is False
        else:
            assert retained is not None and retained.status == "stopped" and retained.member == "editor"
            assert retained.cwd is None and excluded is True
        assert probes == []
    else:
        with pytest.raises(DaemonRequestError) as denied:
            start(app, member="editor")
        assert denied.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
        assert launches == []
        assert probes == [socket]


def test_socket_length_refusal_precedes_creation(app, monkeypatch):
    from mobe.core.app.terminals.supervisor import environment

    monkeypatch.setattr(environment, "local_ipc_path_limit", lambda: 24)
    with pytest.raises(DaemonRequestError) as failure:
        start(app, mode="interactive", **_selection(app, "interactive"))
    assert failure.value.code == ipc_errors.TERMINAL_SOCKET_PATH_TOO_LONG
    assert app.agents.current("worker") is None
    assert not app.desired_state.load().harnesses
