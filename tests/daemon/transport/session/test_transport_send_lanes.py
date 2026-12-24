"""Acceptance checks for separate transport lanes with a real actor mailbox."""

from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Thread, Timer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.transport.transport import session_actor as session
from mobe.core.edge.adapters.transport.transport import session_recovery
from mobe.kernel import AdmissionResult, EffectCompleted, GenerationScheduler


WAIT = 5
FULL = "transport authority closed or overloaded"


class Timers:
    def __init__(self):
        self.started = []
        self.entered = Event()
        self.start_error = None

    def new(self, delay, callback, *, args):
        def start():
            self.started.append((args[0], delay))
            self.entered.set()
            if self.start_error is not None:
                raise self.start_error

        timer = Timer(delay, callback, args=args)
        timer.start = start
        return timer


class Native:
    config = SimpleNamespace(connect=())

    def __init__(self):
        self.sent = []
        self.queries = []
        self.subscriptions = []
        self.reconfigured = []
        self.closes = 0

    def put(self, key, payload, *, deadline=None):
        self.sent.append((key, payload))

    def get(self, key, **_kwargs):
        self.queries.append(key)
        return []

    def subscribe(self, key, _callback):
        self.subscriptions.append(key)
        return SimpleNamespace(close=lambda: None)

    def reconfigure_connect(self, endpoints):
        self.reconfigured.append(endpoints)

    def close(self):
        self.closes += 1


class Gate:
    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def hold(self):
        self.entered.set()
        assert self.release.wait(2 * WAIT), "test did not release native operation"

    def wait(self):
        assert self.entered.wait(WAIT), "native operation did not enter"


class Rig:
    def __init__(self):
        self.native = Native()
        self.timers = Timers()
        self.scheduler = GenerationScheduler(timer_factory=self.timers.new)
        self.owner: session.TransportSessionAuthority | None = None
        self.gates = []
        self.threads = []
        self.pairs = []

    def open(self, *, timeout=WAIT, **kwargs):
        self.owner = session.TransportSessionAuthority(
            self.native,
            timeout=timeout,
            scheduler=self.scheduler,
            actor_host_fallback=standalone_actor_host_registry,
            **kwargs,
        )
        return self.owner

    def gate(self):
        gate = Gate()
        self.gates.append(gate)
        return gate

    def call(self, fn, *args, **kwargs):
        future = Future()

        def run():
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as error:
                future.set_exception(error)

        thread = Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return future

    def admit(self, payload, **kwargs):
        command = session.SessionCommand(uuid4().hex, payload)
        assert self.owner is not None
        pair = command, self.owner._admit(command, **kwargs)
        self.pairs.append(pair)
        return pair

    def wait(self, pair, timeout=WAIT):
        command, reply = pair
        assert self.owner is not None
        return self.owner._wait(command, reply, timeout)

    def fill(self, make, count=256):
        return [self.admit(make(index)) for index in range(count)]

    def wait_all(self, pairs):
        for pair in pairs:
            self.wait(pair)

    def block_queries(self, count):
        gates = [self.gate() for _ in range(4)]
        original = self.native.get

        def get(key, **kwargs):
            if key.startswith("query/") and int(key[6:]) < len(gates):
                gates[int(key[6:])].hold()
            return original(key, **kwargs)

        self.native.get = get
        running = self.fill(query, count)
        for gate in gates:
            gate.wait()
        return running, gates

    def block_sends(self, count):
        gates = [self.gate() for _ in range(4)]
        original = self.native.put

        def put(key, payload, *, deadline=None):
            if key.startswith("send/") and int(key[5:]) < len(gates):
                gates[int(key[5:])].hold()
            return original(key, payload, deadline=deadline)

        self.native.put = put
        running = self.fill(publish, count)
        for gate in gates[:count]:
            gate.wait()
        return running, gates


def query(index):
    return session.Query(f"query/{index}", None, 0.1, False)


def publish(index):
    return session.Publish(f"send/{index}", b"payload")


def control(index):
    return session.Retire(f"unused/{index}")


def release_all(gates):
    for gate in gates:
        gate.release.set()


@pytest.fixture
def rig():
    test = Rig()
    try:
        yield test
    finally:
        release_all(test.gates)
        for thread in test.threads:
            thread.join(WAIT)
            assert not thread.is_alive()
        if test.owner is not None:
            for _, reply in test.pairs:
                if test.owner.projection().pending < test.owner._capacity:
                    break
                assert reply.ready.wait(WAIT)
            test.owner.close(timeout=WAIT)


def test_send_completes_with_four_queries_running_and_one_queued(rig):
    owner = rig.open()
    queries, gates = rig.block_queries(5)
    assert not queries[-1][1].ready.is_set()
    send = rig.admit(session.Publish("other/key", b"body"))
    rig.wait(send, 0.25)
    assert rig.native.sent == [("other/key", b"body")]
    assert rig.native.queries == []
    release_all(gates)
    rig.wait_all(queries)
    assert owner.projection().pending == 0


def test_query_limit_does_not_consume_send_control_or_close_places(rig):
    owner = rig.open()
    queries, gates = rig.block_queries(256)
    with pytest.raises(RuntimeError, match=FULL):
        rig.admit(query(256))
    rig.wait(rig.admit(publish(0)))
    declaration = rig.admit(session.Declare("token", "subscribe", "sample"), callback=lambda _: None)
    close = rig.admit(session.CloseSession(), close_retry=True)
    assert not declaration[1].ready.is_set() and not close[1].ready.is_set()
    release_all(gates)
    rig.wait_all([*queries, declaration, close])
    assert rig.native.subscriptions == ["sample"]
    assert rig.native.closes == 1
    assert owner.projection().pending == 0


def test_send_limit_does_not_consume_query_places(rig):
    owner = rig.open()
    sends, gates = rig.block_sends(256)
    with pytest.raises(RuntimeError, match=FULL):
        rig.admit(publish(256))
    rig.wait(rig.admit(query(0)))
    assert rig.native.queries == ["query/0"]
    release_all(gates)
    rig.wait_all(sends)
    assert owner.projection().pending == 0


def test_control_limit_does_not_consume_close_place(rig):
    owner = rig.open()
    gate = rig.gate()
    rig.native.reconfigure_connect = lambda _endpoints: gate.hold()
    first = rig.admit(session.Reconfigure(()))
    gate.wait()
    controls = rig.fill(control, 255)
    with pytest.raises(RuntimeError, match=FULL):
        rig.admit(control(255))
    close = rig.admit(session.CloseSession(), close_retry=True)
    assert not close[1].ready.is_set()
    gate.release.set()
    rig.wait_all([first, *controls, close])
    assert rig.native.closes == 1
    assert owner.projection().pending == 0


@pytest.mark.parametrize("make", [query, publish, control])
@pytest.mark.parametrize("site", ["mailbox", "effect"])
def test_explicit_refusal_releases_its_command_place(rig, monkeypatch, make, site):
    owner = rig.open(capacity=1)
    payload = make(0)
    if site == "mailbox":
        cell_type = type(owner._cell)
        original = cell_type.tell

        def tell(cell, event):
            if cell is owner._cell and getattr(event, "payload", None) is payload:
                return AdmissionResult.OVERLOADED
            return original(cell, event)

        with monkeypatch.context() as patch:
            patch.setattr(cell_type, "tell", tell)
            with pytest.raises(RuntimeError, match="transport admission overloaded"):
                rig.admit(payload)
    else:
        lane = (
            owner._data if make is query else
            getattr(owner, "_send", owner._data) if make is publish else owner._control
        )
        with monkeypatch.context() as patch:
            patch.setattr(lane, "submit", lambda _request: AdmissionResult.OVERLOADED)
            with pytest.raises(RuntimeError, match="transport effect overloaded"):
                rig.wait(rig.admit(payload))
    assert owner.projection().pending == 0
    rig.wait(rig.admit(make(1)))
    assert owner.projection().pending == 0


@pytest.mark.parametrize("automatic", [False, True], ids=["reconfigure", "refresh"])
def test_failed_retry_timer_settles_control_and_pumps_deferred_send(rig, monkeypatch, automatic):
    owner = rig.open(capacity=3)
    failed = rig.gate()
    sent = rig.gate()
    error = OSError("original native error")
    rig.timers.start_error = RuntimeError("retry timer start failed")
    original = owner._operate
    control_receipt = Future()
    deferred = Event()
    original_pump = owner._pump

    def operate(effect):
        if isinstance(effect.command.payload, (session.Reconfigure, session.RefreshCallbacks)):
            with owner._guard:
                control_receipt.set_result((effect.command, owner._pending[effect.command.operation_id]))
            failed.hold()
            raise error
        return original(effect)

    def pump():
        original_pump()
        if any(isinstance(command.payload, session.Publish) for command in owner._deferred):
            deferred.set()

    monkeypatch.setattr(owner, "_operate", operate)
    monkeypatch.setattr(owner, "_pump", pump)
    rig.native.put = lambda _key, _payload: sent.hold()
    if automatic:
        with owner._guard:
            owner._callbacks_complete = False
        owner._send_recovery_notice(0)
    else:
        rig.admit(session.Reconfigure(()))
    failed.wait()
    first = control_receipt.result(WAIT)
    later = rig.admit(publish(0))
    assert deferred.wait(WAIT)
    failed.release.set()
    try:
        assert rig.timers.entered.wait(WAIT)
        assert first[1].ready.wait(0.25), "accepted control reply was not settled"
        assert rig.timers.started == [
            ("callback-history", 1.0),
        ]
        with pytest.raises(OSError) as caught:
            rig.wait(first)
        assert caught.value is error
        sent.wait()
        assert not owner._errors
        assert owner._control.snapshot().outstanding == 0
        refill = rig.fill(control, 3)
        with pytest.raises(RuntimeError, match=FULL):
            rig.admit(control(3))
        sent.release.set()
        rig.wait_all([later, *refill])
        assert owner.projection().pending == 0
    finally:
        sent.release.set()


@pytest.fixture
def recovery_clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(session_recovery, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


def test_four_timer_start_failures_preserve_actor_and_settle_deferred_send(
    rig, monkeypatch, caplog, recovery_clock,
):
    owner = rig.open()
    initial = owner._cell.snapshot()
    failure = OSError("native reconfigure failed")
    rig.timers.start_error = RuntimeError("can't start new thread")
    native_blocked = rig.gate()
    send_deferred = Event()
    send_entered = Event()
    original_pump = owner._pump

    def reconfigure(endpoints):
        if endpoints == ("fourth",):
            native_blocked.hold()
        raise failure

    def pump():
        original_pump()
        if any(isinstance(command.payload, session.Publish) for command in owner._deferred):
            send_deferred.set()

    def put(key, payload):
        rig.native.sent.append((key, payload))
        send_entered.set()

    monkeypatch.setattr(owner, "_pump", pump)
    rig.native.reconfigure_connect = reconfigure
    rig.native.put = put
    later = None
    try:
        for endpoints in (("first",), ("second",), ("third",), ("fourth",)):
            pair = rig.admit(session.Reconfigure(endpoints))
            if endpoints == ("fourth",):
                native_blocked.wait()
                later = rig.admit(publish(0))
                assert send_deferred.wait(WAIT)
                native_blocked.release.set()
            with pytest.raises(OSError) as caught:
                rig.wait(pair)
            assert caught.value is failure
            if endpoints != ("fourth",):
                owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
        assert rig.timers.started == [("callback-history", delay) for delay in (1.0, 2.0, 4.0, 5.0)]
        assert send_entered.wait(WAIT)
        assert later is not None
        settled = later[1].ready.wait(0.25)
        state = owner._cell.snapshot()
        assert (state.state, state.generation, state.failures_in_window, settled) == (
            initial.state, initial.generation, 0, True,
        )
        rig.wait(later)
        assert rig.native.sent == [("send/0", b"payload")]
        assert owner.projection().pending == 0
        assert not any(owner._pending_by_category.values())
        assert not owner._active and not owner._errors and not owner._deferred
        assert all(lane.snapshot().outstanding == 0 for lane in (owner._data, owner._send, owner._control))
        assert "callback-history" not in rig.scheduler._entries
        warnings = [record for record in caplog.records if record.name == session_recovery.__name__]
        assert len(warnings) == 4
        assert all(record.levelname == "WARNING" and "can't start new thread" in record.message for record in warnings)
        owner.close(WAIT)
        assert rig.native.closes == 1
    finally:
        if not owner.projection().closed and owner._cell.snapshot().state.value == "quarantined":
            assert owner._cell.reset()


def test_failed_timer_start_preserves_new_native_config_after_replay_error(rig, recovery_clock):
    owner = rig.open()
    native_config = SimpleNamespace(connect=("new",))
    replay_error = OSError("replay failed")
    rig.timers.start_error = RuntimeError("can't start new thread")

    def reconfigure(_endpoints):
        rig.native.config = native_config

    def replay():
        raise replay_error

    rig.native.reconfigure_connect = reconfigure
    owner.on_rebuild(replay)
    with pytest.raises(OSError) as caught:
        owner.reconfigure_connect(native_config.connect)
    assert caught.value is replay_error
    assert rig.timers.started == [("callback-history", 1.0)]
    assert owner.config == native_config
    assert not owner.projection().callbacks_complete
    assert owner._recover_after == recovery_clock.now + 1


def test_command_after_backoff_refreshes_when_retry_timer_could_not_start(
    rig, monkeypatch, recovery_clock,
):
    owner = rig.open()
    refresh = Future()
    original = owner._operate
    rig.timers.start_error = RuntimeError("can't start new thread")

    def reconfigure(_endpoints):
        raise OSError("native reconfigure failed")

    def operate(effect):
        command = effect.command
        if isinstance(command.payload, session.RefreshCallbacks):
            with owner._guard:
                refresh.set_result((command, owner._pending[command.operation_id]))
        return original(effect)

    rig.native.reconfigure_connect = reconfigure
    monkeypatch.setattr(owner, "_operate", operate)
    with pytest.raises(OSError, match="native reconfigure failed"):
        owner.reconfigure_connect(())
    owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
    assert rig.timers.started == [("callback-history", 1.0)]
    pending_timer = "callback-history" in rig.scheduler._entries
    assert not owner.projection().callbacks_complete
    deadline = owner._recover_after
    assert deadline == recovery_clock.now + 1

    recovery_clock.now = deadline - 0.5
    owner.put("before", b"payload")
    owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
    assert not refresh.done()
    assert not owner.projection().callbacks_complete

    recovery_clock.now = deadline + 0.5
    owner.put("after", b"payload")
    rig.wait(refresh.result(WAIT))
    assert owner.projection().callbacks_complete
    assert owner._recover_after == 0
    assert rig.timers.started == [("callback-history", 1.0)]
    assert not pending_timer, "scheduler kept the timer that failed to start"


def test_initial_callback_recovery_timer_failure_preserves_backoff(rig, monkeypatch, recovery_clock):
    owner = rig.open()
    rig.timers.start_error = RuntimeError("can't start new thread")
    monkeypatch.setattr(rig.native, "callback_overflow_count", lambda: 1, raising=False)

    assert not owner.projection().callbacks_complete
    assert owner._recover_after == recovery_clock.now + 1
    assert rig.timers.started == [("callback-history", 1.0)]
    assert "callback-history" not in rig.scheduler._entries
    assert not owner.projection().callbacks_complete
    assert len(rig.timers.started) == 1


def test_unexpected_timer_error_still_reaches_actor_supervision(rig, recovery_clock):
    owner = rig.open()
    rig.timers.start_error = RuntimeError("unexpected scheduler error")
    failure = OSError("native reconfigure failed")

    def reconfigure(_endpoints):
        raise failure

    rig.native.reconfigure_connect = reconfigure
    with pytest.raises(OSError) as caught:
        owner.reconfigure_connect(())
    assert caught.value is failure
    owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
    assert owner._cell.snapshot().failures_in_window == 1
    assert owner.projection().pending == 0


def test_failed_reconfigure_does_not_schedule_retry_during_close(rig, monkeypatch):
    owner = rig.open()
    failed = rig.gate()
    error = OSError("native reconfigure failed")
    rig.timers.start_error = RuntimeError("must not try to start retry")
    deferred_close = Event()
    original_pump = owner._pump

    def reconfigure(_endpoints):
        failed.hold()
        raise error

    def pump():
        original_pump()
        if any(isinstance(command.payload, session.CloseSession) for command in owner._deferred):
            deferred_close.set()

    rig.native.reconfigure_connect = reconfigure
    monkeypatch.setattr(owner, "_pump", pump)
    first = rig.admit(session.Reconfigure(()))
    failed.wait()
    close = rig.admit(session.CloseSession(), close_retry=True)
    assert deferred_close.wait(WAIT)
    failed.release.set()
    with pytest.raises(OSError) as caught:
        rig.wait(first)
    assert caught.value is error
    rig.wait(close)
    assert rig.timers.started == []
    assert rig.native.closes == 1
    assert owner.projection().pending == 0


@pytest.mark.parametrize("native_fails", [False, True], ids=["late-success", "late-failure"])
def test_registration_settles_after_caller_times_out_while_queries_are_full(rig, native_fails):
    owner = rig.open(declaration_capacity=1, callback_registration_capacity=1)
    queries, gates = rig.block_queries(256)
    original = rig.native.subscribe
    error = OSError("native subscribe failed")

    def subscribe(key, callback):
        if key == "first" and native_fails:
            raise error
        return original(key, callback)

    rig.native.subscribe = subscribe
    declaration = rig.admit(session.Declare("first", "subscribe", "first"), callback=lambda _: None)
    with pytest.raises(TimeoutError, match="remains accepted"):
        rig.wait(declaration, 0)
    release_all(gates)
    if native_fails:
        with pytest.raises(OSError) as caught:
            rig.wait(declaration)
        assert caught.value is error
        assert owner.callback_pool_snapshot().registrations == 0
        assert not owner._callbacks
        owner.subscribe("second", lambda _: None).close()
    else:
        rig.wait(declaration)
        assert owner.projection().registrations == 1
        assert owner.callback_pool_snapshot().registrations == 1
        with pytest.raises(RuntimeError, match="declaration capacity exhausted"):
            owner.subscribe("second", lambda _: None)
    rig.wait_all(queries)
    assert owner.projection().pending == 0


def test_four_send_workers_and_independent_query(rig):
    rig.open()
    sends, gates = rig.block_sends(3)
    sends.append(rig.admit(publish(3)))
    gates[3].wait()
    fifth_entered = Event()
    original = rig.native.put

    def put(key, payload):
        if key == "send/4":
            fifth_entered.set()
        return original(key, payload)

    rig.native.put = put
    fifth = rig.admit(publish(4))
    rig.wait(rig.admit(query(0)), 0.25)
    assert not fifth_entered.is_set()
    gates[0].release.set()
    assert fifth_entered.wait(WAIT)
    rig.wait(fifth)
    assert rig.native.sent == [("send/0", b"payload"), ("send/4", b"payload")]
    release_all(gates)
    rig.wait_all(sends)


@pytest.mark.parametrize("timeout", [None, 0.1], ids=["default", "bounded"])
def test_put_deadline_while_queued_behind_four_sends(rig, timeout):
    owner = rig.open(timeout=0.2)
    sends, gates = rig.block_sends(4)
    message = "remains accepted" if timeout is None else "outcome unknown"
    with pytest.raises(TimeoutError, match=message):
        owner.put("queued", b"body", timeout=timeout)
    assert owner._pending_by_category["send"] == 5
    release_all(gates)
    rig.wait_all(sends)
    owner.reconfigure_connect(())
    owner.put("later", b"body", timeout=WAIT)
    assert (("queued", b"body") in rig.native.sent) == (timeout is None)
    assert rig.native.sent[-1] == ("later", b"body")
    assert owner._pending_by_category["send"] == owner._send.snapshot().outstanding == 0


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
def test_nonpositive_put_timeout_never_admits(rig, monkeypatch, timeout):
    owner = rig.open()
    admitted = []
    with monkeypatch.context() as patch:
        patch.setattr(owner, "_admit", admitted.append)
        with pytest.raises(TimeoutError):
            owner.put("expired", b"body", timeout=timeout)
    assert not admitted


def test_put_deadline_includes_waiting_for_admission_guard(rig, monkeypatch):
    owner = rig.open()
    clock = SimpleNamespace(now=100.0)
    waiting_for_guard = Event()
    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class Key(str):
        def __str__(self):
            waiting_for_guard.set()
            return super().__str__()

    with owner._guard:
        waiting = rig.call(owner.put, Key("expired"), b"body", timeout=1)
        assert waiting_for_guard.wait(WAIT)
        clock.now += 2
    with pytest.raises(TimeoutError, match="before admission"):
        waiting.result(WAIT)
    owner.put("later", b"body", timeout=WAIT)
    assert rig.native.sent == [("later", b"body")]
    assert owner.projection().pending == 0


def test_put_expired_before_admission_never_reserves_a_place(rig, monkeypatch):
    owner = rig.open(capacity=1)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class Key:
        def __str__(self):
            clock.now += 2
            return "expired"

    with pytest.raises(TimeoutError):
        owner.put(Key(), b"body", timeout=1)
    assert owner._cell.snapshot().queued == 0
    assert owner.projection().pending == 0
    assert rig.native.sent == []


@pytest.mark.parametrize("control_kind", ["reconfigure", "refresh"])
def test_put_expires_while_control_barrier_is_active(rig, monkeypatch, control_kind):
    owner = rig.open(capacity=8)
    gate = rig.gate()
    original = owner._operate
    control_type = session.Reconfigure if control_kind == "reconfigure" else session.RefreshCallbacks

    def operate(effect):
        if isinstance(effect.command.payload, control_type):
            gate.hold()
        return original(effect)

    monkeypatch.setattr(owner, "_operate", operate)
    command = session.Reconfigure(()) if control_kind == "reconfigure" else session.RefreshCallbacks()
    barrier = rig.admit(command)
    gate.wait()
    with ThreadPoolExecutor(8) as callers:
        puts = [callers.submit(owner.put, f"expired/{index}", b"body", timeout=1) for index in range(8)]
    for put in puts:
        with pytest.raises(TimeoutError, match="outcome unknown"):
            put.result()
    with pytest.raises(RuntimeError, match=FULL):
        owner.put("overloaded", b"body", timeout=WAIT)
    closing = rig.admit(session.CloseSession(), close_retry=True)
    gate.release.set()
    rig.wait_all([barrier, closing])
    assert rig.native.sent == []
    assert rig.native.closes == 1
    assert not any(owner._pending_by_category.values())
    assert owner._send.snapshot().outstanding == 0


def test_put_requires_native_deadline_support(rig, monkeypatch):
    owner = rig.open()

    def legacy_put(key, payload):
        rig.native.sent.append((key, payload))

    monkeypatch.setattr(rig.native, "put", legacy_put)
    with pytest.raises(TypeError, match="deadline"):
        owner.put("bounded", b"body", timeout=WAIT)
    owner.put("default", b"body")
    assert rig.native.sent == [("default", b"body")]
    assert owner._pending_by_category["send"] == owner._send.snapshot().outstanding == 0


@pytest.mark.parametrize("native_error", [None, TimeoutError("late native timeout")])
def test_put_long_timeout_is_capped_and_native_custody_blocks_reconfigure(rig, monkeypatch, native_error):
    owner = rig.open(timeout=0.25)
    gate = rig.gate()
    before = owner._cell.snapshot()
    settled = []
    deadlines = []
    original = rig.native.put
    settle = owner._settle_reply
    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=lambda: 100.0))

    def put(key, payload, *, deadline=None):
        deadlines.append(deadline)
        gate.hold()
        original(key, payload)
        if native_error is not None:
            raise native_error

    def settle_reply(command, result=None, error=None):
        if isinstance(command.payload, session.Publish):
            settled.append(error)
        settle(command, result, error)

    monkeypatch.setattr(owner, "_settle_reply", settle_reply)
    monkeypatch.setattr(rig.native, "put", put)
    sending = rig.call(owner.put, "blocked", b"body", timeout=WAIT)
    gate.wait()
    with pytest.raises(TimeoutError, match="outcome unknown.*may still be sent"):
        sending.result(1)
    assert owner._pending_by_category["send"] == owner._send.snapshot().outstanding == 1
    rebuild = rig.admit(session.Reconfigure(("new",)))
    owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
    assert not rebuild[1].ready.is_set()
    assert rig.native.reconfigured == []
    gate.release.set()
    rig.wait(rebuild)
    assert rig.native.sent == [("blocked", b"body")]
    assert rig.native.reconfigured == [("new",)]
    assert deadlines == [100.25]
    assert settled == [native_error]
    assert owner._pending_by_category["send"] == owner._send.snapshot().outstanding == 0
    assert not owner._errors and not rig.timers.started
    assert owner._cell.snapshot().failures_in_window == before.failures_in_window
    assert owner.projection().callbacks_complete


def test_same_caller_send_overtakes_timed_out_same_key_query(rig):
    owner = rig.open()
    queries, gates = rig.block_queries(4)
    old = rig.admit(session.Query("same", None, 0.1, False))
    with pytest.raises(TimeoutError, match="remains accepted"):
        rig.wait(old, 0)
    rig.wait(rig.admit(session.Publish("same", b"body")), 0.25)
    assert rig.native.sent == [("same", b"body")]
    assert not old[1].ready.is_set()
    assert owner.projection().pending == 5
    release_all(gates)
    rig.wait_all([*queries, old])
    assert Counter(rig.native.queries)["same"] == 1


@pytest.mark.parametrize("first", ["send", "query"])
def test_successive_operations_in_same_call_chain_stay_ordered(rig, first):
    owner = rig.open()
    gate = rig.gate()
    order = []

    def put(_key, _payload):
        if first == "send":
            gate.hold()
        order.append("send")

    def get(_key, **_kwargs):
        if first == "query":
            gate.hold()
        order.append("query")
        return []

    def sequence():
        if first == "send":
            owner.put("same", b"a")
            order.append("returned")
            owner.get("same")
        else:
            owner.get("same")
            order.append("returned")
            owner.put("same", b"a")

    rig.native.put, rig.native.get = put, get
    done = rig.call(sequence)
    gate.wait()
    assert order == []
    gate.release.set()
    done.result(WAIT)
    assert order == [first, "returned", "query" if first == "send" else "send"]


def test_mailbox_accepts_exactly_770_queued_envelopes(rig, monkeypatch):
    frozen = rig.gate()
    held_query = rig.gate()
    original_receive = session.TransportSessionAuthority._receive
    freeze_id = uuid4().hex
    completion_enqueued = Event()
    query_command = session.SessionCommand(uuid4().hex, query(0))

    def receive(owner, event):
        original_receive(owner, event)
        if isinstance(event, EffectCompleted) and event.operation_id == freeze_id:
            frozen.hold()

    monkeypatch.setattr(session.TransportSessionAuthority, "_receive", receive)
    owner = rig.open()
    cell_type = type(owner._cell)
    original_tell = cell_type.tell

    def tell(cell, event):
        result = original_tell(cell, event)
        if (
            cell is owner._cell and isinstance(event, EffectCompleted)
            and event.operation_id == query_command.operation_id
            and result is AdmissionResult.ACCEPTED
        ):
            completion_enqueued.set()
        return result

    monkeypatch.setattr(cell_type, "tell", tell)
    real_get = rig.native.get

    def get(key, **kwargs):
        if key == "query/0":
            held_query.hold()
        return real_get(key, **kwargs)

    rig.native.get = get
    query_reply = owner._admit(query_command)
    held_query.wait()
    freeze = session.SessionCommand(freeze_id, session.Publish("freeze", b""))
    rig.wait((freeze, owner._admit(freeze)))
    frozen.wait()
    held_query.release.set()
    assert completion_enqueued.wait(WAIT)
    owner._send_recovery_notice(0)
    owner._send_reopen_recovery_notice(0)
    assert owner._cell.snapshot().queued == 2
    try:
        queries = rig.fill(lambda index: query(index + 1), 255)
        sends = rig.fill(publish)
        controls = rig.fill(control)
        close = rig.admit(session.CloseSession(), close_retry=True)
        assert owner._cell.snapshot().queued == 770
    finally:
        frozen.release.set()
    rig.wait_all([(query_command, query_reply), *queries, *sends, *controls, close])
    assert owner._cell.snapshot().queued == 0
    assert owner.projection().pending == 0
    assert rig.native.closes == 1


@pytest.mark.parametrize("kind", ["declare", "reconfigure", "close"])
def test_control_waits_for_accepted_queries(rig, monkeypatch, kind):
    owner = rig.open()
    queries, gates = rig.block_queries(5)
    deferred = Event()
    original_pump = owner._pump
    commands = {
        "declare": session.Declare("token", "subscribe", "sample"),
        "reconfigure": session.Reconfigure(()),
        "close": session.CloseSession(),
    }
    payload = commands[kind]

    def pump():
        original_pump()
        if any(item.payload is payload for item in owner._deferred):
            deferred.set()

    monkeypatch.setattr(owner, "_pump", pump)
    pair = rig.admit(payload, close_retry=kind == "close")
    assert deferred.wait(WAIT)
    assert not pair[1].ready.is_set()
    assert not rig.native.subscriptions and not rig.native.reconfigured and not rig.native.closes
    release_all(gates)
    rig.wait_all([*queries, pair])
    assert len(rig.native.queries) == 5
    assert (len(rig.native.subscriptions), len(rig.native.reconfigured), rig.native.closes) == (
        int(kind == "declare"), int(kind == "reconfigure"), int(kind == "close"),
    )


@pytest.mark.parametrize("first", ["send", "query"])
def test_close_waits_for_both_data_kinds_and_drains_workers(rig, monkeypatch, first):
    owner = rig.open()
    gates = {kind: rig.gate() for kind in ("send", "query")}
    deferred = Event()
    original_pump = owner._pump

    def pump():
        original_pump()
        if any(isinstance(item.payload, session.CloseSession) for item in owner._deferred):
            deferred.set()

    monkeypatch.setattr(owner, "_pump", pump)
    rig.native.put = lambda _key, _value: gates["send"].hold()

    def get(_key, **_kwargs):
        gates["query"].hold()
        return []

    rig.native.get = get
    pairs = {"send": rig.admit(publish(0)), "query": rig.admit(query(0))}
    for gate in gates.values():
        gate.wait()
    done = rig.call(owner.close, WAIT)
    assert deferred.wait(WAIT)
    gates[first].release.set()
    rig.wait(pairs[first])
    assert rig.native.closes == 0 and not done.done()
    release_all(gates.values())
    rig.wait_all(pairs.values())
    done.result(WAIT)
    owner.close()
    assert rig.native.closes == 1
    assert owner.projection().pending == 0
    for lane in (owner._data, getattr(owner, "_send", owner._data), owner._control):
        assert lane.snapshot().outstanding == 0 and lane.stopped()


@pytest.mark.parametrize("failed_lane", ["transport-send", "transport-callback"])
def test_constructor_rolls_back_send_lane_and_preserves_original_error(rig, monkeypatch, failed_lane):
    original_error = OSError(f"failed to create {failed_lane}")
    registry = standalone_actor_host_registry()
    host = registry.host_for("transport")
    created = {}
    hit = Event()
    original_lane = type(host).effect_lane

    def lane(self, *, name, **kwargs):
        if name == failed_lane:
            hit.set()
            raise original_error
        result = original_lane(self, name=name, **kwargs)
        created[name] = result
        return result

    monkeypatch.setattr(type(host), "effect_lane", lane)
    owner = None
    try:
        with pytest.raises(OSError) as caught:
            owner = session.TransportSessionAuthority(
                rig.native, scheduler=rig.scheduler, actor_host_fallback=lambda: registry,
            )
        assert hit.is_set()
        assert caught.value is original_error
        expected = {"transport-data", "transport-lifetime"}
        if failed_lane == "transport-callback":
            expected.add("transport-send")
        assert set(created) == expected
        assert all(effect_lane.stopped() for effect_lane in created.values())
    finally:
        if owner is not None:
            owner.close()
        registry.shutdown(WAIT)
