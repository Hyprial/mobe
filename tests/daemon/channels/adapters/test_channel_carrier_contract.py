"""L1-L4, L6-L7: the claude channel as a full member carrier (wp5c.md §4, §6.3).

A real ``DaemonApplication`` over the member inbox authority with the WP7
reply-reminder consumer wired, a real ``ClaudeChannelAdapter`` whose
``message.*`` calls reach that application through the real
``StatelessDaemonProxy`` and whose turn reports reach a real
``MemberCarrierRelay`` through the real ``MemberReportClient``, and the real
pulse files the Claude Code hooks write.  Completed member turns reach the
reminder through ``DaemonHookService.drain_member_turns``, so the reminder
window is the member turn's ``reminderSinceMs``.  The fixtures never preset a
``last_end``: the first turn of a new session must already be covered.

The reminder tests seed their request after ``start``: the member turn is
stamped with the relay's wall clock and a message's ``fetched_at_ms`` is its
first fetch, so a request the startup doorbell already captured would fall
before the window.  The legacy fixture hid this behind a daemon fake clock that
lagged the startup fetch.
"""

from __future__ import annotations

import json
import time
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.wiring.reply_reminder_hooks import (
    wire_reply_reminder_hooks,
)
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.hooks import DaemonHookService
from mobe.core.app.turn_pulse import signal_turn_ended
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.edge.api.mcp import (
    ClaudeChannelAdapter,
    ClaudeChannelDriver,
    StatelessDaemonProxy,
    WakeCoordinator,
    WakeTarget,
)
from mobe.core.edge.api.mcp.api import DaemonDisconnected, DaemonRequestRejected
from mobe.core.edge.api.mcp.channel.loops import _forward_turn_signals
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, HookBus, canonical_agent_uri
from tests.daemon.channels.member_rig import (
    TURN_ENDED,
    TURN_STARTED,
    MemberRelayRig,
)
from tests.daemon.harnesses.carrier.turns.support import (
    _Recorder,
    _wall_clock,
)
from tests.daemon.harnesses.interactive.member_channel.inbox_support import (
    open_member_inbox,
)
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

NODE = "test-node"
OWNER = "test-owner"
A_NAME = "carrier-a"
X_URI = canonical_agent_uri(OWNER, NODE, "peer-x")
SESSION = "session-1"


class _LaunchRefs:
    """The harness projection of the member launch that owns ``SESSION``.

    It is how the daemon authenticates the member's ``sessionRef`` on
    ``message.*`` without an interactive-session registration.
    """

    def projected_worker_session_refs(self) -> dict[tuple[str, str], str]:
        return {("claude", A_NAME): SESSION}

    def status(self) -> tuple[()]:
        return ()


class _MemberApp:
    """One application over the member inbox, its hook drain and a recording lane."""

    def __init__(self, tmp_path: Path, clock: dict[str, int]) -> None:
        self.clock = clock
        self._stack = ExitStack()
        authority = tmp_path / "authority"
        authority.mkdir()
        self.inbox = open_member_inbox(authority)
        self.recorder = _Recorder()
        dependencies = dict(daemon_dependencies())
        reminders = dependencies.pop("reply_reminder_consumer_factory")
        try:
            self.app = DaemonApplication(
                state_dir=tmp_path / "state",
                socket_path=tmp_path / "daemon.sock",
                node_id=NODE,
                owner=OWNER,
                reply_reminder_consumer_factory=None,
                **dependencies,
            )
        except BaseException:
            self.inbox.close()
            raise
        self.app._inbox = self.inbox
        self._stack.callback(self.app._close)
        self.app._presence = object()
        self.app._harnesses = _LaunchRefs()
        self.app._cell_delivery = AdmittingCellDelivery()
        self.app._adapters = None
        self.app.handle("agent.create", {"name": A_NAME})
        self.app.desired_state.upsert_harness(
            HarnessLaunchSpec(harness="claude", name=A_NAME, headless=False, session_ref=SESSION)
        )
        self.bus = HookBus(
            actor_host=self.app._agent_session_domains.actor_hosts.host_for("hooks")
        )
        self._stack.callback(lambda: self.bus.close(5.0))
        self.hooks = DaemonHookService(
            bus=self.bus,
            config_path_for_agent=lambda _actor: tmp_path / "absent" / "hooks.json",
            consumers={},
            handler_notifier=lambda *_args, **_kwargs: None,
            member_turn_inbox=self.inbox,
            clock_ms=lambda: clock["now"],
        )
        self.app._daemon_hooks = self.hooks
        self.hooks.register_consumer(
            "recorder", self.recorder, ("turn.started", "turn.completed", "turn.failed")
        )
        wire_reply_reminder_hooks(
            inbox=self.inbox,
            node_id=NODE,
            clock_ms=lambda: clock["now"],
            consumer_factory=reminders,
            daemon_hooks=self.hooks,
        )

    @property
    def a_uri(self) -> str:
        agent = self.app.agents.get(A_NAME)
        assert agent is not None
        return agent.uri

    def serve(self, rig: MemberRelayRig, epoch: str | None = None) -> Any:
        """One relay generation for ``rig``; the caller closes it."""

        return rig.serve(
            epoch or self.app.epoch,
            inbox=self.inbox,
            drain_member_turns=self.hooks.drain_member_turns,
        )

    def close(self) -> None:
        self._stack.close()


class _Channel:
    async def notify(self, method: str, params: dict[str, Any]) -> None:
        return None


class _Factory:
    """A daemon connection factory over a real application; records frames.

    The member relay's frames land in the same list (``MemberRelayRig.record``)
    so tests read one ordered log of business and turn calls.
    """

    def __init__(self, app: _MemberApp, tmp_path: Path) -> None:
        self.app = app
        self.frames: list[tuple[str, dict[str, Any]]] = []
        self.fail_once: dict[str, int] = {}
        self.rig = MemberRelayRig(tmp_path, actor=app.a_uri, session_ref=SESSION)
        self.rig.record(self.frames, self.fail_once)
        self._relays = ExitStack()
        app._stack.callback(self._relays.close)
        self.relay = self._relays.enter_context(app.serve(self.rig))

    def replace_daemon(self, epoch: str) -> None:
        """Close the relay generation and serve a new one at ``epoch``."""

        self._relays.close()
        self.relay = self._relays.enter_context(self.app.serve(self.rig, epoch))

    def of(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params in self.frames if name == method]

    @asynccontextmanager
    async def connect(self):  # type: ignore[no-untyped-def]
        factory = self

        class Connection:
            async def request(
                self, method: str, params: dict[str, Any], *, request_id: str | None = None
            ) -> dict[str, Any]:
                factory.frames.append((method, dict(params)))
                if factory.fail_once.get(method, 0) > 0:
                    factory.fail_once[method] -= 1
                    raise DaemonDisconnected("scripted transport loss")
                try:
                    return factory.app.app.handle(method, dict(params))
                except DaemonRequestError as error:
                    raise DaemonRequestRejected(error.code, str(error)) from error

        yield Connection()


def _adapter(factory: _Factory, turns: Path) -> ClaudeChannelAdapter:
    actor = factory.app.a_uri
    return ClaudeChannelAdapter(
        StatelessDaemonProxy(factory),  # type: ignore[arg-type]
        WakeCoordinator(
            {actor: WakeTarget(cwd="/work", command=("claude",))},
            ClaudeChannelDriver(_Channel()),
        ),
        actor=actor,
        session_ref=SESSION,
        cwd="/work",
        command=("claude",),
        member_reports=factory.rig.client,
        turn_signal_dir=turns,
    )


def _seed(app: _MemberApp, message_id: str, intent: str) -> None:
    app.inbox.receive(
        InboxMessage(
            message_id=message_id,
            conversation_id="conv-turns",
            sender=X_URI,
            recipient=app.a_uri,
            payload=json.dumps({"message": "body"}).encode(),
            intent=intent,
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1,
            summary="S",
        )
    )


def _pending_ids(app: _MemberApp) -> list[str]:
    listed = app.app.handle(
        "message.pending.list",
        {"actor": app.a_uri, "sessionRef": SESSION, "fetched": True},
    )
    return sorted(
        row["messageId"] for row in listed["messages"] if row.get("kind") != "notice"
    )


def _stop(turns: Path) -> None:
    signal_turn_ended(turns)


def _prompt(turns: Path) -> None:
    signal_turn_ended(turns / "start")


def _fixture(tmp_path: Path) -> tuple[_MemberApp, _Factory, ClaudeChannelAdapter, Path, dict[str, int]]:
    clock = _wall_clock()
    app = _MemberApp(tmp_path, clock)
    try:
        factory = _Factory(app, tmp_path)
    except BaseException:
        app.close()
        raise
    turns = tmp_path / "session.turns"
    return app, factory, _adapter(factory, turns), turns, clock


@pytest.mark.anyio
async def test_first_turn_of_a_new_session_gets_a_reminder(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        await adapter.start()
        _seed(app, "r1", "request")

        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        read = await adapter.harness_read()
        assert [row["messageId"] for row in read["items"]] == ["r1"]

        clock["now"] += 60_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)

        assert app.recorder.wait_for(lambda: len(app.inbox.system_notices(app.a_uri)) == 1)
        assert "r1" in app.inbox.system_notices(app.a_uri)[0].summary
        started = factory.of(TURN_STARTED)
        ended = factory.of(TURN_ENDED)
        assert len(started) == 1 and ended[0]["reportIds"] == [started[0]["reportId"]]
    finally:
        app.close()


@pytest.mark.anyio
async def test_turn_end_settles_by_hint_without_answering(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        _seed(app, "r1", "request")
        _seed(app, "p1", "reply")
        _seed(app, "e1", "event")
        await adapter.start()

        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        await adapter.harness_read()
        clock["now"] += 60_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)

        assert sorted(p["messageId"] for p in factory.of("message.settle_hint")) == [
            "e1",
            "p1",
            "r1",
        ]
        assert sorted(p["messageId"] for p in factory.of("message.ack")) == ["e1", "p1"]
        assert factory.of("message.reply") == []
        assert _pending_ids(app) == ["r1"]
        # Settlement waited for the Stop report to be confirmed.
        order = [name for name, _ in factory.frames]
        assert order.index(TURN_ENDED) < order.index("message.settle_hint")
    finally:
        app.close()


@pytest.mark.anyio
async def test_late_start_signal_is_backfilled_by_read(tmp_path: Path) -> None:
    """The tool read opens the turn before its own consuming batch capture."""

    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        await adapter.start()
        _seed(app, "r1", "request")

        await adapter.harness_read()  # no start pulse yet
        order = [
            name
            for name, params in factory.frames
            if name in (TURN_STARTED, "message.pending.batch")
        ]
        started_at = order.index(TURN_STARTED)
        assert order[-1] == "message.pending.batch"
        assert started_at == len(order) - 2

        _prompt(turns)  # the late pulse of the same turn
        await _forward_turn_signals(adapter, turns)
        assert len(factory.of(TURN_STARTED)) == 1
        assert not tuple((turns / "start").iterdir())

        clock["now"] += 60_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)
        assert app.recorder.wait_for(lambda: len(app.inbox.system_notices(app.a_uri)) == 1)
        assert "r1" in app.inbox.system_notices(app.a_uri)[0].summary
    finally:
        app.close()


@pytest.mark.anyio
async def test_turn_signals_are_retried_across_child_restart(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        await adapter.start()
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        assert len(factory.of(TURN_STARTED)) == 1
        report_id = factory.of(TURN_STARTED)[0]["reportId"]

        clock["now"] += 1_000
        _stop(turns)
        # The proxy retries a lost socket once: fail both attempts.
        factory.fail_once[TURN_ENDED] = 2
        await _forward_turn_signals(adapter, turns)
        assert (turns / "state" / "open-turn").is_file()
        assert len(tuple(turns.iterdir())) == 3  # state/, start/, the Stop pulse

        restarted = _adapter(factory, turns)  # a new channel child
        await restarted.start()
        await _forward_turn_signals(restarted, turns)

        ended = factory.of(TURN_ENDED)
        assert [p["reportIds"] for p in ended] == [[report_id]] * 3  # 2 lost + 1 sent
        assert app.recorder.wait_for(lambda: len(app.recorder.of("turn.completed")) == 1)
        time.sleep(0.1)
        assert len(app.recorder.of("turn.completed")) == 1
        assert not (turns / "state" / "open-turn").exists()
        assert [p.name for p in turns.iterdir() if p.is_file()] == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_a_start_over_an_unclosed_turn_reports_it_failed(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        await adapter.start()
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        assert len(factory.of(TURN_STARTED)) == 1
        first = factory.of(TURN_STARTED)[0]["reportId"]

        clock["now"] += 1_000
        _prompt(turns)  # the previous turn never reached Stop (StopFailure)
        await _forward_turn_signals(adapter, turns)

        ended = factory.of(TURN_ENDED)
        assert ended[0]["reportIds"] == [first] and ended[0]["status"] == "failed"
        assert len(factory.of(TURN_STARTED)) == 2
        # The current-run refresh is observation; only boundary reports order here.
        order = [
            name
            for name, _ in factory.frames
            if name in {TURN_STARTED, TURN_ENDED}
        ]
        assert order == [TURN_STARTED, TURN_ENDED, TURN_STARTED]
        assert factory.of("message.settle_hint") == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_explicit_ack_makes_the_end_of_turn_query_idempotent(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        _seed(app, "e1", "event")
        await adapter.start()
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        await adapter.harness_read()
        await adapter.harness_ack("e1")

        clock["now"] += 60_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)  # must not raise or retry forever
        await _forward_turn_signals(adapter, turns)

        assert len(factory.of(TURN_STARTED)) == 1
        assert _pending_ids(app) == []
        assert len(factory.of("message.settle_hint")) <= 1
        assert not (turns / "state" / "open-turn").exists()
    finally:
        app.close()


@pytest.mark.anyio
async def test_doorbell_listing_is_not_injection(tmp_path: Path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        _seed(app, "e1", "event")
        await adapter.start()  # the doorbell list enqueues e1 but injects nothing
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        clock["now"] += 60_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)

        assert len(factory.of(TURN_STARTED)) == 1
        assert factory.of("message.settle_hint") == []
        assert _pending_ids(app) == ["e1"]
    finally:
        app.close()


@pytest.mark.anyio
async def test_text_of_all_fields_reaches_the_channel_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []

    async def notify(_channel: _Channel, _method: str, params: dict[str, Any]) -> None:
        shown.append(params["content"])

    monkeypatch.setattr(_Channel, "notify", notify)
    text = "text \ud800"
    app, _, adapter, _, _ = _fixture(tmp_path)
    try:
        await adapter.start()
        _seed(app, "r1", "request")
        row = app.inbox.pending_messages(app.a_uri)[0]
        sender = {"kind": text, "platformId": text, "displayName": text}
        origin = {"via": text, "provider": text, "sender": sender}
        payload = json.dumps({"message": text, "origin": origin}).encode()
        assert app.inbox.receive(replace(row, message_id="r2", payload=payload)).accepted
        _seed(app, "r3", "request")

        await adapter.poll_once()

        assert len(shown) == 1
        assert all(f"messageId: {name}\n" in shown[0] for name in ("r1", "r2", "r3"))
        assert "provider=text \ufffd" in shown[0]
        read = await adapter.harness_read()
        assert [row["messageId"] for row in read["items"]] == ["r1", "r2", "r3"]
        for name in ("r1", "r2", "r3"):
            await adapter.harness_ack(name)
        assert _pending_ids(app) == []
    finally:
        app.close()
