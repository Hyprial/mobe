"""Transport declarations have bounded metadata distinct from callback actors.

Decision record (S6 slice A2, 2026-12-22):
- Five tests in this file exercise TransportSessionAuthority directly over the
  in-memory fake ``Native`` double and never open a transport session; they are
  unchanged:
  - test_320_route_pairs_fit_bounded_declarations_without_callback_actors
  - test_declaration_limit_is_exact_and_retire_releases_credit
  - test_retired_callback_actor_keeps_credit_until_callback_finishes
  - test_failed_callback_actor_start_releases_only_unaccepted_reservation
  - test_observational_timeout_retains_accepted_native_registration
- ``test_real_loopback_native_declarations_share_control_owner_budget`` now runs
  on both python and rust through ``open_transport_session`` using contract
  ``KeySpace`` families (``actor_liveliness`` and ``custody_receipt``), keeping
  the Python-native private checks on the python arm.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport.api import TransportSample
from mobe.core.edge.adapters.transport.transport import session_actor
from mobe.core.edge.adapters.transport.transport.session_actor import (
    ChangeRebuildHook,
    Declare,
    TransportSessionAuthority,
)
from mobe.kernel import AdmissionResult
from mobe.core.runtime.ports import KeySpace
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


class Registration:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class Native:
    config = SimpleNamespace(connect=())

    def __init__(self) -> None:
        self.registrations: list[Registration] = []
        self.callbacks: list[object] = []
        self.closed = False

    def _register(self, callback: object | None = None) -> Registration:
        handle = Registration()
        self.registrations.append(handle)
        if callback is not None:
            self.callbacks.append(callback)
        return handle

    def declare_liveliness(self, _key: str) -> Registration:
        return self._register()

    def declare_queryable(self, _key: str, callback) -> Registration:
        return self._register(callback)

    def subscribe(self, _key: str, callback) -> Registration:
        return self._register(callback)

    def observe_liveliness(self, _key: str, callback, *, history: bool = True) -> Registration:
        return self._register(callback)

    def close(self) -> None:
        self.closed = True


def test_320_route_pairs_fit_bounded_declarations_without_callback_actors() -> None:
    native = Native()
    owner = TransportSessionAuthority(native, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    registrations = []
    try:
        for index in range(320):
            registrations.append(owner.declare_liveliness(f"actor/{index}"))
            registrations.append(
                owner.declare_queryable(f"inbox/{index}", lambda _selector: b"ok")
            )
        assert len(registrations) == 640
        assert owner.projection().registrations == 640
        assert len(owner._callbacks) == 640
        assert owner.callback_pool_snapshot().registrations == 0
        assert len(native.registrations) == 640
    finally:
        for registration in reversed(registrations):
            registration.close()
        owner.close()
    assert native.closed


def test_declaration_limit_is_exact_and_retire_releases_credit() -> None:
    native = Native()
    owner = TransportSessionAuthority(
        native, declaration_capacity=4, callback_registration_capacity=1, 
    actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    registrations = []
    try:
        for index in range(2):
            registrations.append(owner.declare_liveliness(f"actor/{index}"))
            registrations.append(owner.declare_queryable(f"inbox/{index}", lambda _s: b"ok"))
        assert len(owner._callbacks) == 4
        with pytest.raises(RuntimeError, match="declaration capacity exhausted"):
            owner.declare_liveliness("actor/overflow")
        assert len(native.registrations) == 4
        registrations.pop().close()
        registrations.pop().close()
        assert len(owner._callbacks) == 2
        registrations.append(owner.declare_liveliness("actor/replacement"))
        registrations.append(owner.declare_queryable("inbox/replacement", lambda _s: b"ok"))
        assert len(owner._callbacks) == 4
    finally:
        for registration in reversed(registrations):
            registration.close()
        owner.close()


def test_retired_callback_actor_keeps_credit_until_callback_finishes() -> None:
    native = Native()
    owner = TransportSessionAuthority(
        native, declaration_capacity=8, callback_registration_capacity=1, 
    actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    entered = threading.Event()
    release = threading.Event()

    def held(_sample: TransportSample) -> None:
        entered.set()
        assert release.wait(3)

    first = owner.subscribe("sample/held", held)
    second = None
    try:
        assert owner.callback_pool_snapshot().registrations == 1
        native.callbacks[-1](TransportSample("sample/held", b"x"))
        assert entered.wait(1)
        first.close()
        assert owner.callback_pool_snapshot().retired == 1
        with pytest.raises(RuntimeError, match="callback registration capacity exhausted"):
            owner.subscribe("sample/overflow", lambda _sample: None)
        release.set()
        deadline = time.monotonic() + 2
        while second is None and time.monotonic() < deadline:
            try:
                second = owner.subscribe("sample/recovered", lambda _sample: None)
            except RuntimeError as error:
                assert "callback registration capacity exhausted" in str(error)
                time.sleep(0.01)
        assert second is not None
        assert owner.callback_pool_snapshot().registrations == 1
    finally:
        release.set()
        if second is not None:
            second.close()
        owner.close()


def test_failed_callback_actor_start_releases_only_unaccepted_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native = Native()
    owner = TransportSessionAuthority(
        native, declaration_capacity=4, callback_registration_capacity=1, 
    actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    original_register = owner._callback_pool.register

    def fail_callback(_token: str):
        raise RuntimeError("synthetic callback registration failure")

    monkeypatch.setattr(owner._callback_pool, "register", fail_callback)
    try:
        with pytest.raises(RuntimeError, match="synthetic callback registration failure"):
            owner.subscribe("sample/fail", lambda _sample: None)
        assert owner._callbacks == {}
        assert owner.callback_pool_snapshot().registrations == 0
        assert native.registrations == []
        monkeypatch.setattr(owner._callback_pool, "register", original_register)
        registration = owner.subscribe("sample/recovered", lambda _sample: None)
        registration.close()
    finally:
        owner.close()


@pytest.mark.parametrize("kind", ["declare_queryable", "subscribe"])
def test_observational_timeout_retains_accepted_native_registration(kind) -> None:
    native = Native()
    entered = threading.Event()
    release = threading.Event()
    original_declare = getattr(native, kind)

    def held_declare(key, callback):
        entered.set()
        assert release.wait(3)
        return original_declare(key, callback)

    setattr(native, kind, held_declare)
    owner = TransportSessionAuthority(native, timeout=0.03, declaration_capacity=4, actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    try:
        with pytest.raises(TimeoutError, match="remains accepted"):
            getattr(owner, kind)("inbox/held", lambda _selector: b"ok")
        assert entered.is_set()
        assert len(owner._callbacks) == 1
        assert owner.callback_pool_snapshot().registrations == int(kind == "subscribe")
        release.set()
        deadline = time.monotonic() + 2
        while not native.registrations and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(native.registrations) == 1
        assert len(owner._callbacks) == 1
    finally:
        release.set()
        owner.close()


@pytest.fixture
def single_registration_owner():
    native = Native()
    owner = TransportSessionAuthority(
        native,
        timeout=3.0,
        declaration_capacity=1,
        callback_registration_capacity=1,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )
    try:
        yield native, owner
    finally:
        owner.close()


def test_native_registration_timeout_releases_credit(single_registration_owner, monkeypatch):
    native, owner = single_registration_owner

    def fail_subscribe(_key, _callback):
        raise TimeoutError("native subscription timed out")

    with monkeypatch.context() as patch:
        patch.setattr(native, "subscribe", fail_subscribe)
        with pytest.raises(TimeoutError, match="native subscription timed out"):
            owner.subscribe("sample/fail", lambda _sample: None)

    assert owner.projection().pending == 0
    assert owner._callbacks == {}
    assert owner.callback_pool_snapshot().registrations == 0
    owner.subscribe("sample/recovered", lambda _sample: None).close()


@pytest.mark.parametrize("failure", ["subscription", "hook", "completion_hook", "lane"])
def test_registration_failure_after_caller_timeout_releases_credit(
    single_registration_owner, monkeypatch, failure,
):
    native, owner = single_registration_owner
    release = threading.Event()
    error = OSError("registration failed")
    original_operate = owner._operate
    original_submit = owner._control.submit

    def fail_subscribe(_key, _callback):
        assert release.wait(3)
        raise error

    def operate(effect):
        if isinstance(effect.command.payload, ChangeRebuildHook):
            assert release.wait(3)
            raise error
        return original_operate(effect)

    def submit(request):
        if isinstance(request.payload.command.payload, Declare):
            assert release.wait(3)
            return AdmissionResult.OVERLOADED
        return original_submit(request)

    with monkeypatch.context() as patch:
        patch.setattr(owner, "_timeout", 0.02)
        if failure == "lane":
            patch.setattr(owner._control, "submit", submit)
        elif failure == "subscription":
            patch.setattr(native, "subscribe", fail_subscribe)
        else:
            patch.setattr(owner, "_operate", operate)
        try:
            with pytest.raises(TimeoutError, match="remains accepted"):
                if failure == "hook":
                    owner.on_rebuild(lambda: None)
                elif failure == "completion_hook":
                    owner.on_rebuild_complete(lambda: None)
                else:
                    owner.subscribe("sample/fail", lambda _sample: None)
            with owner._guard:
                reply, = owner._pending.values()
                assert len(owner._callbacks) == 1
            assert not reply.ready.is_set()
        finally:
            release.set()
        assert reply.ready.wait(3)

    if failure == "lane":
        assert str(reply.error) == "transport effect overloaded"
    else:
        assert reply.error is error
    assert owner.projection().pending == 0
    assert owner._callbacks == {}
    assert owner.callback_pool_snapshot().registrations == 0
    if failure in {"hook", "completion_hook"}:
        assert not owner._hooks and not owner._completion_hooks
        register = owner.on_rebuild if failure == "hook" else owner.on_rebuild_complete
        register(lambda: None)()
    else:
        owner.subscribe("sample/recovered", lambda _sample: None).close()


def test_unaccepted_registration_releases_credit(single_registration_owner, monkeypatch):
    native, owner = single_registration_owner
    cell_type = type(owner._cell)
    original_tell = cell_type.tell

    def tell(cell, command):
        if cell is owner._cell and isinstance(getattr(command, "payload", None), Declare):
            return AdmissionResult.OVERLOADED
        return original_tell(cell, command)

    with monkeypatch.context() as patch:
        patch.setattr(cell_type, "tell", tell)
        with pytest.raises(RuntimeError, match="transport admission overloaded"):
            owner.subscribe("sample/unaccepted", lambda _sample: None)

    assert native.registrations == []
    assert owner.projection().pending == 0
    assert owner._callbacks == {}
    assert owner.callback_pool_snapshot().registrations == 0
    owner.subscribe("sample/recovered", lambda _sample: None).close()


@pytest.mark.parametrize("failure", ["native", "admission", "lane"])
@pytest.mark.parametrize("kind", ["token", "queryable", "query_handler"])
def test_failed_declaration_without_callback_slot_releases_credit(
    single_registration_owner, monkeypatch, kind, failure,
):
    _native, owner = single_registration_owner
    cell_type = type(owner._cell)
    original_tell = cell_type.tell
    original_operate = owner._operate
    original_submit = owner._control.submit

    def declares(command):
        return isinstance(getattr(command, "payload", None), Declare)

    def tell(cell, command):
        if cell is owner._cell and declares(command):
            return AdmissionResult.OVERLOADED
        return original_tell(cell, command)

    def operate(effect):
        if declares(effect.command):
            raise OSError("native declaration failed")
        return original_operate(effect)

    def submit(request):
        if declares(request.payload.command):
            return AdmissionResult.OVERLOADED
        return original_submit(request)

    with monkeypatch.context() as patch:
        if failure == "native":
            patch.setattr(owner, "_operate", operate)
            expected = pytest.raises(OSError, match="native declaration failed")
        elif failure == "admission":
            patch.setattr(cell_type, "tell", tell)
            expected = pytest.raises(RuntimeError, match="transport admission overloaded")
        else:
            patch.setattr(owner._control, "submit", submit)
            expected = pytest.raises(RuntimeError, match="transport effect overloaded")
        with expected:
            owner._declare(kind, "sample/fail", None if kind == "token" else lambda *_args: None)

    pool = owner.callback_pool_snapshot()
    assert (pool.registrations, pool.retired, pool.outstanding) == (0, 0, 0)
    assert owner._callbacks == {}
    assert owner.projection().pending == 0
    owner.subscribe("sample/recovered", lambda _sample: None).close()


def test_failed_retire_preserves_registration_for_retry(single_registration_owner, monkeypatch):
    native, owner = single_registration_owner
    registration = owner.subscribe("sample/first", lambda _sample: None)

    def fail_close():
        raise OSError("native retire failed")

    with monkeypatch.context() as patch:
        patch.setattr(native.registrations[0], "close", fail_close)
        with pytest.raises(OSError, match="native retire failed"):
            registration.close()

    assert owner.projection().registrations == 1
    assert len(owner._callbacks) == 1
    assert owner.callback_pool_snapshot().registrations == 1
    with pytest.raises(RuntimeError, match="declaration capacity exhausted"):
        owner.subscribe("sample/overflow", lambda _sample: None)
    registration.close()
    assert native.registrations[0].closed
    owner.subscribe("sample/recovered", lambda _sample: None).close()


@pytest.mark.parametrize("kind", ["subscribe", "on_rebuild", "on_rebuild_complete"])
def test_registration_operation_id_failure_does_not_reserve_credit(
    single_registration_owner, monkeypatch, kind,
):
    native, owner = single_registration_owner
    token = session_actor.uuid4()
    error = OSError("operation id unavailable")
    calls = iter((token, error))

    def next_uuid():
        result = next(calls)
        if result is error:
            raise error
        return result

    register = getattr(owner, kind)
    args = ("sample/id", lambda _sample: None) if kind == "subscribe" else (lambda: None,)
    with monkeypatch.context() as patch:
        patch.setattr(session_actor, "uuid4", next_uuid)
        with pytest.raises(OSError) as caught:
            register(*args)

    assert caught.value is error
    assert native.registrations == []
    assert owner.projection().pending == 0
    assert not owner._hooks and not owner._completion_hooks
    assert owner._callbacks == {}
    assert owner.callback_pool_snapshot().registrations == 0
    registration = register(*args)
    if kind == "subscribe":
        registration.close()
    else:
        registration()


@pytest.mark.parametrize("boundary", ["wait", "tell"])
@pytest.mark.parametrize("native_fails", [False, True], ids=["success", "failure"])
def test_registration_interrupted_after_enqueue_settles_from_receipt(
    single_registration_owner, monkeypatch, boundary, native_fails,
):
    native, owner = single_registration_owner
    entered = threading.Event()
    release = threading.Event()
    error = OSError("late native failure")
    interrupt = KeyboardInterrupt()
    cell_type = type(owner._cell)
    original_tell = cell_type.tell
    original_subscribe = native.subscribe

    def subscribe(key, callback):
        entered.set()
        assert release.wait(3)
        if native_fails:
            raise error
        return original_subscribe(key, callback)

    def wait(_command, reply, _timeout):
        assert entered.wait(3)
        assert not reply.ready.is_set()
        raise interrupt

    def tell(cell, command):
        result = original_tell(cell, command)
        if cell is owner._cell and isinstance(getattr(command, "payload", None), Declare):
            assert result is AdmissionResult.ACCEPTED
            raise interrupt
        return result

    with monkeypatch.context() as patch:
        patch.setattr(native, "subscribe", subscribe)
        if boundary == "wait":
            patch.setattr(owner, "_wait", wait)
        else:
            patch.setattr(cell_type, "tell", tell)
        try:
            with pytest.raises(KeyboardInterrupt) as caught:
                owner.subscribe("sample/interrupted", lambda _sample: None)
            assert caught.value is interrupt
            assert entered.wait(3)
            with owner._guard:
                assert len(owner._pending) == 1
                reply, = owner._pending.values()
                assert len(owner._callbacks) == 1
            assert owner.callback_pool_snapshot().registrations == 1
        finally:
            release.set()
        assert reply.ready.wait(3)

    assert owner.projection().pending == 0
    if native_fails:
        assert reply.error is error
        assert owner.projection().registrations == 0
        assert owner._callbacks == {}
        assert owner.callback_pool_snapshot().registrations == 0
        owner.subscribe("sample/recovered", lambda _sample: None).close()
    else:
        assert reply.error is None
        assert len(native.registrations) == 1
        assert owner.projection().registrations == 1
        assert len(owner._callbacks) == 1
        assert owner.callback_pool_snapshot().registrations == 1
        with pytest.raises(RuntimeError, match="declaration capacity exhausted"):
            owner.subscribe("sample/overflow", lambda _sample: None)


def test_failed_registration_drains_queued_callback_without_invoking_it(
    single_registration_owner, monkeypatch,
):
    native, owner = single_registration_owner
    entered = threading.Event()
    release = threading.Event()
    seen = []

    def callback(sample):
        seen.append(sample.payload)
        entered.set()
        assert release.wait(3)

    def subscribe(key, observed):
        observed(TransportSample(key, b"running"))
        assert entered.wait(3)
        observed(TransportSample(key, b"queued"))
        raise OSError("native subscribe failed after callbacks")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(native, "subscribe", subscribe)
            with pytest.raises(OSError, match="native subscribe failed after callbacks"):
                owner.subscribe("sample/fail", callback)
        assert owner.projection().pending == 0
        assert owner._callbacks == {}
        snapshot = owner.callback_pool_snapshot()
        assert (snapshot.registrations, snapshot.retired, snapshot.outstanding) == (1, 1, 2)
        with pytest.raises(RuntimeError, match="declaration capacity exhausted"):
            owner.subscribe("sample/overflow", lambda _sample: None)
    finally:
        release.set()

    pool = owner._callback_pool
    with pool._guard:
        assert pool._guard.wait_for(lambda: not pool._slots, timeout=3)
    assert seen == [b"running"]
    assert owner.callback_pool_snapshot().outstanding == 0
    owner.subscribe("sample/recovered", lambda _sample: None).close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_real_loopback_native_declarations_share_control_owner_budget(impl: str) -> None:
    keys = KeySpace()
    owner = open_transport_session(
        impl,
        listen=(free_endpoint(),),
        declaration_capacity=16,
        callback_registration_capacity=1,
    )
    registrations = []
    try:
        for index in range(4):
            registrations.append(
                owner.declare_liveliness(keys.actor_liveliness(f"budget-actor-{index}"))
            )
            registrations.append(
                owner.declare_queryable(
                    keys.custody_receipt("budget-sender", f"m{index}"),
                    lambda _selector: b"ok",
                )
            )
        assert owner.projection().registrations == 8
        assert len(owner._callbacks) == 8
        assert len(owner._native_registrations) == 8
        assert owner.callback_pool_snapshot().registrations == 0
        if impl == "python":
            assert len(owner._native._query_registrations) == 4
    finally:
        for registration in reversed(registrations):
            registration.close()
        owner.close()
    assert owner.projection().closed is True
    assert owner.session_health()["closed"] is True
    if impl == "python":
        assert owner._native._native_closed is True
