"""Host semantics: bindings, dedup, coalescing, retries, stale drop, isolation, shutdown."""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.runtime.ports import HarnessDelivery, HarnessResult, HarnessResultStatus
from mobe.core.app.hooks import DaemonHookService, DeliveryHookService, TurnObserver
from mobe.core.app.session_plugins import (
    RecapDraft,
    RecapGenerationRequest,
    RecapPlugin,
    SessionBlock,
    SessionBlockPermissionError,
    SessionContext,
    SessionPluginHost,
    SessionPluginTransientError,
    TurnCompletion,
    close_app_session_plugins,
    wire_app_session_plugins,
)
from mobe.core.domain.messaging.inbox.batch.service import capture_batch
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle, InboxMessage
from mobe.core.runtime.harness.streaming import StreamingTurnProcess
from mobe.core.runtime.harness.turn_delivery.turn.turn_ports import TurnDeliveryProjection
from mobe.kernel import HookBus, HookEvent, HookInterceptPort, turn_event_payload
from tests.daemon.harnesses.interactive.member_channel.inbox_support import open_member_inbox

from .support import InMemoryBlockStore, Routes

AGENT = "agent:owner:node:research"
SENDER = "user:owner"
CONV_A = "g.conv-a"
CONV_B = "g.conv-b"
ROUTES = Routes(AGENT, SENDER, {did: CONV_A for did in ("d-1", "d-2", "d1", "d2", "d3", "d5")})


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not satisfied before timeout")


def _turn_event(
    *, actor: str = AGENT, conversation: str = CONV_A, delivery_id: str = "d-1",
    turn_id: str | None = "turn-1", source: str = "daemon.turns", seq: int = 1,
) -> HookEvent:
    payload = turn_event_payload(
        delivery_id=delivery_id, sender=SENDER, conversation=conversation,
        started_at_ms=100, ended_at_ms=200, status="completed", tool_names=(),
        output="done", prompt="summarize", tool_calls=(), fidelity="observed", turn_id=turn_id,
    )
    return HookEvent("turn.completed", "observe", 200, seq, source, actor=actor, payload=payload)


class _BatchClient:
    async def __aenter__(self): return self
    async def __aexit__(self, *_a): return None
    async def query(self, _p: str) -> None: return None
    async def interrupt(self) -> None: return None
    async def receive_response(self): yield SimpleNamespace(result="batch done", is_error=False)


@pytest.mark.parametrize("manual", [False, True], ids=["new", "same-author-manual-recap"])
def test_paired_observer_and_settlement_generate_once_replay_noop_next_turn_edits(
    actor_host, tmp_path: Path, manual,
) -> None:
    store = InMemoryBlockStore()
    if manual:
        original = SessionBlock("manual", CONV_A, "recap", AGENT, "by hand")
        store._blocks[CONV_A, "manual"] = original
    store.allow_member(CONV_A, AGENT)
    store.append_message(CONV_A, block_id="m1", author=SENDER, body="First topic", created_at_ms=10)
    generated: list[RecapGenerationRequest] = []

    def gen(req: RecapGenerationRequest) -> RecapDraft:
        generated.append(req)
        return RecapDraft(body=f"prior={req.previous_body or 'none'}|new={','.join(m.body for m in req.new_messages)}", tags=("recap",))

    bus = HookBus(actor_host=actor_host)
    hooks = DaemonHookService(
        bus=bus, config_path_for_agent=lambda _a: tmp_path / "missing.json",
        consumers={}, handler_notifier=lambda *_a, **_kw: None,
    )
    from types import SimpleNamespace

    app = SimpleNamespace(mobe_home=tmp_path, _session_plugins=None, _log=None)
    wire_app_session_plugins(
        app, plugins=None,
        daemon_hooks=hooks, inbox=ROUTES,
        conversation_port=store.as_port(), recap_generator=gen,
    )
    host = app._session_plugins
    delivery_hooks = DeliveryHookService(hooks=hooks, port=HookInterceptPort(invoke=lambda *_a, **_kw: ""))
    observer = TurnObserver(hooks)
    d1 = HarnessDelivery("d-1", CONV_A, SENDER, AGENT, "First topic")
    r1 = HarnessResult("d-1", AGENT, HarnessResultStatus.COMPLETED, output="ok")
    p1 = TurnDeliveryProjection("d-1", CONV_A, SENDER, AGENT, "First topic")
    try:
        prepared = None
        deadline = time.monotonic() + 2.0
        while prepared is None and time.monotonic() < deadline:
            prepared = delivery_hooks.prepare_delivery(d1)
            if prepared is None:
                time.sleep(0.005)
        assert prepared is d1
        delivery_hooks.mark_dispatched("d-1")
        observer.turn_started(p1, started_at_ms=100, turn_id="t-1")
        observer(d1, r1, started_at_ms=100, ended_at_ms=200, tool_names=(), turn_id="t-1")
        delivery_hooks.settled(r1)
        _wait_until(lambda: len(store.calls) == 1)
        assert host.wait_idle(2.0)
        time.sleep(0.05)
        assert len(generated) == 1 and store.calls[0].op == "write"
        first = store.block_for(CONV_A, AGENT)
        assert first is not None and first.body == "prior=none|new=First topic"

        observer(d1, r1, started_at_ms=100, ended_at_ms=200, tool_names=(), turn_id="t-1")
        time.sleep(0.05)
        assert host.wait_idle(2.0) and len(generated) == 1 and len(store.calls) == 1

        store.append_message(CONV_A, block_id="m2", author=SENDER, body="Second update", created_at_ms=20)
        d2 = HarnessDelivery("d-2", CONV_A, SENDER, AGENT, "Second update")
        r2 = HarnessResult("d-2", AGENT, HarnessResultStatus.COMPLETED, output="ok2")
        observer(d2, r2, started_at_ms=300, ended_at_ms=400, tool_names=(), turn_id="t-2")
        _wait_until(lambda: len(store.calls) == 2)
        assert host.wait_idle(2.0)
        updated = store.block_for(CONV_A, AGENT)
        assert updated is not None and updated.block_id == first.block_id
        if manual:
            assert store._blocks[CONV_A, "manual"] == original
            assert updated.block_id != original.block_id and updated.plugin_name == "recap"
        assert store.calls[1].op == "edit" and updated.body == "prior=prior=none|new=First topic|new=Second update"
    finally:
        assert delivery_hooks.close(2.0) and bus.close(2.0) and host.close(2.0)


def test_interactive_member_turn_recovers_conversation_and_skips_unbound(
    actor_host, tmp_path: Path,
) -> None:
    store = InMemoryBlockStore()
    for cid, mid, text in ((CONV_A, "m-a", "Alpha"), (CONV_B, "m-b", "Beta")):
        store.allow_member(cid, AGENT)
        store.append_message(cid, block_id=mid, author=SENDER, body=text, created_at_ms=10)
    generated: list[str] = []

    with open_member_inbox(tmp_path / "state") as inbox:
        for mid, cid in (("m-a", CONV_A), ("m-b", CONV_B)):
            inbox.receive(InboxMessage(mid, cid, SENDER, AGENT, b'{"message":"hi"}', "request", DeliveryLifecycle.DURABLE_SERVICE, 10, summary="hi"))
        batch = capture_batch(inbox, AGENT, keys=(AGENT,))
        assert tuple(item.message_id for item in batch.items) == ("m-a", "m-b")
        assert inbox.reserve_member_delivery(AGENT, "author", "launch-1", "m-a", ("m-a", "m-b"), batch_cursor=batch.cursor)["reserved"] is True
        assert inbox.confirm_member_delivery(AGENT, "author", "launch-1", "m-a", 1, "member-turn-1")
        inbox.complete_member_turns(AGENT, "author", "launch-1", ["rep-bound"], status="completed", at_ms=200, starts={"rep-bound": 100}, delivery_id="m-a")
        inbox.complete_member_turns(AGENT, "author", "launch-1", ["rep-unbound"], status="completed", at_ms=250, starts={"rep-unbound": 210}, delivery_id="")
        bus = HookBus(actor_host=actor_host)
        hooks = DaemonHookService(
            bus=bus, config_path_for_agent=lambda _a: tmp_path / "missing.json",
            consumers={}, handler_notifier=lambda *_a, **_kw: None, member_turn_inbox=inbox,
        )
        from types import SimpleNamespace

        app = SimpleNamespace(mobe_home=tmp_path, _session_plugins=None, _log=None)
        wire_app_session_plugins(
            app, daemon_hooks=hooks, inbox=inbox, conversation_port=store.as_port(), plugins=None,
            recap_generator=lambda req: (generated.append(req.conversation_id), RecapDraft(body=f"recap:{req.conversation_id}"))[1],
        )
        host = app._session_plugins
        try:
            TurnObserver(hooks).observe_carrier_turn(turn_id="rep-carrier", actor=AGENT, phase="completed", at_ms=190, started_at_ms=100, delivery_id="m-a", member="author", launch_id="launch-1", report_id="rep-carrier")
            time.sleep(0.05)
            assert host.wait_idle(2.0) and generated == []
            hooks.drain_member_turns()
            assert host.wait_idle(2.0) and sorted(generated) == [CONV_A, CONV_B]
        finally:
            assert bus.close(2.0) and host.close(2.0)


def test_headless_batch_splits_conversations_and_dedups_same_conversation(
    actor_host, tmp_path: Path,
) -> None:
    store, generated = InMemoryBlockStore(), []
    inbox = Routes(AGENT, SENDER, {"m1": CONV_A, "m2": CONV_A, "m3": CONV_B})
    for cid in (CONV_A, CONV_B):
        store.allow_member(cid, AGENT)
    for mid, cid, body, ts in (("m1", CONV_A, "A1", 10), ("m2", CONV_A, "A2", 11), ("m3", CONV_B, "B1", 12)):
        store.append_message(cid, block_id=mid, author=SENDER, body=body, created_at_ms=ts)
    bus = HookBus(actor_host=actor_host)
    hooks = DaemonHookService(bus=bus, config_path_for_agent=lambda _a: tmp_path / "missing.json", consumers={}, handler_notifier=lambda *_a, **_kw: None)
    from types import SimpleNamespace

    app = SimpleNamespace(mobe_home=tmp_path, _session_plugins=None, _log=None)
    wire_app_session_plugins(
        app, plugins=None,
        daemon_hooks=hooks, inbox=inbox, conversation_port=store.as_port(),
        recap_generator=lambda req: (generated.append(req.conversation_id), RecapDraft(body=f"batch:{req.conversation_id}"))[1],
    )
    host = app._session_plugins
    process = StreamingTurnProcess(harness="test", label="test", client_factory=_BatchClient, thread_name="batch-plugin-test", on_turn_completed=TurnObserver(hooks), actor_host_fallback=standalone_actor_host_registry)
    delivery = HarnessDelivery("m1", CONV_A, SENDER, AGENT, "batch", batch_cursor="cursor-1", message_ids=("m1", "m2", "m3"))
    try:
        assert process.wait_ready(timeout=2.0) and process.enqueue(delivery)
        deadline = time.monotonic() + 2.0
        while not process.drain_results():
            assert time.monotonic() < deadline
            time.sleep(0.005)
        _wait_until(lambda: len(generated) == 2)
        assert host.wait_idle(2.0)
        time.sleep(0.05)
        assert sorted(generated) == [CONV_A, CONV_B]
    finally:
        process.stop()
        assert bus.close(2.0) and host.close(2.0)


def test_coalescing_stale_drop_retries_and_permission_preservation() -> None:
    store = InMemoryBlockStore()
    store.allow_member(CONV_A, AGENT)
    store.append_message(CONV_A, block_id="m1", author=SENDER, body="T1", created_at_ms=10)
    entered, release, calls = threading.Event(), threading.Event(), []

    def slow_gen(req: RecapGenerationRequest) -> RecapDraft:
        bodies = [m.body for m in req.new_messages]
        calls.append(bodies)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5.0)
            return RecapDraft(body="stale-t1")
        return RecapDraft(body=f"fresh:{','.join(bodies)}")

    host = SessionPluginHost(inbox=ROUTES, plugins=(RecapPlugin(generator=slow_gen),), conversation_port=store.as_port())
    try:
        host.observe(_turn_event(delivery_id="d1", turn_id="t1", seq=1))
        assert entered.wait(2.0)
        store.append_message(CONV_A, block_id="m2", author=SENDER, body="T2", created_at_ms=20)
        store.append_message(CONV_A, block_id="m3", author=SENDER, body="T3", created_at_ms=30)
        host.observe(_turn_event(delivery_id="d2", turn_id="t2", seq=2))
        host.observe(_turn_event(delivery_id="d3", turn_id="t3", seq=3))
        release.set()
        assert host.wait_idle(3.0)
        block = store.block_for(CONV_A, AGENT)
        assert block is not None and block.body == "fresh:T1,T2,T3" and len(store.calls) == 1 and len(calls) == 2
    finally:
        assert host.close(2.0)

    attempts, write_attempts = 0, 0

    def flaky(req: RecapGenerationRequest) -> RecapDraft:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise SessionPluginTransientError("busy")
        return RecapDraft(body=f"ok:{len(req.new_messages)}")

    store2 = InMemoryBlockStore()
    store2.allow_member(CONV_A, AGENT)
    store2.append_message(CONV_A, block_id="m1", author=SENDER, body="Hi", created_at_ms=10)
    base_port = store2.as_port()

    def deny_edit(**_kw):
        nonlocal write_attempts
        write_attempts += 1
        raise SessionBlockPermissionError("lost speech right")

    host2 = SessionPluginHost(inbox=ROUTES, plugins=(RecapPlugin(generator=flaky),), conversation_port=base_port, max_retries=2, retry_backoff_seconds=0.01)
    try:
        host2.observe(_turn_event(delivery_id="d1", turn_id="t1", seq=1))
        assert host2.wait_idle(2.0) and attempts == 3
        assert store2.block_for(CONV_A, AGENT).body == "ok:1"
        store2.append_message(CONV_A, block_id="m2", author=SENDER, body="More", created_at_ms=20)
        host2.bind_conversation_port(type(base_port)(
            base_port.read_visible_messages, base_port.read_own_block, base_port.write_block, deny_edit,
            is_private_conversation=base_port.is_private_conversation,
        ))
        host2.observe(_turn_event(delivery_id="d2", turn_id="t2", seq=2))
        assert host2.wait_idle(2.0) and write_attempts == 1
        assert store2.block_for(CONV_A, AGENT).body == "ok:1"
        host2.bind_conversation_port(base_port)
        host2.observe(_turn_event(delivery_id="d3", turn_id="t3", seq=3))
        assert host2.wait_idle(2.0) and store2.block_for(CONV_A, AGENT).body == "ok:1"
    finally:
        assert host2.close(2.0)


def test_isolation_off_actor_thread_untrusted_actor_direct_mapping_and_shutdown() -> None:
    store = InMemoryBlockStore()
    canonical_direct = "c.direct-123"
    for cid in (CONV_A, CONV_B, canonical_direct):
        store.allow_member(cid, AGENT)
        store.append_message(cid, block_id="m1", author=SENDER, body=cid, created_at_ms=10)
    store.mark_private(CONV_B)
    caller_tid = threading.get_ident()
    seen_threads, seen_turns, resolved_inputs, logs = [], [], [], []

    def resolve_conv(*, agent_id: str, sender: str, legacy_conversation_id: str) -> str | None:
        resolved_inputs.append((agent_id, sender, legacy_conversation_id))
        if legacy_conversation_id == "dc.legacy-dm":
            return canonical_direct
        return legacy_conversation_id if legacy_conversation_id.startswith("g.") else None

    class _Broken:
        name = "broken"
        def on_turn_completed(self, turn: TurnCompletion, ctx: SessionContext) -> None:
            del turn, ctx
            raise ValueError("bug")

    class _Healthy:
        name = "healthy"
        def on_turn_completed(self, turn: TurnCompletion, ctx: SessionContext) -> None:
            seen_threads.append(threading.get_ident())
            seen_turns.append(turn)
            assert len(ctx.new_visible_messages()) == 1

    host = SessionPluginHost(
        inbox=Routes(AGENT, SENDER, {"d2": CONV_B, "d3": "unmappable", "d4": "dc.legacy-dm"}),
        plugins=(_Broken(), _Healthy()),
        conversation_port=store.as_port(resolve_conversation_id=resolve_conv),
        logger=lambda _l, _c, ev, **_f: logs.append(ev),
    )
    try:
        host.observe(_turn_event(actor="research", conversation=CONV_A, delivery_id="d0", turn_id="t0", seq=1))
        host.observe(_turn_event(actor="user:owner", conversation=CONV_A, delivery_id="d1", turn_id="t1", seq=2))
        host.observe(_turn_event(conversation=CONV_B, delivery_id="d2", turn_id="t2", seq=3))
        host.observe(_turn_event(conversation="unmappable", delivery_id="d3", turn_id="t3", seq=4))
        host.observe(_turn_event(conversation="dc.legacy-dm", delivery_id="d4", turn_id="t4", seq=5))
        assert host.wait_idle(2.0)
        assert [t.conversation_id for t in seen_turns] == [canonical_direct]
        assert seen_turns[0].sender == SENDER and seen_turns[0].legacy_conversation_id == "dc.legacy-dm"
        assert resolved_inputs == [(AGENT, SENDER, cid) for cid in (CONV_B, "unmappable", "dc.legacy-dm")]
        assert seen_threads[0] != caller_tid and "session_plugins.plugin_failed" in logs
    finally:
        assert host.close(2.0)

    attempted = threading.Event()
    host_sd = SessionPluginHost(
        inbox=ROUTES, plugins=(RecapPlugin(generator=lambda _r: (attempted.set(), (_ for _ in ()).throw(SessionPluginTransientError("tmp")))[1]),),
        conversation_port=store.as_port(), max_retries=5, retry_backoff_seconds=30.0,
    )
    host_sd.observe(_turn_event(conversation=CONV_A, delivery_id="d5", turn_id="t5", seq=6))
    assert attempted.wait(2.0)
    t0 = time.monotonic()
    assert host_sd.close(2.0) and time.monotonic() - t0 < 1.5


def test_context_supplies_the_resolved_turn_to_each_operation() -> None:
    from dataclasses import replace


    from mobe.core.app.session_plugins import require_active_turn

    store = InMemoryBlockStore()
    store.allow_member(CONV_A, AGENT)
    port = store.as_port()
    turns = []
    calls = []

    def record(fn):
        def checked(*args, **params):
            if args:
                calls.append({"binding": args[0], "plugin_name": args[1]})
                return fn(*args)
            calls.append(params)
            return fn(**params)
        return checked

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            turns.append(turn)
            require_active_turn(turn)
            with pytest.raises(SessionBlockPermissionError):
                require_active_turn(replace(turn))
            ctx.new_visible_messages()
            block = ctx.own_block("recap")
            if block is None:
                ctx.write_block(kind="recap", body="first", covered_cursor=None)
            else:
                ctx.edit_own_block(block_id=block.block_id, body="second", covered_cursor=None)

    observed = replace(
        port, read_visible_messages=record(port.read_visible_messages),
        read_own_block=record(port.read_own_block), write_block=record(port.write_block),
        edit_own_block=record(port.edit_own_block),
    )
    host = SessionPluginHost(inbox=ROUTES, plugins=(Writer(),), conversation_port=observed)
    try:
        for seq in (1, 2):
            host.observe(_turn_event(turn_id=f"bound-{seq}", seq=seq))
            assert host.wait_idle(3.0)
        assert len(turns) == 2 and len(calls) == 6
        with pytest.raises(SessionBlockPermissionError):
            require_active_turn(turns[-1])
        for index, params in enumerate(calls):
            assert params.get("binding") is turns[index // 3]
            assert not {"agent_id", "agent_uri", "conversation_id"}.intersection(params)
        assert store.block_for(CONV_A, AGENT).body == "second"
    finally:
        assert host.close(3.0)


def test_confirmed_system_delivery_cannot_fall_back_to_hook_fields(tmp_path):
    from mobe.core.app.session_plugins import resolve_turn_bindings

    with open_member_inbox(tmp_path / "inbox") as inbox:
        inbox.receive(InboxMessage("d-1", CONV_A, SENDER, AGENT, b"{}", "system",
                                   DeliveryLifecycle.DURABLE_SERVICE, 10, summary="system"))
        assert not resolve_turn_bindings(_turn_event(), inbox=inbox)


def test_close_cancels_queued_turn_without_holding_the_callback_lock(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    runs, blocked = [], []

    class Busy:
        name = "busy"

        def on_turn_completed(self, turn, ctx):
            runs.append(turn.conversation_id)
            entered.set()
            release.wait(5)

    host = SessionPluginHost(
        inbox=Routes(AGENT, SENDER, {"d-1": CONV_A, "d-2": CONV_B}), plugins=(Busy(),), max_workers=1, conversation_port=InMemoryBlockStore().as_port(),
    )
    discard = host._discard_future

    def bounded_discard(future, *args):
        if future.cancelled():
            if not host._lock.acquire(timeout=0.25):
                blocked.append(future)
                return
            host._lock.release()
        discard(future, *args)

    monkeypatch.setattr(host, "_discard_future", bounded_discard)
    try:
        host.observe(_turn_event())
        assert entered.wait(2)
        host.observe(_turn_event(conversation=CONV_B, delivery_id="d-2", turn_id="t-2"))
        start = time.monotonic()
        with pytest.raises(RuntimeError, match="did not drain"):
            close_app_session_plugins(host, timeout=0)
        assert time.monotonic() - start < 1 and not blocked
    finally:
        release.set()
    assert host.wait_idle(2) and host.close(2)
    assert runs == [CONV_A]


def test_host_seeds_from_current_block_before_any_plugin_reads():
    store = InMemoryBlockStore()
    store.allow_member(CONV_A, AGENT)
    seen = []

    class Reader:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            rows = ctx.new_visible_messages()
            previous = ctx.own_block("recap")
            seen.append([row.body for row in rows])
            if previous:
                ctx.edit_own_block(block_id=previous.block_id, body=rows[-1].body, covered_cursor=rows[-1].effective_cursor)
            else:
                ctx.write_block(kind="recap", body=rows[-1].body, covered_cursor=rows[-1].effective_cursor)

    def invoke(host, n):
        store.append_message(CONV_A, block_id=f"m{n}", author=SENDER, body=str(n), created_at_ms=n)
        host.observe(_turn_event(turn_id=f"t{n}", seq=n))
        assert host.wait_idle(2)

    first = SessionPluginHost(inbox=ROUTES, plugins=(Reader(),), conversation_port=store.as_port())
    try:
        invoke(first, 1)
        restarted = SessionPluginHost(inbox=ROUTES, plugins=(Reader(),), conversation_port=store.as_port())
        try:
            invoke(restarted, 2)
        finally:
            assert restarted.close()
        invoke(first, 3)
        assert seen == [["1"], ["2"], ["3"]]
    finally:
        assert first.close()


def test_coverage_is_required_even_after_reading_messages():
    import inspect

    for method in (SessionContext.write_block, SessionContext.edit_own_block):
        assert inspect.signature(method).parameters["covered_cursor"].default is inspect.Parameter.empty
