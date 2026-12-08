"""Session claim liveness, B5 no-stale-block invariants, and lock order.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): only
``session.register`` wrote the ``interactive_sessions`` rows that make an IPC
caller a SESSION origin claimant, and only ``session.unregister`` made such a
claim stale.  The register/unregister/re-register scenarios (REVIEW3 cross-actor
ref reuse, register-time supersede, same-ref re-register) went with them.  The
B5 invariant still governs session claims persisted by an older daemon, so those
tests seed a session claim whose ref holds no session directly at the custody
boundary (``batch_snapshot`` with a session claimant); this is not the member
path, whose IPC reads claim as a non-holding worker ref.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant
from tests.support.actor_hosts import new_actor_host

from .support import (
    RecordingHarnesses,
    SilentEvents,
    build_actor_app,
    build_bridge,
    close_app,
    make_message,
)


def _seed_stale_session_claim(facade, alpha_uri: str, message_id: str) -> None:  # type: ignore[no-untyped-def]
    """Fetch ``message_id`` under a session claim whose ref holds no session."""

    seeded = facade.batch_snapshot(
        alpha_uri,
        keys=(alpha_uri,),
        mark_fetched=True,
        origin_claim=OriginClaimant.session(alpha_uri, "session-1"),
    )
    assert [row.message.message_id for row in seeded.rows] == [message_id]
    assert facade.read_origin_claims()[message_id].owner_id == "session-1"


def test_stale_session_claim_yields_on_headless_retry_path(tmp_path: Path) -> None:
    app, _coordinator, facade = build_actor_app(tmp_path, actors=("alpha",))
    try:
        alpha_uri = app.agents.require("alpha").uri
        assert facade.receive(make_message("m1", alpha_uri)).accepted
        _seed_stale_session_claim(facade, alpha_uri, "m1")

        now_ms = int(time.time() * 1000)
        facade.settle_harness_failure(
            alpha_uri,
            "m1",
            "TRANSIENT",
            permanent=False,
            max_attempts=3,
            backoff_ms=(1,),
            now_ms=now_ms - 100,
        )
        admitted = facade.admitted_dispatchable(
            alpha_uri,
            now_ms=now_ms,
            origin_claim=OriginClaimant.headless(alpha_uri),
        )
        assert [m.message_id for m in admitted] == ["m1"]
        claimed = facade.claim_origin(
            alpha_uri,
            ("m1",),
            OriginClaimant.headless(alpha_uri),
            now_ms=now_ms,
        )
        assert claimed.claimed_ids == ("m1",)
        assert facade.read_origin_claims()["m1"].owner_kind.value == "headless"
    finally:
        close_app(app, facade)


@pytest.mark.parametrize(
    "case",
    ["ordinary-headless", "principal-batch", "headless-retry"],
)
def test_stale_session_claim_on_request_row_blocks_no_acquirer(
    tmp_path: Path, case: str
) -> None:
    """B5 required test: stale session claim never creates a new block."""
    app, _coordinator, facade = build_actor_app(tmp_path, actors=("alpha",))
    try:
        alpha_uri = app.agents.require("alpha").uri
        assert facade.receive(make_message("m-req", alpha_uri, intent="request")).accepted
        _seed_stale_session_claim(facade, alpha_uri, "m-req")
        assert facade.has_fetched("m-req") is True

        if case == "ordinary-headless":
            harnesses = RecordingHarnesses(("alpha",))
            bridge = build_bridge(
                tmp_path,
                facade,
                harnesses,
                actor_host=app._agent_session_domains.actor_hosts.host_for("bridge"),
                harness_actor_uri=lambda _name: alpha_uri,
            )
            bridge.start()
            try:
                assert bridge._dispatch_harness_deliveries() == 0
                assert harnesses.envelopes == []
            finally:
                bridge.stop()

            db_plain = tmp_path / "plain.sqlite3"
            plain_host = new_actor_host()
            plain_coord = DeliveryCustodyCoordinator(
                db_plain, MemoryDeliveryTransport(), SilentEvents(), actor_host=plain_host
            )
            plain_facade = DeliveryCustodyFacade(plain_coord, db_plain)
            try:
                assert plain_facade.receive(make_message("m-req", alpha_uri, intent="request")).accepted
                plain_facade.fetch_pending(alpha_uri, only=frozenset({"m-req"}))
                plain_harnesses = RecordingHarnesses(("alpha",))
                plain_bridge = build_bridge(
                    tmp_path / "plain-bridge",
                    plain_facade,
                    plain_harnesses,
                    actor_host=plain_host,
                    harness_actor_uri=lambda _name: alpha_uri,
                )
                plain_bridge.start()
                try:
                    assert plain_bridge._dispatch_harness_deliveries() == 0
                    assert plain_harnesses.envelopes == []
                finally:
                    plain_bridge.stop()
            finally:
                plain_facade.close()
                plain_host.shutdown()
        elif case == "principal-batch":
            batch = app.handle(
                "message.pending.batch",
                {"actor": "user:op", "onBehalfOf": "alpha"},
            )
            assert [item["messageId"] for item in batch["items"]] == ["m-req"]
            assert "m-req" not in facade.read_origin_claims()
        else:
            now_ms = int(time.time() * 1000)
            facade.settle_harness_failure(
                alpha_uri,
                "m-req",
                "TRANSIENT",
                permanent=False,
                max_attempts=3,
                backoff_ms=(1,),
                now_ms=now_ms - 100,
            )
            admitted = facade.admitted_dispatchable(
                alpha_uri,
                now_ms=now_ms,
                origin_claim=OriginClaimant.headless(alpha_uri),
            )
            assert [m.message_id for m in admitted] == ["m-req"]
            claimed = facade.claim_origin(
                alpha_uri,
                ("m-req",),
                OriginClaimant.headless(alpha_uri),
                now_ms=now_ms,
            )
            assert claimed.claimed_ids == ("m-req",)
    finally:
        close_app(app, facade)


def test_owner_only_relocation_keeps_origin_claim(tmp_path: Path) -> None:
    from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant

    current = [("agent:new-owner:node-1:alpha", "session-1")]
    db = tmp_path / "reloc.sqlite3"
    host = new_actor_host()
    coordinator = DeliveryCustodyCoordinator(
        db,
        MemoryDeliveryTransport(),
        SilentEvents(),
        actor_host=host,
        session_current=lambda actor, ref: any(
            item_ref == ref and (
                item_actor == actor
                or (
                    item_actor.split(":")[1] != actor.split(":")[1]
                    and item_actor.split(":")[2:] == actor.split(":")[2:]
                )
            )
            for item_actor, item_ref in current
        ),
    )
    facade = DeliveryCustodyFacade(coordinator, db)
    try:
        old_uri = "agent:old-owner:node-1:alpha"
        new_uri = "agent:new-owner:node-1:alpha"
        other_uri = "agent:new-owner:node-1:beta"
        assert facade.receive(make_message("m1", new_uri)).accepted
        first = facade.batch_snapshot(
            new_uri,
            keys=(new_uri,),
            mark_fetched=False,
            origin_claim=OriginClaimant.session(old_uri, "session-1"),
        )
        assert [row.message.message_id for row in first.rows] == ["m1"]
        assert facade.claim_origin(
            new_uri, ("m1",), OriginClaimant.headless(new_uri)
        ).claimed_ids == ()
        taken_same = facade.batch_snapshot(
            new_uri,
            keys=(new_uri,),
            mark_fetched=False,
            origin_claim=OriginClaimant.session(new_uri, "session-1"),
        )
        assert [row.message.message_id for row in taken_same.rows] == ["m1"]

        current[0] = (other_uri, "session-1")
        assert facade.claim_origin(
            new_uri, ("m1",), OriginClaimant.headless(new_uri)
        ).claimed_ids == ("m1",)
    finally:
        facade.close()
        host.shutdown()


def test_session_projection_read_is_leaf_lock(tmp_path: Path) -> None:
    app, _coordinator, facade = build_actor_app(tmp_path, actors=("alpha",))
    try:
        alpha_uri = app.agents.require("alpha").uri
        assert facade.receive(make_message("m1", alpha_uri)).accepted
        assert facade.fetch_pending(
            alpha_uri,
            only=frozenset({"m1"}),
            origin_claim=OriginClaimant.session(alpha_uri, "session-1"),
        )
        proj = app._agent_session_domains.session._session_projection  # noqa: SLF001
        entered = threading.Event()
        release = threading.Event()
        errors: list[BaseException] = []

        def hold_and_contend() -> None:
            try:
                with proj._lock:  # noqa: SLF001
                    entered.set()
                    assert release.wait(5.0)
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=hold_and_contend, daemon=True)
        thread.start()
        assert entered.wait(2.0)

        def run_inbox() -> None:
            try:
                facade.claim_origin(
                    alpha_uri, ("m1",), OriginClaimant.headless(alpha_uri)
                )
            except BaseException as error:
                errors.append(error)

        contender = threading.Thread(target=run_inbox, daemon=True)
        contender.start()
        release.set()
        thread.join(timeout=5.0)
        contender.join(timeout=5.0)
        assert not thread.is_alive()
        assert not contender.is_alive()
        assert errors == []
    finally:
        close_app(app, facade)


def test_stale_eviction_rechecks_session_after_lock_reacquire() -> None:
    from mobe.core.domain.messaging.inbox.actor.internal.origin_claims import OriginCustody
    from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant

    active = True
    stale_check_started = threading.Event()
    resume_stale_check = threading.Event()
    calls = 0
    liveness_results: list[bool] = []

    def session_current(_actor: str, _session_ref: str) -> bool:
        nonlocal calls
        calls += 1
        observed = active
        liveness_results.append(observed)
        if calls == 1:
            stale_check_started.set()
            assert resume_stale_check.wait(timeout=2)
        return observed

    custody = OriginCustody(session_current=session_current)
    claimant = OriginClaimant.session("agent:op:node-1:alpha", "session-1")
    assert custody.claim_origins(("m1",), claimant).claimed_ids == ("m1",)
    active = False

    result: list[tuple[str, ...]] = []
    worker = threading.Thread(
        target=lambda: result.append(
            custody.filter_unheld_origins(
                ("m1",), OriginClaimant.session("agent:op:node-1:alpha", "session-2")
            )
        )
    )
    worker.start()
    assert stale_check_started.wait(timeout=2)
    active = True
    resume_stale_check.set()
    worker.join(timeout=2)

    assert liveness_results == [False, True]
    assert result == [()]
    assert custody.snapshot()["m1"].owner_id == "session-1"
