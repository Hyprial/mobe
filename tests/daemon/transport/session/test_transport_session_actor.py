"""TransportSessionAuthority actor contract and real-loopback tests.

Decision record (S6 slice A5, 2026-12-22):
- ``test_real_loopback_query_and_liveliness_survive_rebuild`` runs on both
  python and rust through ``open_transport_session``, using contract
  ``KeySpace`` keys (``orgfs3_sync`` and ``mailbox_liveliness``).
- Python-only tests in this file (touch private Python ``ZenohTransport``
  internals directly):
  - test_orgfs_query_handler_survives_responder_authority_rebuild: closes
    private ``responder._native._session`` directly to force automatic reopen.
- All other tests use the in-memory ``Native`` double and never open a session.
"""

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
import sys
import threading
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport.api import TransportSample
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@dataclass
class Registration:
    closed: bool = False

    def close(self):
        self.closed = True


class Native:
    config = SimpleNamespace(connect=())

    def __init__(self):
        self.callbacks = []
        self.events = []

    def subscribe(self, key, callback):
        self.callbacks.append(callback)
        self.events.append("declare")
        return Registration()

    def put(self, key, payload):
        self.events.append(key)

    def validate_endpoints(self, endpoints):
        pass

    def drain_queries(self):
        pass

    def resume_queries(self):
        pass

    def reconfigure_connect(self, endpoints):
        self.events.append("rebuild")
        self.config = SimpleNamespace(connect=endpoints)

    def close(self):
        self.events.append("close")

    def declare_liveliness(self, key):
        self.events.append("declare_liveliness")
        if getattr(self, "fail_next_declare", False):
            self.fail_next_declare = False
            raise RuntimeError("session closed")
        return Registration()

    def session_health(self):
        return {"state": "open"}

    def get_liveliness(self, key, *, timeout=1.0):
        self.events.append(("liveliness", key, timeout))
        return []


class GenerationAwareTypeErrorNative(Native):
    def __init__(self):
        super().__init__()
        self.subscribe_calls = 0

    def subscribe(self, key, callback, *, generation):
        self.subscribe_calls += 1
        raise TypeError("native declaration body failed")

    def declare_liveliness(self, key, *, generation):
        return Registration()

    def close(self, deadline=None):
        self.events.append(("close", deadline))


class DeadlineNative(Native):
    def close(self, deadline=None):
        self.events.append(("close", deadline))


def test_generation_aware_type_error_is_not_retried():
    native = GenerationAwareTypeErrorNative()
    owner = TransportSessionAuthority(
        native,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )
    try:
        with pytest.raises(TypeError, match="native declaration body failed"):
            owner.subscribe("key", lambda _sample: None)
        assert native.subscribe_calls == 1
    finally:
        owner.close()


def test_close_passes_remaining_seconds_to_native_once():
    native = DeadlineNative()
    owner = TransportSessionAuthority(
        native,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )

    owner.close(2.0)

    close_calls = [event for event in native.events if event[0] == "close"]
    assert len(close_calls) == 1
    assert 1.0 < close_calls[0][1] <= 2.0


def test_missing_native_close_fails_loudly_at_close_time():
    native = SimpleNamespace(config=Native.config)
    owner = TransportSessionAuthority(
        native,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )

    with pytest.raises(AttributeError, match="close"):
        owner.close()

    calls = []
    native.close = lambda: calls.append("close")
    owner.close()
    assert calls == ["close"]


def test_liveliness_query_uses_the_data_lane_and_keeps_late_custody():
    native = Native()
    entered, release = threading.Event(), threading.Event()

    def blocked(key, *, timeout):
        entered.set()
        assert release.wait(3)
        return [TransportSample(key, b"")]

    native.get_liveliness = blocked
    owner = TransportSessionAuthority(native, timeout=0.03, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        with pytest.raises(TimeoutError):
            owner.get_liveliness("peer", timeout=1.0)
        assert entered.is_set()
        with pytest.raises(TimeoutError):
            owner.close(0.01)
        release.set()
        owner.close(2)
        assert owner.projection().closed
    finally:
        release.set()
        owner.close(2)




def test_rebuild_fences_callbacks_already_queued_in_native_adapter():
    native = Native()
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    received = []
    ready = threading.Event()

    def callback(sample):
        received.append(sample.key)
        ready.set()

    try:
        registration = owner.subscribe("key", callback)
        old_callback = native.callbacks[-1]
        owner.reconfigure_connect(("tcp/changed:1",))
        old_callback(TransportSample("old", b""))
        native.callbacks[-1](TransportSample("new", b""))
        assert ready.wait(1)
        assert received == ["new"]
        assert owner.projection().stale_callbacks == 1
        registration.close()
        native.callbacks[-1](TransportSample("retired", b""))
        assert received == ["new"]
    finally:
        owner.close()


def test_rebuild_completion_hook_observes_callbacks_complete_once():
    native = Native()
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    observed = []
    stop = owner.on_rebuild_complete(
        lambda: observed.append(owner.projection().callbacks_complete)
    )
    try:
        owner.reconfigure_connect(("tcp/changed:1",))
        assert observed == [True]
        stop()
        owner.reconfigure_connect(("tcp/changed:2",))
        assert observed == [True]
    finally:
        owner.close()


@pytest.mark.parametrize("timeout", [None, 1.0], ids=["default", "bounded"])
def test_admission_interrupt_leaves_guard_unlocked(timeout):
    native = Native()
    owner = TransportSessionAuthority(
        native,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )
    admit_code = TransportSessionAuthority._admit.__code__

    def interrupt_at_first_locked_line(frame, event, _arg):
        if frame.f_code is admit_code and event == "line" and owner._guard.locked():
            raise KeyboardInterrupt
        return interrupt_at_first_locked_line

    try:
        previous_trace = sys.gettrace()
        try:
            sys.settrace(interrupt_at_first_locked_line)
            with pytest.raises(KeyboardInterrupt):
                owner.put("interrupted", b"body", timeout=timeout)
        finally:
            sys.settrace(previous_trace)
        assert not owner._guard.locked()
        owner.put("next", b"body")
        assert native.events == ["next"]
        assert owner.projection().pending == 0
    finally:
        if owner._guard.locked():
            owner._guard.release()
        owner.close()


def test_put_timeout_retains_custody_and_rebuild_waits_for_it():
    entered, release = threading.Event(), threading.Event()
    native = Native()

    def blocked(key, payload):
        if key == "blocked":
            entered.set()
            assert release.wait(3)
        native.events.append(key)

    native.put = blocked
    owner = TransportSessionAuthority(native, timeout=0.03, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        with pytest.raises(TimeoutError, match="remains accepted"):
            owner.put("blocked", b"payload")
        assert entered.is_set()
        # Another admitted operation can complete on an independent I/O lane.
        owner.put("free", b"payload")
        with pytest.raises(TimeoutError, match="remains accepted"):
            owner.reconfigure_connect(("tcp/new:1",))
        assert "rebuild" not in native.events
        with pytest.raises(TimeoutError):
            owner.close(0.01)
        with pytest.raises(RuntimeError, match="closed"):
            owner.put("after-close", b"")
        release.set()
        owner.close(2)
        assert native.events == ["free", "blocked", "rebuild", "close"]
    finally:
        release.set()
        owner.close(2)


def test_rebuild_failure_rolls_forward_callback_generation():
    native = Native()

    def fail(endpoints):
        raise OSError("native rolled back")

    native.reconfigure_connect = fail
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    event = threading.Event()
    completed = []
    try:
        owner.subscribe("key", lambda sample: event.set())
        owner.on_rebuild_complete(lambda: completed.append(True))
        old = native.callbacks[-1]
        with pytest.raises(OSError, match="rolled back"):
            owner.reconfigure_connect(("invalid",))
        assert completed == []
        old(TransportSample("old", b""))
        assert not event.is_set()
        native.callbacks[-1](TransportSample("new", b""))
        assert event.wait(1)
    finally:
        owner.close()


def test_callback_exception_invalidates_history_without_losing_next_sample():
    import time

    native = Native()
    owner = TransportSessionAuthority(native, callback_capacity=2, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    received = []
    settled = threading.Event()

    def callback(sample):
        if sample.key == "poison":
            raise ValueError("malformed sample")
        received.append(sample.key)
        settled.set()

    try:
        owner.subscribe("key", callback)
        observed = native.callbacks[-1]
        observed(TransportSample("poison", b"bad"))
        observed(TransportSample("good", b"ok"))

        assert settled.wait(1)
        assert received == ["good"]
        assert not owner.projection().callbacks_complete
        generation = owner.projection().generation
        deadline = time.monotonic() + 3
        while (
            owner.projection().generation == generation
            or not owner.projection().callbacks_complete
        ):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert owner.projection().callbacks_complete
    finally:
        owner.close()


def test_query_preserves_all_replies_and_errors():
    native = Native()

    def query(key, payload, *, timeout, errors, all_replies):
        assert all_replies and payload == b"question"
        errors.append("remote error")
        return [TransportSample(key, b"one"), TransportSample(key, b"two")]

    native.query = query
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        errors = []
        replies = owner.query("key", b"question", errors=errors, all_replies=True)
        assert [sample.payload for sample in replies] == [b"one", b"two"]
        assert errors == ["remote error"]
    finally:
        owner.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_real_loopback_query_and_liveliness_survive_rebuild(impl: str):
    import time
    from mobe.core.edge.adapters.transport.transport import KeySpace, LivelinessDirectory

    endpoint = free_endpoint()
    first = open_transport_session(impl, listen=(endpoint,))
    try:
        second = open_transport_session(impl, connect=(endpoint,))
    except BaseException:
        first.close()
        raise
    wait_pair_connected(first, second)
    keys = KeySpace()
    query_key = keys.orgfs3_sync("actor-test", "query")
    liveliness_key = keys.mailbox_liveliness("test-node")
    directory = LivelinessDirectory(second, actor_host_fallback=standalone_actor_host_registry)
    registration = first.declare_query_handler(
        query_key, lambda selector, payload: [(selector, payload or b"empty")]
    )
    presence = first.declare_liveliness(liveliness_key)
    try:
        deadline = time.monotonic() + 3
        while "test-node" not in directory.online_mailboxes():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert (
            second.query(query_key, b"question", timeout=1)[0].payload
            == b"question"
        )
        second.reconfigure_connect((endpoint,))
        deadline = time.monotonic() + 3
        while "test-node" not in directory.online_mailboxes():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert (
            second.query(query_key, b"after", timeout=1)[0].payload == b"after"
        )
    finally:
        directory.close()
        presence.close()
        registration.close()
        second.close()
        first.close()


def test_orgfs_query_handler_survives_responder_authority_rebuild():
    import socket
    import time
    from mobe.core.edge.adapters.transport.transport import KeySpace, ZenohConfig, ZenohTransport

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"tcp/127.0.0.1:{sock.getsockname()[1]}"
    responder = TransportSessionAuthority(
        ZenohTransport(ZenohConfig(listen=(endpoint,))), 
    actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    requester = TransportSessionAuthority(
        ZenohTransport(ZenohConfig(connect=(endpoint,))), 
    actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    key = KeySpace().orgfs3_sync("space-large", "node-responder")
    registration = responder.declare_query_handler(
        key, lambda selector, _payload: [(selector, b"sync-page")]
    )
    try:
        time.sleep(0.3)
        assert requester.query(key, b"before", timeout=1.0)
        responder._native._session.close()
        responder.put("reopen/trigger", b"wake")
        deadline = time.monotonic() + 3.0
        replies = []
        while time.monotonic() < deadline and not replies:
            replies = requester.query(key, b"after", timeout=0.2)
        assert [reply.payload for reply in replies] == [b"sync-page"]
    finally:
        registration.close()
        requester.close()
        responder.close()


def test_failed_native_close_can_retry_without_reopening_admission():
    native = Native()
    attempts = []

    def close():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("transient close error")

    native.close = close
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        with pytest.raises(OSError, match="transient"):
            owner.close()
        with pytest.raises(RuntimeError, match="closed"):
            owner.put("new", b"no")
        owner.close()
        assert owner.projection().closed
        assert len(attempts) == 2
    finally:
        owner.close()


@pytest.mark.parametrize("automatic", [False, True])
def test_callback_overflow_invalidates_presence_until_history_rebuild(automatic):
    import time
    from mobe.core.edge.adapters.transport.transport import LivelinessDirectory

    native = Native()
    native.observe_liveliness = lambda key, callback, **kw: native.subscribe(
        key, callback
    )
    owner = TransportSessionAuthority(native, callback_capacity=1, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    directory = LivelinessDirectory(owner, actor_host_fallback=standalone_actor_host_registry)
    entered, release = threading.Event(), threading.Event()
    original = directory._update

    def blocked(kind, sample):
        if sample.key.endswith("blocked"):
            entered.set()
            assert release.wait(3)
        original(kind, sample)

    directory._update = blocked
    callback = native.callbacks[1]
    prefix = "mobe/v1/liveliness/mailbox/"
    try:
        callback(TransportSample(prefix + "present", b""))
        deadline = time.monotonic() + 1
        while "present" not in directory.online_mailboxes():
            assert time.monotonic() < deadline
            time.sleep(0.005)
        callback(TransportSample(prefix + "blocked", b""))
        assert entered.wait(1)
        callback(TransportSample(prefix + "queued", b""))
        callback(TransportSample(prefix + "present", b"", "delete"))
        assert not owner.projection().callbacks_complete
        assert directory.online_mailboxes() == ()
        old_generation = owner.projection().generation
        release.set()
        if automatic:
            deadline = time.monotonic() + 3
            while (
                owner.projection().generation == old_generation
                or not owner.projection().callbacks_complete
            ):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            assert "rebuild" not in native.events  # no session replacement needed
        else:
            owner.reconfigure_connect(("new",))
        assert owner.projection().callbacks_complete
        assert "present" not in directory.online_mailboxes()
    finally:
        release.set()
        directory.close()
        owner.close()


def test_presence_admission_loss_recovers_through_transport_history(monkeypatch):
    import time

    from mobe.core.engine import AdmissionResult
    from mobe.core.edge.adapters.transport.transport import LivelinessDirectory
    from mobe.core.edge.adapters.transport.transport.presence_actor import PresenceChanged

    native = Native()
    callbacks = {}
    history = set()
    actor_key = "mobe/v1/liveliness/actor/*"

    def observe(key, callback, **_kwargs):
        callbacks[key] = callback
        registration = native.subscribe(key, callback)
        if key == actor_key:
            for identity in sorted(history):
                callback(TransportSample(actor_key[:-1] + identity, b""))
        return registration

    native.observe_liveliness = observe
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    directory = LivelinessDirectory(owner, actor_host_fallback=standalone_actor_host_registry)
    old_generation = owner.projection().generation
    # ``ActorCell`` is slotted, so the rejection is installed on its class.
    cell_type = type(directory._authority._cell)
    original_tell = cell_type.tell
    rejected = threading.Event()

    def reject_once(cell, command):
        if isinstance(command, PresenceChanged) and not rejected.is_set():
            rejected.set()
            return AdmissionResult.OVERLOADED
        return original_tell(cell, command)

    monkeypatch.setattr(cell_type, "tell", reject_once)
    try:
        history.add("present")
        callbacks[actor_key](TransportSample(actor_key[:-1] + "present", b""))
        assert rejected.wait(1)
        deadline = time.monotonic() + 3
        while not (
            owner.projection().generation > old_generation
            and owner.projection().callbacks_complete
            and directory.actor_online("present")
        ):
            assert time.monotonic() < deadline, (
                owner.projection(), directory._authority.projection()
            )
            time.sleep(0.01)
        assert "rebuild" not in native.events
    finally:
        directory.close()
        owner.close()


def test_native_handoff_drop_invalidates_cached_presence_and_recovers():
    import time
    from mobe.core.edge.adapters.transport.transport import LivelinessDirectory

    native = Native()
    dropped: dict[str, int] = {}
    native.callback_overflow_count = lambda: sum(dropped.values())
    native.observe_liveliness = lambda key, callback, **kw: native.subscribe(
        key, callback
    )
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    directory = LivelinessDirectory(owner, actor_host_fallback=standalone_actor_host_registry)
    try:
        native.callbacks[1](TransportSample("mobe/v1/liveliness/mailbox/old", b""))
        deadline = time.monotonic() + 1
        while "old" not in directory.online_mailboxes():
            assert time.monotonic() < deadline
            time.sleep(0.005)
        dropped["mailbox"] = 1
        assert directory.online_mailboxes() == ()
        assert not owner.projection().callbacks_complete
        deadline = time.monotonic() + 3
        while not owner.projection().callbacks_complete:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert "old" not in directory.online_mailboxes()
        assert "rebuild" not in native.events
    finally:
        directory.close()
        owner.close()


def test_a_failed_reconfigure_reports_the_native_cause():
    """The actor is a courier for the native error: ``redial_failed`` logs it."""

    native = Native()
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    cause = RuntimeError(
        "session rebuild failed (requested open: TimeoutError: dial timed out)"
    )

    def refuse(endpoints):
        raise cause

    native.reconfigure_connect = refuse
    try:
        with pytest.raises(RuntimeError) as caught:
            owner.reconfigure_connect(("tcp/changed:1",))
        assert caught.value is cause
        assert "requested open" in str(caught.value)
    finally:
        owner.close()


def test_callback_recovery_does_not_spin_while_the_session_is_closed(monkeypatch):
    """A closed/degraded native needs a reopen, not a once-a-second refresh.

    The refresh replays declarations onto the dead session, so it can never
    succeed; the transport's reopen loop is the only owner of that recovery.
    """

    native = Native()
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    scheduled = []
    monkeypatch.setattr(
        owner._recovery_scheduler, "schedule", lambda *args: scheduled.append(args)
    )
    native.callback_overflow_count = lambda: 1
    try:
        native.session_health = lambda: {"state": "degraded"}
        owner.projection()  # a lost hand-off is observed, but not refreshed
        assert scheduled == []

        # Positive control: an open session with a lost hand-off still refreshes.
        native.session_health = lambda: {"state": "open"}
        native.callback_overflow_count = lambda: 2
        owner.projection()
        assert len(scheduled) == 1
    finally:
        owner.close()


def test_query_with_a_longer_timeout_of_its_own_outlives_the_authority_budget():
    import time

    native = Native()

    def slow(key, payload, *, timeout, errors, all_replies):
        time.sleep(0.2)
        return [TransportSample(key, b"late")]

    native.query = slow
    owner = TransportSessionAuthority(native, timeout=0.05, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        replies = owner.query("key", b"question", timeout=1.0)
        assert [sample.payload for sample in replies] == [b"late"]
    finally:
        owner.close(2)


@pytest.mark.parametrize("failure", [None, RuntimeError("refused by the session")])
def test_answer_after_the_put_deadline(monkeypatch, failure):
    from mobe.core.edge.adapters.transport.transport import session_actor

    clock = SimpleNamespace(now=100.0)
    native = Native()
    caller_waits = threading.Event()

    def late_put(key, payload, *, deadline):
        assert caller_waits.wait(3)
        clock.now = deadline + 1
        if failure is not None:
            raise failure

    native.put = late_put
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    original_wait = owner._wait

    def wait(command, reply, timeout, **kwargs):
        caller_waits.set()
        return original_wait(command, reply, timeout, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(owner, "_wait", wait)
            patch.setattr(session_actor, "time", SimpleNamespace(monotonic=lambda: clock.now))
            expected = (TimeoutError, "outcome unknown") if failure is None else (RuntimeError, "refused")
            with pytest.raises(expected[0], match=expected[1]):
                owner.put("key", b"body", timeout=5)
    finally:
        owner.close(2)
