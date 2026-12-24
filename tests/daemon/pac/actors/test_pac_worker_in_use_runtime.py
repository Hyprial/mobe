"""The in-use guard on the real daemon runtime, after the worker spec is gone.

Terminal cleanup completes only once the worker's desired spec has been
deactivated, so PAC GC and the destroy recheck always observe a worker
without a spec.  These tests use a real ``DaemonApplication`` (registry, an
interactive member launch row, destroy reservation) and the real
``DaemonActorRuntime``.

Decision (#2469, 2026-12-25): every worker runs in a terminal, so a running
terminal member is not in use because of that, whatever presence answers.
Only an adapter binding holds a worker.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.domain.pac.actors.coordinator import worker_in_use
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.core.domain.pac.actors.gc import PacGc
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application as _registry_application,
)
from tests.support.members import bring_member_online
from tests.support.identity.cell_runtime import registry_cell_runtime


def application(tmp_path: Path):
    app = _registry_application(tmp_path)
    registry_cell_runtime(app)
    return app


def test_a_running_terminal_member_is_not_in_use(tmp_path: Path) -> None:
    app = application(tmp_path)
    app.handle("agent.create", {"name": "wf-terminal"})
    agent = app.agents.require("wf-terminal")
    bring_member_online(app, agent.actor, "session-1", create=False)
    for presence in (app._presence, None):
        app._presence = presence
        assert worker_in_use(DaemonActorRuntime(app).observe("wf-terminal")) == ()


def test_gc_report_carries_an_adapter_bound_refusal_too(tmp_path: Path) -> None:
    """Kills review mutation Y2: the reason is passed through, not fixed."""

    from mobe.core.domain.pac.actors.coordinator import RuntimeObservation

    class _Blind:
        def observe(self, _actor_name: str) -> RuntimeObservation:
            return RuntimeObservation(False)

    app = application(tmp_path)
    app.handle("agent.create", {"name": "wf-pinned"})
    agent = app.agents.require("wf-pinned")
    real_destroy = app._destroy_agent

    def destroy_after_pin(name, **kwargs):
        from tests.support.identity.cell_runtime import bind_adapters

        bind_adapters(app, app.agents.require("wf-pinned"), ("gc-late-adapter",))
        return real_destroy(name, **kwargs)

    class _Application:
        agents = app.agents
        _destroy_agent = staticmethod(destroy_after_pin)

    gc = PacGc(
        state_dir=tmp_path,
        application=_Application(),
        runtime=_Blind(),
        logger=lambda *args, **kwargs: None,
        start_thread=False,
    )
    from mobe.core.domain.pac.actors.gc import _Candidate, _Selection

    gc._select = lambda: _Selection(
        (_Candidate("wf-graph", agent.uri, agent.actor, agent.entity_token),),
        {},
        (),
    )
    try:
        report = gc.run_pass()
    finally:
        gc.close()
    assert report["skipped"] == {"adapter-bound": 1}, report["skipped"]
    assert app.agents.get("wf-pinned") is not None


def test_destroy_recheck_refuses_when_cell_bindings_are_unknown(tmp_path: Path) -> None:
    app = application(tmp_path)
    app.handle("agent.create", {"name": "wf-unknown"})
    agent = app.agents.require("wf-unknown")
    app._cell_runtime = None
    result = app._destroy_agent(
        agent.uri,
        expected_entity_token=agent.entity_token,
        require_unpinned=True,
        require_offline=True,
    )
    assert result["destroyed"] is False
    assert result["reason"] == "adapter-bindings-unknown"
    assert app.agents.get("wf-unknown") is not None
