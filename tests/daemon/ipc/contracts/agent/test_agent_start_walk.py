"""implB2: the agent.start walk — registration, behavior and evidence.

The daemon's background start (create-on-start through the registered
``agent.create`` authority, the running refusal, the lifecycle funnel, the
accepted/running result) and the reviewer-probe harness.  The enumeration of
record lives in the sibling ``inventory/`` package; this module walks the
start side: a new code literal on the start boundary must be declared on
``agent.start`` there, and the behavior here must never claim ``running``
without readiness evidence.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import tempfile
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.agent import lifecycle as lifecycle_catalog
from mobe.kernel import HarnessLaunchSpec, ipc_errors, PortAdmission
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.support.members.model_binding import MODEL, bind_launch, configure_cells, save_agent_model
from tests.support.providers.codex_login import codex_login as codex_login


class _Unused:
    pass


class _ProbeHarnesses:
    def status(self):
        return ()

    def session_refs(self):
        # 0.5.5.3.4 persists a headless Claude worker's native session ref
        # after start (merged into 0.5.5.4, per Allen 2026-11-07).
        return {}




def _application(root: Path):
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.daemon_wiring import daemon_dependencies

    app = DaemonApplication(
        state_dir=root,
        socket_path=root / "d.sock",
        owner="inventory-owner",
        user_id=uid_for("user:inventory-owner"),
        node_id="inventory-node",
        **daemon_dependencies(),
    )
    app._inbox = _Unused()  # type: ignore[assignment]
    app._harnesses = _ProbeHarnesses()  # type: ignore[assignment]
    app._presence = _Unused()  # type: ignore[assignment]
    return app


_HARNESS_BINARIES = frozenset({"claude", "pi", "codex", "agy"})


@pytest.fixture
def app(monkeypatch):
    import shutil as shutil_module

    # agent.start pins the harness binary from PATH (lifecycle_ops); the walk
    # must not depend on whether the host happens to have claude/pi/codex
    # installed (CI runners do not).  Tests that exercise the missing-binary
    # refusal patch ``which`` again themselves.
    real_which = shutil_module.which
    monkeypatch.setattr(
        shutil_module,
        "which",
        lambda name, *args, **kwargs: (
            f"/fake/bin/{name}"
            if name in _HARNESS_BINARIES
            else real_which(name, *args, **kwargs)
        ),
    )
    with tempfile.TemporaryDirectory(prefix="mobe-start-walk-") as directory:
        application = _application(Path(directory))
        try:
            assert configure_cells(application, monkeypatch) is not None
            yield application
        finally:
            application._close()
            application._close_home_lease()


def _wire_af_unix(app, method: str, params: dict) -> dict:
    import json as json_module
    import socket
    import threading

    server, client = socket.socketpair()
    client.settimeout(10)
    thread = threading.Thread(target=app._serve_client, args=(server,))
    thread.start()
    try:
        client.sendall(
            json_module.dumps(
                dict(version=1, id="inventory", method=method, params=params)
            ).encode()
            + b"\n"
        )
        received = bytearray()
        while b"\n" not in received:
            data = client.recv(65536)
            if not data:
                break
            received.extend(data)
        return json_module.loads(bytes(received))
    finally:
        client.close()
        thread.join(10)
        assert not thread.is_alive()


def _desired_harness(app) -> None:
    from mobe.kernel import HarnessLaunchSpec

    app.agents.create("alpha")
    app.desired_state.upsert_harness(
        HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(app.state_dir))
    )


class _SettledBase:
    crashed = False

    def __init__(self, _error_code: str | None = None) -> None:
        pass

    def submit(self, _operation):
        return PortAdmission.ACCEPTED

    def wait(self, operation_id: str, _timeout: float):
        from mobe.core.app.lifecycle_manager.vocabulary import (
            LifecycleResult,
            LifecycleState,
        )

        return LifecycleResult(
            operation_id=operation_id,
            state=LifecycleState.COMPLETED,
            completed_effects=(),
            compensated_effects=(),
            error=None,
            error_code=None,
        )

    def drain(self, _timeout: float) -> bool:
        return True


def test_agent_start_is_registered_with_its_real_handler(app) -> None:
    from mobe.core.edge.api.interface import daemon_catalog

    assert lifecycle_catalog.AGENT_START in METHOD_REGISTRY
    binding = METHOD_REGISTRY.get("agent.start")
    assert binding is not None and binding.handler is not None
    names = {entry["name"] for entry in daemon_catalog()["methods"]}
    assert "agent.start" in names
    assert lifecycle_catalog.AGENT_START_SPEC is not None
    assert ipc_errors.DAEMON_NOT_READY not in {
        e.code for e in lifecycle_catalog.AGENT_START_SPEC.errors
    }



def test_agent_start_launches_a_registered_agent_through_the_funnel(app) -> None:
    class _SettlingManager(_SettledBase):
        def wait(self, operation_id: str, _timeout: float):
            from mobe.core.app.lifecycle_manager.vocabulary import (
                LifecycleResult,
                LifecycleState,
            )

            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.COMPLETED,
                completed_effects=(),
                compensated_effects=(),
                error=None,
                error_code=None,
            )

    class _ReadyHarnesses:
        def status(self):
            return ()

        def session_refs(self):
            return {}

        def wait_ready(self, harness, name, timeout):
            return True

    app._harnesses = _ReadyHarnesses()
    app.agents.create("alpha")
    app.desired_state.upsert_harness(bind_launch(
        app, HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(app.state_dir)),
    ))
    app._lifecycle_manager = _SettlingManager("DAEMON_START_FAILED")
    routed = METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha"})
    assert routed == {"ok": True, "accepted": True, "running": True}


def test_agent_start_reports_running_false_without_readiness_evidence(app) -> None:
    from mobe.core.app.lifecycle_manager.vocabulary import (
        LifecycleResult,
        LifecycleState,
    )
    from mobe.kernel import HarnessLaunchSpec

    class _UnconfirmedManager:
        crashed = False

        def submit(self, _operation):
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float):
            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.COMPLETED,
                completed_effects=(),
                compensated_effects=(),
                error=None,
                error_code=None,
            )

        def drain(self, _timeout: float) -> bool:
            return True

    app.agents.create("alpha")
    app.desired_state.upsert_harness(bind_launch(
        app, HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(app.state_dir)),
    ))
    app._lifecycle_manager = _UnconfirmedManager()
    routed = METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha"})
    assert routed == {"ok": True, "accepted": True, "running": False}


def test_agent_start_refuses_a_second_start_before_any_mutation(app) -> None:

    submissions: list[str] = []

    class _CountingManager:
        crashed = False

        def submit(self, operation):
            submissions.append(operation.operation_id)
            return PortAdmission.ACCEPTED

        def wait(self, _operation_id: str, _timeout: float):
            raise AssertionError("never waited in this test")

        def drain(self, _timeout: float) -> bool:
            return True

    app.agents.create("alpha")
    from mobe.identity import AgentBinding, RUNTIME_HEADLESS

    live = AgentBinding(
        actor=app.agents.get("alpha").actor,
        harness="claude",
        runtime=RUNTIME_HEADLESS,
        session_id=None,
        bound_at_ms=1760000000000,
        revision=1,
    )
    app._agent_liveness.live_binding = lambda actor: live  # type: ignore[method-assign]
    app._lifecycle_manager = _CountingManager()
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha", "harness": "claude"})
    assert refused.value.code == "AGENT_ALREADY_RUNNING"
    assert set(refused.value.data) == {
        "actor",
        "existing",
        "requestedHarness",
        "requestedRuntime",
    }
    assert submissions == []


def test_agent_start_needs_a_harness_for_an_unknown_agent(app) -> None:
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "ghost"})
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT


def test_agent_start_refuses_an_adapter_harness(app) -> None:
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "x", "harness": "lark"})
    assert refused.value.code == "USE_ADAPTER_COMMAND"


def test_agent_start_creates_a_missing_agent_through_agent_create(app) -> None:
    class _SettlingManager:
        crashed = False

        def submit(self, _operation):
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float):
            from mobe.core.app.lifecycle_manager.vocabulary import (
                LifecycleResult,
                LifecycleState,
            )

            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.COMPLETED,
                completed_effects=(),
                compensated_effects=(),
                error=None,
                error_code=None,
            )

        def drain(self, _timeout: float) -> bool:
            return True

    app._lifecycle_manager = _SettlingManager()
    assert app.agents.get("fresh") is None
    routed = METHOD_REGISTRY.invoke(
        app, "agent.start", {"name": "fresh", "harness": "claude", "model": MODEL}
    )
    assert routed["accepted"] is True
    assert app.agents.get("fresh") is not None
    assert app.agents.get("fresh").preferred_harness == "claude"


def test_agent_start_over_af_unix_is_accepted_with_evidence(app) -> None:
    from mobe.kernel import HarnessLaunchSpec

    class _SettlingManager:
        crashed = False

        def submit(self, _operation):
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float):
            from mobe.core.app.lifecycle_manager.vocabulary import (
                LifecycleResult,
                LifecycleState,
            )

            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.COMPLETED,
                completed_effects=(),
                compensated_effects=(),
                error=None,
                error_code=None,
            )

        def drain(self, _timeout: float) -> bool:
            return True

    class _ReadyHarnesses:
        def status(self):
            return ()

        def session_refs(self):
            return {}

        def wait_ready(self, harness, name, timeout):
            return True

    app._harnesses = _ReadyHarnesses()
    app.agents.create("alpha")
    app.desired_state.upsert_harness(bind_launch(
        app, HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(app.state_dir)),
    ))
    app._lifecycle_manager = _SettlingManager()
    response = _wire_af_unix(app, "agent.start", {"name": "alpha"})
    assert response["result"] == {"ok": True, "accepted": True, "running": True}


def test_agent_start_pins_the_harness_binary_into_the_launch(
    app, monkeypatch, codex_login
) -> None:
    import shutil as shutil_module

    launched: list[dict] = []
    original = app._ipc_lifecycle_start

    def spy(method, params):
        launched.append(dict(params))
        return original(method, params)

    app._ipc_lifecycle_start = spy  # type: ignore[method-assign]
    monkeypatch.setattr(
        shutil_module, "which", lambda name: f"/fake/bin/{name}"
    )
    app._lifecycle_manager = _SettledBase()
    routed = METHOD_REGISTRY.invoke(app, "agent.start", {"name": "w", "harness": "codex", "model": MODEL})
    assert routed["accepted"] is True
    assert launched[0]["command"] == ["/fake/bin/codex"]
    assert launched[0]["provider"] == "codex"
    assert launched[0]["headless"] is False


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
@pytest.mark.parametrize("existing", [False, True])
def test_agent_start_refuses_a_missing_binary_before_mutating_the_agent(
    app, monkeypatch, harness, existing
) -> None:
    import shutil as shutil_module

    if existing:
        app.agents.create("w")
    before = app.agents.get("w")
    desired_before = app.desired_state.load()
    monkeypatch.setattr(shutil_module, "which", lambda name: None)
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "w", "harness": harness})
    assert refused.value.code == "HARNESS_BINARY_MISSING"
    assert "binary not found" in str(refused.value)
    assert refused.value.data is None
    wire = _wire_af_unix(app, "agent.start", {"name": "w", "harness": harness})
    assert wire["error"]["code"] == "HARNESS_BINARY_MISSING"
    assert app.agents.get("w") == before
    assert app.desired_state.load() == desired_before


# --- implB3 (revB2 B2-2): the existing-Agent path updates before the attempt --


def _existing_agent(app, *, with_model=False, **kwargs) -> None:
    app.agents.create("alpha", **kwargs)
    spec = HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(app.state_dir))
    if with_model:
        spec = bind_launch(app, spec)
    app.desired_state.upsert_harness(spec)


class _FailingManager:
    crashed = False

    def __init__(self, error_code: str = "DAEMON_START_FAILED") -> None:
        self._error_code = error_code

    def submit(self, _operation):
        from mobe.kernel import PortAdmission

        return PortAdmission.ACCEPTED

    def wait(self, operation_id: str, _timeout: float):
        from mobe.core.app.lifecycle_manager.vocabulary import (
            LifecycleResult,
            LifecycleState,
        )

        return LifecycleResult(
            operation_id=operation_id,
            state=LifecycleState.FAILED,
            completed_effects=(),
            compensated_effects=(),
            error=f"terminal failure: {self._error_code}",
            error_code=self._error_code,
        )

    def drain(self, _timeout: float) -> bool:
        return True


def test_failed_start_still_updates_the_requested_model(
    app, monkeypatch
) -> None:
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")
    _existing_agent(app, provider="deepseek", model="m1")
    app._lifecycle_manager = _FailingManager()
    with pytest.raises(Exception) as failed:
        METHOD_REGISTRY.invoke(
            app, "agent.start", {"name": "alpha", "model": MODEL}
        )
    assert failed.value.code == "DAEMON_START_FAILED"
    agent = app.agents.get("alpha")
    assert agent.model == MODEL, (
        "a failed start must keep the old create-before-attempt ordering: "
        "the requested model is stored before the launch attempt"
    )


def test_native_provider_start_without_a_saved_model_leaves_intent_intact(app) -> None:
    from mobe.kernel import DaemonRequestError

    _existing_agent(app, provider="deepseek", model="m1")
    prior = app.agents.get("alpha")
    desired = app.desired_state.load()
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(
            app,
            "agent.start",
            {"name": "alpha", "provider": "openai", "model": "m1"},
        )
    assert refused.value.code == "MODEL_CONFIGURATION_INCOMPLETE"
    assert app.agents.get("alpha") == prior
    assert app.desired_state.load() == desired


def test_failed_start_still_updates_runtime_capabilities(app, monkeypatch) -> None:
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")
    _existing_agent(app)
    save_agent_model(app, "alpha", "codex")
    app._lifecycle_manager = _FailingManager()
    with pytest.raises(Exception):
        METHOD_REGISTRY.invoke(
            app, "agent.start", {"name": "alpha", "harness": "codex"}
        )
    agent = app.agents.get("alpha")
    assert agent.capabilities.get("harness") == "codex", (
        "the runtime-capability update must precede the launch attempt"
    )


def test_start_with_another_harness_keeps_the_registered_default(app, monkeypatch) -> None:
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")
    _existing_agent(app, preferred_harness="claude")
    save_agent_model(app, "alpha", "codex")
    app._lifecycle_manager = _FailingManager()
    with pytest.raises(Exception):
        METHOD_REGISTRY.invoke(
            app, "agent.start", {"name": "alpha", "harness": "codex"}
        )
    agent = app.agents.get("alpha")
    assert agent.capabilities.get("harness") == "codex"
    assert agent.preferred_harness == "claude", (
        "agent.start may move this run to another harness but must not "
        "rewrite the registered default"
    )


def test_running_refusal_still_precedes_every_mutation(app) -> None:
    from mobe.identity import AgentBinding, RUNTIME_HEADLESS

    _existing_agent(app, model="m1")
    live = AgentBinding(
        actor=app.agents.get("alpha").actor,
        harness="claude",
        runtime=RUNTIME_HEADLESS,
        session_id=None,
        bound_at_ms=1760000000000,
        revision=1,
    )
    app._agent_liveness.live_binding = lambda actor: live  # type: ignore[method-assign]
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(
            app, "agent.start", {"name": "alpha", "model": "m2"}
        )
    assert refused.value.code == "AGENT_ALREADY_RUNNING"
    assert app.agents.get("alpha").model == "m1"


# --- implB3 (revB2 B2-3): typed translation at the start boundary -------------


def test_agent_start_surfaces_invalid_name_as_a_typed_daemon_request_error(
    app,
) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.kernel import DaemonRequestError

    with pytest.raises(DaemonRequestError) as routed:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "bad name!"})
    assert routed.value.code == "INVALID_AGENT_NAME"

    response = _wire_af_unix(app, "agent.start", {"name": "bad name!"})
    assert response["error"]["code"] == "INVALID_AGENT_NAME"


# --- I2 (UUID addressing merge): id-form agent.start inputs -------------------


def test_agent_start_resolves_every_spelling_of_a_registered_agent(app) -> None:
    """id URI, ``a.`` id, name and live display name reach the one record.

    The desired-state intent is keyed by the actor, so the durable cwd must
    survive every spelling, and no spelling may create a second record.
    """

    agent = app.agents.create("alpha")
    desired_cwd = app.state_dir / "desired-cwd"
    desired_cwd.mkdir()
    app.desired_state.upsert_harness(bind_launch(
        app, HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(desired_cwd)),
    ))
    app._lifecycle_manager = _SettledBase()
    launches: list[dict] = []

    def record_launch(method, launch):
        launches.append(dict(launch))
        return {"ok": True}

    app._ipc_lifecycle_start = record_launch  # type: ignore[method-assign]
    app.agents.rename("alpha", "renamed")
    for spelling in (agent.uri, agent.agent_id, "alpha", "renamed"):
        routed = METHOD_REGISTRY.invoke(app, "agent.start", {"name": spelling})
        assert routed["accepted"] is True, spelling
        assert launches[-1]["name"] == "alpha", spelling
        assert launches[-1]["cwd"] == str(desired_cwd), spelling
    assert [item.actor for item in app.agents.list()] == ["alpha"]


def test_agent_start_refuses_the_retired_user_proxy_kind(app) -> None:
    from mobe.kernel import DaemonRequestError

    app.agents.create("relay")
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "relay", "harness": "user-proxy"})
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert "durable launch intent" not in str(refused.value)


def test_a_fenced_start_never_creates_a_record_early(app) -> None:
    from mobe.kernel import DaemonRequestError

    with pytest.raises(DaemonRequestError) as refused:
        app._ipc_lifecycle_start(
            "lifecycle.start",
            {
                "provider": "claude",
                "name": "ghost",
                "headless": False,
                "args": [],
                "cwd": str(app.state_dir),
            },
            expected_entity_token="stale-token",
        )
    assert refused.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH
    assert app.agents.get("ghost") is None
    # The record can also vanish between the fence read and the early create:
    # a fenced start still never mints one behind its refusal.
    spec = HarnessLaunchSpec("claude", "ghost", headless=True)
    app._create_record_before_start(spec, fenced=True)
    assert app.agents.get("ghost") is None
    app._create_record_before_start(spec)
    assert app.agents.get("ghost") is not None


def test_lifecycle_start_resolves_every_spelling_of_a_renamed_agent(app) -> None:
    """Raw lifecycle.start (interactive/terminal starts) keys on the actor too.

    A display name must not become the harness spec name: the desired-state
    intent, its learned session ref and the workspace are keyed by the actor.
    """

    agent = app.agents.create("alpha")
    app.desired_state.upsert_harness(bind_launch(
        app,
        HarnessLaunchSpec(
            "claude",
            "alpha",
            headless=True,
            cwd=str(app.state_dir),
            session_ref="learned-session",
        ),
    ))
    app.agents.rename("alpha", "renamed")

    class _Captured(Exception):
        pass

    specs: list = []

    def capture(spec):
        specs.append(spec)
        raise _Captured

    app._lifecycle_spec = capture  # type: ignore[method-assign]
    for spelling in ("renamed", agent.agent_id, agent.uri):
        with pytest.raises(_Captured):
            app._ipc_lifecycle_start(
                "lifecycle.start",
                {
                    "provider": "claude",
                    "name": spelling,
                    "headless": False,
                    "args": [],
                    "cwd": str(app.state_dir),
                },
            )
        assert specs[-1].name == "alpha", spelling
        assert specs[-1].session_ref == "learned-session", spelling
    assert [item.actor for item in app.agents.list()] == ["alpha"]
    assert [item.name for item in app.desired_state.load().harnesses] == ["alpha"]


def test_start_cwd_overrides_old_intent_and_survives_a_failed_launch(app) -> None:
    _existing_agent(app, with_model=True)
    project = app.state_dir / 'project'
    project.mkdir()
    launches = []

    def capture(method, params):
        launches.append(dict(params))
        raise RuntimeError('controlled launch failure')

    app._ipc_lifecycle_start = capture
    with pytest.raises(Exception):
        METHOD_REGISTRY.invoke(app, 'agent.start', {'name': 'alpha', 'cwd': str(project)})
    assert launches and launches[0]['cwd'] == str(project)
    assert app.agents.get('alpha').cwd == str(project)
    assert app.agents.get('alpha').actor == 'alpha'


@pytest.mark.parametrize('bad_cwd', ['relative', '~/project', 'missing', 'file'])
def test_start_rejects_bad_explicit_cwd_before_mutation(app, bad_cwd) -> None:
    _existing_agent(app, with_model=True)
    old = app.agents.get('alpha')
    candidate = bad_cwd
    if bad_cwd in {'missing', 'file'}:
        path = app.state_dir / bad_cwd
        if bad_cwd == 'file':
            path.write_text('not a directory')
        candidate = str(path)
    launches = []
    app._ipc_lifecycle_start = lambda *args: launches.append(args)
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, 'agent.start', {'name': 'alpha', 'cwd': candidate})
    assert refused.value.code == (
        'HARNESS_CWD_MISSING' if bad_cwd in {'missing', 'file'} else ipc_errors.INVALID_ARGUMENT
    )
    assert app.agents.get('alpha') == old
    assert launches == []


def test_running_agent_refuses_new_cwd_before_record_update(app) -> None:
    from mobe.identity import AgentBinding, RUNTIME_HEADLESS

    _existing_agent(app)
    old = app.agents.get('alpha')
    project = app.state_dir / 'new-project'
    project.mkdir()
    app._agent_liveness.live_binding = lambda actor: AgentBinding(
        actor=old.actor, harness='claude', runtime=RUNTIME_HEADLESS,
        session_id=None, bound_at_ms=1760000000000, revision=1,
    )
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, 'agent.start', {'name': 'alpha', 'cwd': str(project)})
    assert refused.value.code == 'AGENT_ALREADY_RUNNING'
    assert app.agents.get('alpha') == old


@pytest.mark.parametrize("cwd_params", [{}, {"cwd": None}])
def test_start_without_cwd_keeps_prior_launch_directory(app, cwd_params) -> None:
    _existing_agent(app, with_model=True)
    launches = []
    app._ipc_lifecycle_start = lambda method, params: launches.append(dict(params)) or {"readiness": "unconfirmed"}
    result = _wire_af_unix(app, 'agent.start', {'name': 'alpha', **cwd_params})
    assert result['result']['accepted'] is True
    assert launches[0]['cwd'] == str(app.state_dir)
    assert app.agents.get('alpha').cwd == str(app.state_dir)


@pytest.mark.parametrize("stored", [(), ("--approve",)])
def test_pi_start_approval_carries_explicit_cwd_without_editing_stored_args(app, stored):
    app.agents.create("alpha", preferred_harness="pi", harness_args={"pi": list(stored)})
    save_agent_model(app, "alpha", "pi")
    original_args = app.agents.get("alpha").harness_args
    captured = []

    class Captured(Exception):
        pass

    def capture(spec):
        captured.append(spec)
        raise Captured

    app._lifecycle_spec = capture
    with pytest.raises(Captured):
        app.start_agent({"name": "alpha", "approve": True, "cwd": str(app.state_dir)})
    assert captured[0].args == ("--approve",)
    assert captured[0].cwd == str(app.state_dir.resolve(strict=True))
    assert app.agents.get("alpha").harness_args == original_args
    restored = HarnessLaunchSpec.from_json(captured[0].to_json(), "approved launch")
    assert restored.args == ("--approve",)
    assert restored.cwd == str(app.state_dir.resolve(strict=True))


@pytest.mark.parametrize("params,code", [
    ({"harness": "pi", "approve": False}, "HARNESS_LAUNCH_UNTRUSTED"),
    ({"harness": "pi", "approve": True}, "INVALID_ARGUMENT"),
    ({"harness": "pi", "approve": True, "cwd": None}, "INVALID_ARGUMENT"),
    ({"harness": "pi", "approve": True, "cwd": " "}, "INVALID_ARGUMENT"),
    ({"harness": "pi", "approve": True, "cwd": "relative"}, "INVALID_ARGUMENT"),
    ({"harness": "claude", "approve": True}, "INVALID_ARGUMENT"),
    ({"harness": "codex", "approve": False}, "INVALID_ARGUMENT"),
    ({"harness": "pi", "approve": "true"}, "INVALID_ARGUMENT"),
])
def test_pi_start_approval_refusal_precedes_create_and_launch(app, params, code):
    app.agents.create("alpha", preferred_harness="pi", harness_args={"pi": ["--approve"]})
    save_agent_model(app, "alpha", params["harness"])
    before = app.agents.get("alpha")
    launches = []
    app._ipc_lifecycle_start = lambda *args: launches.append(args)
    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha", **params})
    assert refused.value.code == code
    assert app.agents.get("alpha") == before
    assert launches == []


def test_pi_start_approved_request_is_admitted_by_declared_schema(app):
    project = app.state_dir / "project"
    project.mkdir()
    launches = []
    app._ipc_lifecycle_start = lambda method, params: launches.append(params) or {"readiness": "unconfirmed"}
    result = _wire_af_unix(app, "agent.start", {
        "name": "fresh", "harness": "pi", "approve": True, "cwd": str(project), "model": MODEL,
    })
    assert result.get("result") == {"ok": True, "accepted": True, "running": False}, result
    assert launches[0]["args"] == ["--approve"]
    assert app.agents.get("fresh").args_for("pi") == ()


def test_pi_start_approval_persists_canonical_cwd_not_a_retargetable_alias(app):
    save_agent_model(app, "alpha", "pi")
    project = app.state_dir / "project"
    other = app.state_dir / "other"
    project.mkdir()
    other.mkdir()
    alias = app.state_dir / "selected"
    alias.symlink_to(project, target_is_directory=True)
    launches = []
    app._ipc_lifecycle_start = lambda method, params: launches.append(dict(params)) or {"readiness": "unconfirmed"}
    METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha", "approve": True, "cwd": str(alias)})
    alias.unlink()
    alias.symlink_to(other, target_is_directory=True)
    assert launches[0]["cwd"] == str(project.resolve(strict=True))
    assert Path(launches[0]["cwd"]).resolve(strict=True) != alias.resolve(strict=True)
    assert app.agents.get("alpha").cwd == str(project.resolve(strict=True))


def _fenced_launch(app, name: str) -> dict[str, object]:
    return {"provider": "claude", "name": name, "headless": False, "args": [], "cwd": str(app.state_dir), "model": MODEL}


def test_fenced_start_with_model_never_creates_a_record_early(app) -> None:
    from mobe.kernel import DaemonRequestError

    with pytest.raises(DaemonRequestError) as refused:
        app._ipc_lifecycle_start("lifecycle.start", _fenced_launch(app, "ghost-with-model"), expected_entity_token="stale-token")
    assert refused.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH
    assert app.agents.get("ghost-with-model") is None
    desired = app.desired_state.load()
    assert desired.model_bindings == () and desired.model_binding_operations == ()


def test_fenced_start_with_model_rejects_disappearance_after_first_read(app, monkeypatch) -> None:
    from mobe.core.app.application.model_binding.cleanup import mark_destroy, purge_deleted
    from mobe.core.app.application.model_binding.configure import choice as model_choice
    from mobe.kernel import DaemonRequestError

    vanished = app.agents.create("vanish-mid-start")
    app._agent_cell_registrar.settle(vanished.actor)
    real_get, reads = app.agents.get, {"count": 0, "destroyed": False}

    def disappear_after_entry_check(actor):
        result = real_get(actor)
        if actor == vanished.actor:
            reads["count"] += 1
            if reads["count"] == 2:
                assert app.agents.destroy(vanished.actor, expected_entity_token=vanished.entity_token)
                reads["destroyed"] = True
        return result

    monkeypatch.setattr(app.agents, "get", disappear_after_entry_check)
    with pytest.raises(DaemonRequestError) as refused:
        app._ipc_lifecycle_start("lifecycle.start", _fenced_launch(app, vanished.actor), expected_entity_token=vanished.entity_token)
    monkeypatch.setattr(app.agents, "get", real_get)
    assert reads["destroyed"] is True and reads["count"] >= 3
    assert refused.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH and app.agents.get(vanished.actor) is None
    assert app.desired_state.load().model_bindings == () and app.desired_state.load().model_binding_operations == ()

    reborn = app.agents.create("reborn-mid-start")
    app._agent_cell_registrar.settle(reborn.actor)
    app.desired_state.upsert_harness(HarnessLaunchSpec("claude", reborn.actor, headless=False, cwd=str(app.state_dir)))
    retired_calls: list[object] = []
    monkeypatch.setattr(model_choice, "_end", lambda *args: retired_calls.append(args))
    real_list_models, replaced = app.model_provider.list_models, {}

    def replace_during_authorize():
        models = real_list_models()
        if "agent" not in replaced:
            assert app.agents.destroy(reborn.actor, expected_entity_token=reborn.entity_token)
            replacement = app.agents.create(reborn.actor)
            app._agent_cell_registrar.settle(replacement.actor)
            replaced["agent"] = replacement
        return models

    monkeypatch.setattr(app.model_provider, "list_models", replace_during_authorize)
    with pytest.raises(DaemonRequestError) as conflict:
        app._ipc_lifecycle_start("lifecycle.start", _fenced_launch(app, reborn.actor), expected_entity_token=reborn.entity_token)
    monkeypatch.setattr(app.model_provider, "list_models", real_list_models)
    assert conflict.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH and retired_calls == []
    current = app.agents.get(reborn.actor)
    assert current == replaced["agent"] and current.entity_token != reborn.entity_token
    cell = app._cell_runtime.lookup(current.cell_id)
    assert cell is not None and (cell.param("cell.members") or {}).get(current.uri, {}).get("model") is None

    purged = app.agents.create("purged-before-prepare")
    app._agent_cell_registrar.settle(purged.actor)
    from mobe.core.runtime.agent.desired_state.bindings.store import ModelBindingStore

    real_prepare_tx = ModelBindingStore._prepare_in_tx
    tx_calls: list[str | None] = []

    def spy_prepare_tx(db, agent_id, member_id, op_id, expected_rev, cfg, limit, coord, token, live):
        tx_calls.append(token)
        return real_prepare_tx(db, agent_id, member_id, op_id, expected_rev, cfg, limit, coord, token, live)

    monkeypatch.setattr(ModelBindingStore, "_prepare_in_tx", staticmethod(spy_prepare_tx))
    real_prepare, purge_ran = app.desired_state.model_binding_store.prepare, {"done": False}

    def complete_destroy_before_prepare(*args, **kwargs):
        if not purge_ran["done"]:
            purge_ran["done"] = True
            attempt = f"plan:{purged.agent_id}"
            mark_destroy(app, purged, attempt)
            assert app.agents.destroy(purged.actor, expected_entity_token=purged.entity_token)
            purge_deleted(app, purged.agent_id, purged.entity_token, attempt)
            assert app.desired_state.load().model_agent_lifecycle == ()
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(app.desired_state.model_binding_store, "prepare", complete_destroy_before_prepare)
    with pytest.raises(DaemonRequestError) as stale:
        app._ipc_lifecycle_start("lifecycle.start", _fenced_launch(app, purged.actor), expected_entity_token=purged.entity_token)
    monkeypatch.setattr(app.desired_state.model_binding_store, "prepare", real_prepare)
    assert purge_ran["done"] is True and tx_calls == [purged.entity_token]
    assert stale.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH
    desired = app.desired_state.load()
    assert desired.model_bindings == () and desired.model_binding_operations == () and desired.model_agent_lifecycle == ()

    live = app.agents.create("live-fenced-model")
    app._agent_cell_registrar.settle(live.actor)
    app._lifecycle_manager = _SettledBase()
    routed = app._ipc_lifecycle_start("lifecycle.start", _fenced_launch(app, live.actor), expected_entity_token=live.entity_token)
    assert routed["ok"] is True and tx_calls == [purged.entity_token, live.entity_token]
    saved_bindings = [row for row in app.desired_state.load().model_bindings if row.agent_id == live.agent_id]
    assert len(saved_bindings) == 1 and saved_bindings[0].configuration.model == MODEL


def test_fenced_agent_start_keeps_original_incarnation_after_prepare(app, monkeypatch) -> None:
    from mobe.core.app.application.actors import agent_start as agent_start_mod
    from mobe.core.app.application.model_binding import admission
    from mobe.kernel import DaemonRequestError

    for stage, replace_after in (("prepare", False), ("prepare", True), ("check", True)):
        name = f"fenced-{stage}-{'replaced' if replace_after else 'vanished'}"
        original = app.agents.create(name)
        app.desired_state.upsert_harness(bind_launch(
            app, HarnessLaunchSpec("claude", name, headless=False, cwd=str(app.state_dir), session_ref="sess-1", status="stopped"),
        ))
        launches, mutated = [], []
        monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **kwargs: launches.append((args, kwargs)))

        def mutate():
            assert app.agents.destroy(original.actor, expected_entity_token=original.entity_token)
            if replace_after:
                replacement = app.agents.create(name)
                app._agent_cell_registrar.settle(replacement.actor)
                save_agent_model(app, name, "claude")
                assert replacement.entity_token != original.entity_token
            mutated.append(True)

        with monkeypatch.context() as patch:
            if stage == "prepare":
                real_prepare = admission.prepare_start
                patch.setattr(admission, "prepare_start", lambda application, spec, **kw: (real_prepare(application, spec, **kw), mutate())[0])
            else:
                real_check = agent_start_mod.check_member
                patch.setattr(agent_start_mod, "check_member", lambda *args, **kw: (real_check(*args, **kw), mutate())[0])
            with pytest.raises(DaemonRequestError) as refused:
                METHOD_REGISTRY.invoke(app, "agent.start", {"name": name, "harness": "claude", "sessionRef": "sess-1"})
        assert mutated == [True] and refused.value.code == ipc_errors.AGENT_INCARNATION_MISMATCH and launches == []
        current = app.agents.get(name)
        assert (current is not None and current.entity_token != original.entity_token) if replace_after else (current is None)


def test_readonly_preflight_refusals_with_model_never_create_agent(app, monkeypatch) -> None:
    import shutil as shutil_module
    from mobe.kernel import DaemonRequestError

    with pytest.raises(DaemonRequestError) as untrusted:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "fresh-untrusted", "harness": "pi", "approve": False, "model": MODEL})
    assert untrusted.value.code == "HARNESS_LAUNCH_UNTRUSTED" and app.agents.get("fresh-untrusted") is None
    monkeypatch.setattr(shutil_module, "which", lambda name: None)
    with pytest.raises(DaemonRequestError) as missing:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "fresh-missing-bin", "harness": "claude", "model": MODEL})
    assert missing.value.code == "HARNESS_BINARY_MISSING" and app.agents.get("fresh-missing-bin") is None
