"""Scale-cost contracts for Agent and PAC actor observation paths.

S9 layer F (2026-12-09) deleted the SessionActor, so its heartbeat and
refresh persistence cost contracts are removed with it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.runtime.agent.desired_state import (
    DesiredState,
)
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.core.domain.cells.kinds.agent.actor.ports import (
    AgentMutationCompleted,
    BindAgentCommand,
)
from mobe.kernel import HarnessLaunchSpec
from mobe.core.app.daemon_wiring import (
    daemon_dependencies as _daemon_dependencies,
)
from tests.support.scaling import assert_flat, at_scales


OWNER = "scale-owner"
NODE = "scale-node"
SCALE = 12


class _Harnesses:
    def __init__(self, rows: tuple[dict[str, object], ...]) -> None:
        self.rows = rows

    def status(self) -> tuple[dict[str, object], ...]:
        return self.rows


class _Presence:
    def online_actors(self) -> tuple[str, ...]:
        return ()

    def actor_online(self, _actor: str) -> bool:
        return False

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class _CountingDesiredState:
    """Count loads on the store *instance* the app already holds.

    Patching the instance (not replacing ``app.desired_state``) also counts
    loads through references captured at construction, such as the one
    AgentSessionDomains/AgentActor keep (review 907 on #1178).
    """

    def __init__(self, store: Any) -> None:
        self._store = store
        self._real = store.load
        self.loads = 0

        def counting_load(*args: Any, **kwargs: Any) -> object:
            self.loads += 1
            return self._real(*args, **kwargs)

        store.load = counting_load

    def restore(self) -> None:
        self._store.load = self._real


def _application(root: Path) -> DaemonApplication:
    app = DaemonApplication(
        state_dir=root,
        socket_path=root / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        **_daemon_dependencies(),
    )
    app._inbox = InboxService(  # type: ignore[assignment]
        root / "inbox.sqlite3", MemoryDeliveryTransport()
    )
    app._presence = _Presence()  # type: ignore[assignment]
    return app


def _seed_supervisor(app: DaemonApplication, size: int) -> str:
    rows: list[dict[str, object]] = []
    for index in range(size):
        name = f"worker-{index:03d}"
        app.desired_state.upsert_harness(
            HarnessLaunchSpec(harness="pi", name=name, headless=True)
        )
        rows.append(
            {
                "id": f"pi:{name}",
                "runtime": "pi",
                "name": name,
                "running": True,
                "pid": 30_000 + index,
            }
        )
    app._harnesses = _Harnesses(tuple(rows))  # type: ignore[assignment]
    return str(rows[-1]["name"])


def _bind_loads(root: Path, size: int) -> int:
    app = _application(root)
    try:
        name = _seed_supervisor(app, size)
        actor_uri = app.agents.create(name).uri
        domains = app._agent_session_domains
        first = BindAgentCommand("bind-first", actor_uri, "pi", "headless", "s1")
        domains.call_agent(first, AgentMutationCompleted)

        counting = _CountingDesiredState(app.desired_state)
        try:
            exact = BindAgentCommand("bind-exact", actor_uri, "pi", "headless", "s1")
            result = domains.call_agent(exact, AgentMutationCompleted)
        finally:
            counting.restore()
        assert not result.changed
        return counting.loads
    finally:
        app._close()


def test_heartbeat_bind_desired_state_loads_are_flat(tmp_path: Path) -> None:
    """An exact AgentActor rebind may resolve only its matching supervisor row."""

    at_n, at_4n = at_scales(
        lambda size: _bind_loads(tmp_path / f"bind-{size}", size), SCALE
    )
    assert_flat(at_n, at_4n)
    assert at_n == 0


def _activity_projection_rebuild_rows(
    root: Path, size: int, monkeypatch: Any
) -> int:
    app = _application(root)
    try:
        for index in range(size):
            app.agents.create(f"activity-{index:03d}")
        registry = app._agent_session_domains._registry
        now_ms = registry.now_ms()
        registry._clock = lambda: now_ms + 120_000

        from mobe.core.domain.cells.kinds.agent.actor import _generation_ops

        rebuilt = 0
        real_refresh = _generation_ops._refresh_projection

        def counting_refresh(projection, source, liveness, version):  # type: ignore[no-untyped-def]
            nonlocal rebuilt
            rebuilt += len(source.list()) + len(liveness.bindings())
            return real_refresh(projection, source, liveness, version)

        with monkeypatch.context() as patch:
            patch.setattr(_generation_ops, "_refresh_projection", counting_refresh)
            assert app.agents.record_activity("activity-000")
        return rebuilt
    finally:
        app._close()


def test_throttled_activity_updates_one_projection_incrementally(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The once-per-minute activity write never rebuilds the N-agent view."""

    at_n = _activity_projection_rebuild_rows(tmp_path / "activity-10", 10, monkeypatch)
    at_10n = _activity_projection_rebuild_rows(
        tmp_path / "activity-100", 100, monkeypatch
    )
    assert at_n == at_10n == 0


def _steady_activity_registry_reads(root: Path, size: int) -> int:
    app = _application(root)
    try:
        for index in range(size):
            app.agents.create(f"steady-{index:03d}")
        app.agents.record_activity("steady-000")
        registry = app._agent_session_domains._registry
        real_get = registry.get
        reads = 0

        def counting_get(actor):  # type: ignore[no-untyped-def]
            nonlocal reads
            reads += 1
            return real_get(actor)

        registry.get = counting_get  # type: ignore[method-assign]
        assert not app.agents.record_activity("steady-000")
        return reads
    finally:
        app._close()


def test_steady_activity_touch_reads_no_registry_rows(tmp_path: Path) -> None:
    """The one-hertz liveness touch stays on keyed in-memory projections."""

    at_n = _steady_activity_registry_reads(tmp_path / "steady-10", 10)
    at_10n = _steady_activity_registry_reads(tmp_path / "steady-100", 100)
    assert at_n == at_10n == 0


def _observe_cost(
    root: Path, size: int, monkeypatch: Any
) -> tuple[int, int]:
    app = _application(root)
    try:
        name = _seed_supervisor(app, size)
        app.agents.create(name)
        counting = _CountingDesiredState(app.desired_state)
        from_json_calls = 0
        real_from_json = DesiredState.from_json

        def counting_from_json(cls: type[DesiredState], value: object) -> DesiredState:
            nonlocal from_json_calls
            from_json_calls += 1
            return real_from_json(value)

        with monkeypatch.context() as patch:
            patch.setattr(
                DesiredState, "from_json", classmethod(counting_from_json)
            )
            try:
                observation = DaemonActorRuntime(app).observe(name)
            finally:
                counting.restore()
        assert observation.present
        return counting.loads, from_json_calls
    finally:
        app._close()


def test_pac_observe_desired_state_loads_are_flat(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """One actor observation performs no whole desired-state copies."""

    at_n, at_4n = at_scales(
        lambda size: _observe_cost(
            tmp_path / f"observe-{size}", size, monkeypatch
        ),
        SCALE,
    )
    assert_flat(at_n, at_4n)
    assert at_n == (0, 0)


def test_canonical_harness_uri_fallback_avoids_whole_state_copy(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The single-name fallback preserves URI answers without parsing state."""

    app = _application(tmp_path)
    try:
        app.desired_state.upsert_harness(
            HarnessLaunchSpec(
                harness="pi",
                name="pinned",
                headless=True,
                pinned_owner="source-owner",
            )
        )
        app.desired_state.upsert_harness(
            HarnessLaunchSpec(harness="pi", name="local", headless=True)
        )
        desired = app.desired_state.load()
        names = ("pinned", "local", "unknown")
        expected = tuple(
            app._canonical_harness_uri(name, desired=desired) for name in names
        )
        from_json_calls = 0
        real_from_json = DesiredState.from_json

        def counting_from_json(cls: type[DesiredState], value: object) -> DesiredState:
            nonlocal from_json_calls
            from_json_calls += 1
            return real_from_json(value)

        monkeypatch.setattr(
            DesiredState, "from_json", classmethod(counting_from_json)
        )
        actual = tuple(app._canonical_harness_uri(name) for name in names)

        assert actual == expected
        assert actual == (
            f"agent:source-owner:{NODE}:pinned",
            f"agent:{OWNER}:{NODE}:local",
            f"agent:{OWNER}:{NODE}:unknown",
        )
        assert from_json_calls == 0
    finally:
        app._close()
