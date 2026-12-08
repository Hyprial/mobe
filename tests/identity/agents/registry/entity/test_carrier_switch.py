"""Carrier liveness, reap and interactive-to-headless switch contracts.

Decision (S9-A, 2026-12-08): ``session.register`` and ``session.heartbeat``
are deleted.  Decision (S9 layer F, 2026-12-09): the interactive_sessions
table is deleted, so the switch, displacement, reap, ``ps`` and process-veto
cases that acted on a persisted interactive session row and its process
fence are deleted with it.  The handover, session-clue, resume-ref
and reseed cases put ``foo`` online as a member (``bring_member_online`` with
``live=True``, the same Agent bind that records the clue); the reseed case
probes an interactive bind through ``_bind_agent``, the running-incumbent
guard the deleted registration went through, which refuses before any home
preparation (a damaged home answers AGENT_ERROR from ``lifecycle.start``
first).  The carrier-heartbeat case pinned ``session.heartbeat``
and was deleted with it.
"""

from __future__ import annotations

from pathlib import Path
import threading

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.kinds.agent import (
    Agent,
    AgentLiveness,
    AgentRegistry,
    local_actors,
    set_default_registry,
    verify_fetch_claim,
)
from mobe.kernel import HarnessLaunchSpec, PortAdmission
from tests.support.identity.incarnations import rotate_incarnation

from .support import (
    NODE,
    OWNER,
    URI,
    _close_test_applications as _close_test_applications,
    application,
    official_uri,
    start_headless,
)
from tests.support.actor_hosts import new_actor_host
from tests.support.members import bring_member_online


def test_a_live_binding_is_reported_and_a_dead_one_is_not(tmp_path: Path) -> None:
    """The refusal reads live_binding; a dead connector must never block."""

    liveness = AgentLiveness(node_id=NODE, clock=lambda: 0.0)
    assert liveness.live_binding(URI) is None

    liveness.bind(URI, harness="claude", runtime="interactive", session_id="s1")
    liveness.touch(URI)
    live = liveness.live_binding(URI)
    assert live is not None
    assert live.harness == "claude"

    liveness = AgentLiveness(node_id=NODE, clock=lambda: 0.0)
    liveness.bind(URI, harness="claude", runtime="interactive", session_id="s1")
    assert liveness.verdict(URI) is False
    assert liveness.live_binding(URI) is None


def test_replace_interactive_requires_a_resume_ref(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    bring_member_online(app, "foo", "session-1", live=True)
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "lifecycle.start",
            {
                "provider": "pi",
                "name": "foo",
                "headless": True,
                "cwd": "/work",
                "replaceInteractive": True,
            },
        )
    assert raised.value.code == "INVALID_ARGUMENT"


def test_a_managed_start_preserves_the_learned_session_ref(tmp_path: Path) -> None:
    """Lifecycle start replaces the spec, but must not clear a learned
    sessionRef unless the caller explicitly supplies a new one (card 708)."""

    app = application(tmp_path)
    app.desired_state.upsert_harness(
        HarnessLaunchSpec("pi", "foo", True, session_ref="learned-sid")
    )

    start_headless(app, "pi", "foo")

    # Two managed restarts: the process may be gone while the desired spec and
    # its learned ref remain; the next lifecycle.start must carry it forward.
    app._agent_liveness.release(URI)
    start_headless(app, "pi", "foo")

    specs = app.desired_state.load().harnesses
    assert [spec.session_ref for spec in specs if spec.name == "foo"] == [
        "learned-sid"
    ]


# --------------------------------------------------------------------------
# A9 -- the harness handover is announced, never silent
# --------------------------------------------------------------------------


def test_swapping_harness_announces_the_previous_harness_and_session(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    bring_member_online(app, "foo", "claude-session-7", live=True)
    # The supported move: stop the current connector, then start the new one.
    app.handle("down", {"target": "foo"})

    result = start_headless(app, "pi", "foo")

    handover = result["harnessHandover"]
    assert handover["previousHarness"] == "claude"
    assert handover["previousSessionId"] == "claude-session-7"
    assert handover["nextHarness"] == "pi"
    assert handover["contextCarriedOver"] is False
    # The notice must carry both clues a user needs to resume by hand.
    assert "claude" in handover["notice"]
    assert "claude-session-7" in handover["notice"]


def test_no_handover_notice_when_the_harness_did_not_change(tmp_path: Path) -> None:
    app = application(tmp_path)
    start_headless(app, "pi", "foo")
    app.handle("down", {"target": "foo"})

    result = start_headless(app, "pi", "foo")

    assert "harnessHandover" not in result


def test_the_last_session_clue_is_persisted_on_the_agent(tmp_path: Path) -> None:
    app = application(tmp_path)

    bring_member_online(app, "foo", "claude-session-7", live=True)

    agent = app.agents.require("foo")
    assert agent.last_harness == "claude"
    assert agent.last_session_id == "claude-session-7"
    # It survives a reload from disk, because that is the point of persisting.
    reloaded = AgentRegistry(tmp_path / "agents.sqlite3", owner=OWNER, machine=NODE)
    assert reloaded.require("foo").last_session_id == "claude-session-7"


# --------------------------------------------------------------------------
# §5.2 -- the seam the delivery line consumes
# --------------------------------------------------------------------------


def test_local_actors_lists_every_actor_this_machine_speaks_for(
    tmp_path: Path,
) -> None:
    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner=OWNER, machine=NODE)
    foo = registry.create("foo")
    bar = registry.create("bar")
    set_default_registry(registry)
    try:
        assert local_actors() == (bar.uri, foo.uri)
        assert URI not in local_actors()
        assert all(uri.startswith(f"agent:{OWNER}:{NODE}:a.") for uri in local_actors())
    finally:
        set_default_registry(None)
        registry.close()


def test_verify_fetch_claim_rejects_anything_but_a_local_agent(
    tmp_path: Path,
) -> None:
    """Half of G5 is answerable today; the crypto half is not, and says so.

    No Ed25519 key material exists anywhere in the Python daemon, so this
    checks what it can: the claim names an agent this machine owns and carries
    a claim at all. It is deliberately not a signature check.
    """

    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner=OWNER, machine=NODE)
    registry.create("foo")
    set_default_registry(registry)
    try:
        assert verify_fetch_claim(URI, b"sig", b"nonce") is True
        assert verify_fetch_claim("foo", b"sig", b"nonce") is True
        assert verify_fetch_claim("stranger", b"sig", b"nonce") is False
        assert verify_fetch_claim("agent:her:other-host:foo", b"sig", b"nonce") is False
        assert verify_fetch_claim(URI, b"", b"nonce") is False
        assert verify_fetch_claim(URI, b"sig", b"") is False
    finally:
        set_default_registry(None)


def test_the_seam_answers_honestly_before_a_daemon_installs_a_registry() -> None:
    set_default_registry(None)

    assert local_actors() == ()
    assert verify_fetch_claim(URI, b"sig", b"nonce") is False


# --------------------------------------------------------------------------
# restart
# --------------------------------------------------------------------------


@pytest.mark.parametrize("damaged_home", [False, True])
def test_bindings_are_reseeded_so_a_restart_still_refuses(tmp_path: Path, damaged_home: bool) -> None:
    """Bindings are per daemon generation; without reseeding the guard reopens.

    A restarted daemon that has forgotten `foo` is on pi would accept an
    interactive member start beside the still-running pi connector, putting two
    connectors back on one URI.
    """

    first = application(tmp_path)
    start_headless(first, "pi", "foo")
    if damaged_home:
        receipt = first._agent_registry.home_receipt("foo")
        (Path(receipt.path) / "state" / "home-receipt.json").rename(tmp_path / "saved-receipt")

    second = application(tmp_path)
    second._harnesses.running[("pi", "foo")] = True  # type: ignore[union-attr]
    second._seed_agent_bindings()
    assert second._agent_liveness.binding(official_uri(second)).harness == "pi"  # type: ignore[union-attr]

    with pytest.raises(DaemonRequestError) as failure:
        second._bind_agent(
            official_uri(second),
            harness="claude",
            runtime="interactive",
            session_id="session-1",
        )

    assert failure.value.code == "AGENT_ALREADY_RUNNING"


def test_agent_migration_effect_keeps_mailbox_live_and_close_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An accepted filesystem migration holds its lease through effect ACK."""

    import time
    import mobe.core.domain.cells.kinds.agent.actor._core as actor_module
    from mobe.core.domain.cells.kinds.agent.actor._core import AgentActor
    from mobe.core.domain.cells.kinds.agent.migration.actor import MigrationOutcome, MigrationOwnerCall
    from mobe.core.domain.cells.kinds.agent.actor.ports import UpdateAgentCommand
    from mobe.kernel.impl.contracts.ports import PortCommandRejected

    registry = AgentRegistry(
        tmp_path / "agents.sqlite3", owner=OWNER, machine=NODE,
        mobe_home=tmp_path / "home",
    )
    registry.create("foo")
    entered = threading.Event()
    release = threading.Event()
    events: list[object] = []
    writer_threads: list[int] = []
    effect_threads: list[int] = []
    original_update = registry.update

    def record_update(*args: object, **kwargs: object) -> Agent:
        writer_threads.append(threading.get_ident())
        return original_update(*args, **kwargs)

    monkeypatch.setattr(registry, "update", record_update)

    def held_effect(effect: object, owner: object) -> MigrationOutcome:
        assert hasattr(effect, "request") and hasattr(effect, "agent")
        assert hasattr(owner, "migration_owner_call")
        effect_threads.append(threading.get_ident())
        entered.set()
        assert release.wait(5)
        result = owner.migration_owner_call(MigrationOwnerCall(
            effect.request.operation_id,
            "migration-test-config",
            "update-config",
            effect.agent.actor,
            effect.agent.entity_token,
            effect.agent.config,
        ))
        assert result.failure is None
        return MigrationOutcome.success({"ok": True})

    monkeypatch.setattr(actor_module, "run_migration_effect", held_effect)
    actor = AgentActor(registry, event_sink=events.append, actor_host=new_actor_host())
    settled: list[object] = []
    waiter = threading.Thread(
        target=lambda: settled.append(
            actor.run_migration("agent.migrate.preflight", "foo")
        )
    )
    waiter.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        assert actor.read_agent("foo") is not None
        assert time.monotonic() - started < 0.5
        assert actor.submit(UpdateAgentCommand("migration-busy", "foo")) is PortAdmission.ACCEPTED
        deadline = time.monotonic() + 2
        while not any(
            isinstance(event, PortCommandRejected)
            and event.correlation_id == "migration-busy"
            for event in events
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(
            isinstance(event, PortCommandRejected)
            and event.correlation_id == "migration-busy"
            and event.code == "AGENT_MIGRATION_BUSY"
            for event in events
        )
        assert registry.require("foo").entity_token == actor.read_agent("foo").entity_token
        assert not actor.drain(0.05).complete
    finally:
        release.set()
        waiter.join(5)
        assert not waiter.is_alive()
        assert actor.drain(3).complete
        registry.close()
    assert settled == [{"ok": True}]
    assert writer_threads and all(thread_id != effect_threads[0] for thread_id in writer_threads)


@pytest.mark.parametrize("change", ["replace", "adapter-bound", "online"])
def test_gc_destroy_rechecks_selection_after_reservation(tmp_path, monkeypatch, change):
    """A scan result cannot authorize effects on changed ownership/liveness."""
    from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
    from mobe.core.domain.pac.actors.coordinator import RuntimeObservation

    app = application(tmp_path)
    if change == "adapter-bound":
        from tests.support.identity.cell_runtime import registry_cell_runtime

        registry_cell_runtime(app)
    app.handle("agent.create", {"name": "foo"})
    selected = app.agents.require("foo")
    reserve = app._reserve_agent_destroy
    released = []
    release = app._release_agent_destroy_reservation

    def reserve_then_change(actor):
        if change == "adapter-bound":
            from tests.support.identity.cell_runtime import bind_adapters

            agent = app.agents.require("foo")
            bind_adapters(app, agent, ("gc-test-adapter",))
        token = reserve(actor)
        if change == "replace":
            rotate_incarnation(app, "foo")
        return token

    def observe(_self, actor):
        return RuntimeObservation(change == "online")

    def record_release(token):
        released.append(token)
        return release(token)

    monkeypatch.setattr(app, "_reserve_agent_destroy", reserve_then_change)
    monkeypatch.setattr(app, "_release_agent_destroy_reservation", record_release)
    monkeypatch.setattr(DaemonActorRuntime, "observe", observe)
    # No runtime-stop/route/inbox/home effect may happen before rejection.
    monkeypatch.setattr(app, "_stop_agent_runtime", lambda *_a, **_k: pytest.fail("GC stopped a changed agent"))
    result = app._destroy_agent(
        selected.uri, expected_entity_token=selected.entity_token,
        require_unpinned=True, require_offline=True,
    )
    assert result["destroyed"] is False
    current = app.agents.require("foo")
    assert len(released) == 1
    if change == "replace":
        assert current.entity_token != selected.entity_token
    else:
        assert current.entity_token == selected.entity_token


def test_gc_destroy_exact_eligible_incarnation_succeeds(tmp_path):
    from tests.support.identity.cell_runtime import registry_cell_runtime

    app = application(tmp_path)
    registry_cell_runtime(app)
    app.handle("agent.create", {"name": "foo"})
    selected = app.agents.require("foo")
    result = app._destroy_agent(selected.uri, expected_entity_token=selected.entity_token,
                                require_unpinned=True, require_offline=True)
    assert result["destroyed"] is True
    assert app.agents.get("foo") is None
