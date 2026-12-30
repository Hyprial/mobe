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
"""

from pathlib import Path
import shutil

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import AgentSecretStore, SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application
from tests.support.members.model_binding import MODEL, bind_launch, configure_cells


@pytest.fixture
def app(tmp_path_factory, monkeypatch):
    original = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd, *a, **kw: f"/fake/{cmd}" if cmd in {"pi", "agy"} else original(cmd, *a, **kw),
    )
    instance = _application(tmp_path_factory.mktemp("hc"))
    assert configure_cells(instance, monkeypatch) is not None
    try:
        yield instance
    finally:
        instance._close()
        instance._close_home_lease()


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
    before = app.agents.create("worker", model="before")
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, ref: None)

    def fail(method, params, *, expected_entity_token):
        assert expected_entity_token == before.entity_token
        if concurrent:
            app.agents.rename("worker", "newer")
        raise DaemonRequestError(ipc_errors.HARNESS_START_FAILED, "controlled failure")

    monkeypatch.setattr(app, "_ipc_lifecycle_start", fail)
    with pytest.raises(DaemonRequestError) as failure:
        start(app, harness="agy", model="requested", sessionRef="retained")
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
    app.agents.create("worker")
    bind_launch(app, HarnessLaunchSpec("pi", "worker", False, member="editor"))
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
    original = app.agents.create("worker")
    replacement = []

    def preflight(spec, ref):
        assert app.agents.destroy(
            original.actor, expected_entity_token=original.entity_token
        )
        if recreated:
            replacement.append(app.agents.create("worker", model="new"))

    monkeypatch.setattr(app, "_require_resumable_session", preflight)
    with pytest.raises(DaemonRequestError) as failure:
        start(app, harness="agy", sessionRef="checked", model="requested")
    assert failure.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH
    assert app.agents.current("worker") == (replacement[0] if recreated else None)
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("overrides", [False, True])
def test_stopped_member_retains_its_own_settings(
    app, monkeypatch, overrides
):
    app.agents.create("worker")
    programs = {member: Path(app.state_dir) / member / "pi" for member in ("author", "editor")}
    for member, program in programs.items():
        program.parent.mkdir()
        program.touch()
        app.desired_state.upsert_harness(
            bind_launch(
                app,
                HarnessLaunchSpec(
                    "pi",
                    "worker",
                    False,
                    member=member,
                    command=(str(program),),
                    args=(member,),
                    cwd=str(app.state_dir),
                    session_ref=member,
                    status="stopped",
                ),
            )
        )
    launches = []
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, ref: None)

    def launch(method, params, **kwargs):
        launches.append(params)
        return {"sessionRef": params["sessionRef"]}

    monkeypatch.setattr(app, "_ipc_lifecycle_start", launch)
    cwd = Path(app.state_dir) / "other"
    cwd.mkdir()
    if overrides:
        with pytest.raises(DaemonRequestError) as refusal:
            METHOD_REGISTRY.invoke(
                app,
                "agent.start",
                {"name": "worker", "member": "editor", "sessionRef": "new", "cwd": str(cwd), "args": []},
            )
        assert refusal.value.code == ipc_errors.MODEL_RESUME_MISMATCH
        assert refusal.value.data == {"phase": "resume", "reason": "provenance-missing"}
        assert launches == []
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
    assert launches[0]["args"] == ([] if overrides else ["editor"])
    assert launches[0]["command"] == [str(programs["editor"])]
    assert launches[0]["cwd"] == str(cwd if overrides else app.state_dir)


@pytest.mark.parametrize("found", ["/elsewhere/pi", None])
def test_a_saved_program_that_is_gone_is_looked_up_again(app, monkeypatch, found):
    app.agents.create("worker")
    app.desired_state.upsert_harness(bind_launch(app, HarnessLaunchSpec(
        "pi", "worker", command=(str(Path(app.state_dir) / "gone" / "pi"),), cwd=str(app.state_dir), status="stopped",
    )))
    launches = []
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda _, params, **kwargs: launches.append(params) or {})
    monkeypatch.setattr(shutil, "which", lambda name, **_kwargs: found)
    if found is None:
        with pytest.raises(DaemonRequestError) as refusal:
            start(app)
        assert refusal.value.code == ipc_errors.HARNESS_BINARY_MISSING and not launches
    else:
        start(app)
        assert launches[0]["command"] == [found]


def test_running_member_projection_is_scoped_to_member(app, monkeypatch):
    app.agents.create("worker")
    for member in ("author", "editor"):
        bind_launch(app, HarnessLaunchSpec("pi", "worker", False, member=member))
    statuses = [{"runtime": "pi", "id": "pi:author", "name": "worker", "running": True}]
    monkeypatch.setattr(app._harnesses, "status", lambda: statuses)
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    assert start(app, member="editor")["running"]
    with pytest.raises(DaemonRequestError) as refusal:
        start(app, member="author")
    assert refusal.value.code == "AGENT_ALREADY_RUNNING"
    statuses.clear()
    assert start(app, member="author")["running"]


@pytest.mark.parametrize(
    "source", ["binding", "route", "private", "store", "gateway", "native", "service", "unknown"]
)
def test_interactive_credentials_checked_before_mutation(app, monkeypatch, source):
    from mobe.core.app.application.actors.agent_start import preflight
    from tests.daemon.desired_state.bindings.test_transactions import prepare

    agent = app.agents.create("worker", model="initial")
    if source == "binding":
        prepared = prepare(app.desired_state, agent=agent.agent_id, member=agent.uri)
        app.desired_state.model_binding_store.finalize(
            agent.agent_id, agent.uri, "op-1", prepared.request_digest, 0
        )
    else:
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
            app._agent_registry.grant_secret(
                agent.actor,
                grant_id="g",
                source=SecretSource.USER_PROVIDER
                if source in {"route", "unknown"}
                else SecretSource.AGENT_PRIVATE,
                entry_id="test",
                field_name="key",
                environment_names=("CUSTOM_TOKEN" if source in {"service", "unknown"} else "DEEPSEEK_API_KEY",),
                revision=1,
                prevalidated_route_required=source == "route",
            )
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    spec = HarnessLaunchSpec("pi", "worker", False)
    if source == "binding":
        with pytest.raises(DaemonRequestError) as refusal:
            start(app, model="changed")
        assert refusal.value.code == ipc_errors.MODEL_COMBINATION_UNSUPPORTED
        assert app.agents.current("worker") == agent
        assert app.desired_state.load().harnesses == ()
        return
    with pytest.raises(DaemonRequestError) as unselected:
        start(app, model="changed")
    assert unselected.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
    assert app.agents.current("worker") == agent
    assert app.desired_state.load().harnesses == ()
    if source in {"native", "gateway", "store", "service", "unknown"}:
        assert preflight.requires_secret(app, agent, "pi", logical=False) is False
        preflight.check_member(app, agent, spec, (), logical=False)
    else:
        assert preflight.requires_secret(app, agent, "pi", logical=False) is True
        with pytest.raises(DaemonRequestError) as refusal:
            preflight.check_member(app, agent, spec, (), logical=False)
        assert refusal.value.code == ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
        assert "Magpie model" in str(refusal.value) and "signed in" in str(refusal.value)
        assert app.agents.current("worker") == agent
        assert app.desired_state.load().harnesses == ()
    assert preflight.requires_secret(app, agent, "pi", logical=True) is False
    bind_launch(app, spec)
    assert start(app)["running"]


def test_fresh_interactive_refuses_inherited_setup_token_before_create(app, tmp_path, monkeypatch):
    from mobe.core.app.application.actors.agent_start import preflight

    (tmp_path / "work").mkdir()
    registry = app._agent_registry
    app.agents.create("custodian")
    home = Path(registry.ensure_home("custodian").path)
    AgentSecretStore(home).set(service="claude", field="CLAUDE_CODE_OAUTH_TOKEN", value="fixture-only", actor="custodian", via="daemon", at_ms=1)
    registry.set_default_claude_credential("custodian", "claude")
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/claude")
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args: {})
    assert preflight.requires_secret(app, None, "claude", logical=False) is True
    assert preflight.requires_secret(app, None, "claude", logical=True) is False
    with pytest.raises(DaemonRequestError) as refused:
        preflight.check_member(app, None, HarnessLaunchSpec("claude", "worker", False), (), logical=False)
    assert refused.value.code == ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    with pytest.raises(DaemonRequestError) as unselected:
        start(app, harness="claude", cwd=str(tmp_path / "work"))
    assert unselected.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
    assert app.agents.current("worker") is None
    assert not app.desired_state.load().harnesses


def test_terminal_finishing_blocks_until_that_member_exits(app, monkeypatch):
    from types import SimpleNamespace
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals.supervisor.naming import member_terminal_labels

    agent = app.agents.create("worker")
    bind_launch(app, HarnessLaunchSpec("pi", agent.actor, False, member="author"))
    app.desired_state.upsert_harness(bind_launch(app, HarnessLaunchSpec(
        "pi", agent.actor, False, cwd=str(app.state_dir), member="editor", status="stopped",
    )))
    socket = Path(app.state_dir) / "core.test"
    socket.touch()
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _: socket)
    monkeypatch.setattr(preflight, "probe_socket_alive", lambda _: True)
    terminals = [SimpleNamespace(state="live", labels=member_terminal_labels(agent.agent_id, "editor", "tui", "digest"))]
    monkeypatch.setattr(preflight, "HcClient", lambda _: SimpleNamespace(terminal_list=lambda **kwargs: terminals))
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **kwargs: {})
    with pytest.raises(DaemonRequestError) as failure:
        start(app, member="editor")
    assert failure.value.code == ipc_errors.TERMINAL_STILL_FINISHING
    assert app.agents.current("worker") == agent
    assert start(app, member="author")["running"]
    app.desired_state.remove_harness("pi", agent.actor, "editor")
    app.desired_state.upsert_harness(bind_launch(app, HarnessLaunchSpec(
        "pi", agent.actor, False, cwd=str(app.state_dir), member="editor",
    )))
    with pytest.raises(DaemonRequestError) as running:
        start(app, member="editor")
    assert running.value.code == "AGENT_ALREADY_RUNNING"
    terminals.clear()
    assert start(app, member="editor")["running"]


def test_start_without_desired_row_waits_for_same_member_terminal_to_exit(app, monkeypatch):
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals import HcClient
    from mobe.core.app.terminals.supervisor.naming import member_terminal_labels
    from tests.daemon.terminals.fake_hc import FakeHcServer, fake_hc_endpoint

    agent = app.agents.create("worker", model="before")
    endpoint = fake_hc_endpoint(Path(app.state_dir) / "test-hc.sock")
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
            start(app, harness="agy", member="editor", model="after")
        assert denied.value.code == ipc_errors.TERMINAL_STILL_FINISHING
        assert app.agents.current(agent.actor) == agent
        assert not app.desired_state.load().harnesses and not launches
        client.terminal_kill(draining.address)
        assert client.terminal_get(sibling.address).state == "live"
        assert start(app, harness="agy", member="editor", model="after")["running"]
        assert len(launches) == 1


@pytest.mark.parametrize("prior", [False, True], ids=["no-row", "ended-row"])
def test_a_start_that_cannot_ask_the_terminal_host_is_refused(app, monkeypatch, prior):
    from mobe.core.app.application.actors.agent_start import preflight
    from mobe.core.app.terminals import HcTransportError

    agent = app.agents.create("worker")
    editor_row = bind_launch(app, HarnessLaunchSpec(
        "pi", agent.actor, member="editor", status="stopped",
    ))
    if prior:
        app.desired_state.upsert_harness(editor_row)
    app.desired_state.upsert_harness(bind_launch(app, HarnessLaunchSpec(
        "pi", agent.actor, False, member="author", status="stopped",
    )))
    socket = Path(app.state_dir) / "core.test"
    socket.touch()
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _: socket)
    monkeypatch.setattr(preflight, "probe_socket_alive", lambda _: True)
    probes = []
    launches = []

    def unavailable(path):
        probes.append(path)
        raise HcTransportError()

    monkeypatch.setattr(preflight, "HcClient", unavailable)
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda _, params, **kwargs: launches.append(params) or {})
    with pytest.raises(DaemonRequestError) as denied:
        start(app, member="editor")
    assert denied.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert launches == []
    assert probes == [socket]


def test_socket_length_refusal_precedes_creation(app, monkeypatch):
    from mobe.core.app.terminals.supervisor import environment

    monkeypatch.setattr(environment, "local_ipc_path_limit", lambda: 24)
    for extra in ({}, {"model": MODEL}):
        with pytest.raises(DaemonRequestError) as failure:
            start(app, **extra)
        assert failure.value.code == ipc_errors.TERMINAL_SOCKET_PATH_TOO_LONG
        assert app.agents.current("worker") is None
        assert not app.desired_state.load().harnesses
        assert not app.desired_state.load().model_bindings
