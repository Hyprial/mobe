# Decision record (file header; no inline comments by repository rule):
# - Pins today's resolve_source_target, desired_spec and LandingState.prepare
#   behaviour when TERMINAL_AGENT_TELEPORT_ENABLED is off (default), and pins
#   headless LandingState.prepare even when the switch is on.
"""Pin today's refusal text and headless LandingState behaviour."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.application.model_binding.admission import select
from mobe.core.app.application.model_binding.teleport import LandingState
from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.engine.teleport.protocol import ReceiveRequest
from mobe.core.engine.teleport.target import Landed
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime


class _OfflineGateway:
    def prepare_model(self, model_id: str):
        raise ModelProviderError("gateway_offline")

    def list_models(self):
        raise ModelProviderError("gateway_offline")


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_default_off_desired_spec_refuses_non_headless_with_exact_text(
    harness: str,
) -> None:
    spec = HarnessLaunchSpec(harness, "w1", False, session_ref="sess-1")
    state = DesiredState(harnesses=(spec,))
    target = source_ops.resolve_source_target(state, name="w1")
    assert target == source_ops.SourceTarget(
        "w1", harness, source_ops.ENTRYPOINT_HEADLESS, spec
    )
    app = SimpleNamespace(desired_state=SimpleNamespace(load=lambda: state))
    with pytest.raises(DaemonRequestError) as caught:
        source_ops.desired_spec(app, "w1", harness)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert caught.value.message == (
        f"{harness}:w1 is not a streaming headless worker; "
        "only streaming workers carry a resumable sessionRef"
    )


def test_default_off_desired_spec_refuses_agy_with_exact_text() -> None:
    spec = HarnessLaunchSpec("agy", "w1", True, session_ref="sess-1")
    state = DesiredState(harnesses=(spec,))
    app = SimpleNamespace(desired_state=SimpleNamespace(load=lambda: state))
    with pytest.raises(DaemonRequestError) as caught:
        source_ops.desired_spec(app, "w1", "agy")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert caught.value.message == (
        "agy workers cannot be teleported: only pi, codex, "
        "and claude headless workers can"
    )


@pytest.mark.parametrize("switch", [False, True])
def test_headless_landing_state_stays_headless_and_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    monkeypatch.setattr(
        teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", switch, raising=False
    )
    home = tmp_path / "home"
    home.mkdir()
    registry = AgentRegistry(
        home / "agents.sqlite3", owner="owner-1", machine="node-b", mobe_home=home
    )
    cells, _ = runtime(tmp_path / "cells", org_fs("user:owner-1")[0])
    registrar = AgentCellRegistrar(cells, registry, None)
    store = DesiredStateStore(tmp_path / "desired.json")
    try:
        agent_home = home / "agents" / "worker"
        workspace = agent_home / "workspace"
        workspace.mkdir(parents=True)
        created = registry.create("worker", cwd=str(workspace))
        app = SimpleNamespace(
            agents=registry,
            _agent_registry=registry,
            owner="owner-1",
            desired_state=store,
            _agent_cell_registrar=registrar,
            _cell_runtime=cells,
            model_provider=_OfflineGateway(),
        )
        landed = Landed(
            name="worker",
            uri=created.uri,
            entity_token=created.entity_token,
            home=agent_home,
            cwd=workspace,
            harness="claude",
        )
        request = ReceiveRequest(
            operation_id="op-pin",
            manifest_digest="ab" * 32,
            stream_sha256="cd" * 32,
            harness="claude",
            session_ref="sess-1",
            routines=(),
        )
        selection = {"harness": "claude", "model": "group/work", "transcript": {}}
        landing = LandingState(app)
        spec = landing.prepare(landed, request, selection)
        assert spec.headless is True
        assert spec.status == "stopped"
        assert spec.session_ref == "sess-1"
        landing.persist(landed, spec)
        (persisted,) = store.load().harnesses
        assert persisted.headless is True
        assert persisted.status == "stopped"
        binding = select(app, persisted)
        assert binding.configuration.mode == "headless"
    finally:
        registrar.detach()
        cells.close()
        registry.close()
