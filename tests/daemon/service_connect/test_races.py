from __future__ import annotations

from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock

import pytest

from mobe.core.edge.services.service_connect.models import CatalogEntry, invalid_registry
from mobe.core.edge.services.service_connect.io import ControllerCall, ServiceIo
from mobe.core.edge.services.service_connect import CatalogRegistry, ServiceConnectError, ServiceManager
from mobe.core.edge.services.service_connect import manager as manager_module


from .support import FakeController, FakeStatePort, ManualScheduler, write_access

CATALOG_ENTRY_PAYLOAD = CatalogEntry.from_json(
    {
        "name": "subapi",
        "deviceId": "sub2api",
        "remotePort": 8080,
        "protocol": "http",
        "localPort": 18080,
        "usage": "claude-code-baseurl",
        "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:{port}"},
        "auth": "sub2api API key; agents request grant sub2api-key through hq",
        "guide": "Export the printed environment manually. Existing streams break on restart.\n",
    }
)


def test_service_io_requires_host() -> None:
    with pytest.raises(ValueError, match="host"):
        ServiceIo()


def test_service_io_close_leaves_borrowed_host_usable(actor_host) -> None:
    first = ServiceIo(actor_host=actor_host)
    assert first.close(1.0)
    second = ServiceIo(actor_host=actor_host)
    try:
        controller = FakeController()
        assert second.control(controller, "service_status", (), 1.0) == controller.service_status()
    finally:
        assert second.close(1.0)


class _BoundedLock:
    """Expose the old inversion as a bounded error instead of a leaked deadlock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.contended = threading.Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.contended.set()
            if not self._lock.acquire(timeout=0.5):
                raise AssertionError("catalog lock acquisition deadlocked")
        return self

    def __exit__(self, *_args) -> None:
        self._lock.release()


def _manager(tmp_path, controller, state, *, actor_host):
    access = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(access)
    return ServiceManager(
        orgfs=None,
        state=state,
        persistence_late_result=None,
        controller_factory=lambda: controller,
        access_path=access,
        scheduler=ManualScheduler(),
        service_discovery=lambda: (CATALOG_ENTRY_PAYLOAD,),
        actor_host=actor_host,
    desired_state_io_factory=DesiredStateIoPort)


def test_disconnect_during_accepted_map_cannot_resurrect_intent(actor_host, tmp_path) -> None:
    controller = FakeController()
    controller.block_map = True
    state = FakeStatePort()
    manager = _manager(tmp_path, controller, state, actor_host=actor_host)
    connected: list[object] = []
    disconnected: list[object] = []
    connect_thread = threading.Thread(
        target=lambda: connected.append(manager.handle("service.connect", {"name": "subapi"}))
    )
    disconnect_thread = threading.Thread(
        target=lambda: disconnected.append(
            manager.handle("service.disconnect", {"name": "subapi"})
        )
    )
    try:
        connect_thread.start()
        assert controller.map_entered.wait(1.0)
        disconnect_thread.start()
        controller.map_release.set()
        connect_thread.join(1.0)
        disconnect_thread.join(1.0)
        assert not connect_thread.is_alive()
        assert not disconnect_thread.is_alive()
        assert connected[0]["service"]["state"] == "listening"
        assert disconnected == [{"name": "subapi", "removed": True}]
        assert state.snapshot.service_connections == ()
        assert "subapi" not in controller.services
        assert [call[0] for call in controller.calls] == ["map", "unmap"]
    finally:
        controller.map_release.set()
        manager.close(1.0)


def test_reconcile_closes_mapping_when_protected_record_disappears(actor_host, tmp_path) -> None:
    controller = FakeController()
    state = FakeStatePort()
    manager = _manager(tmp_path, controller, state, actor_host=actor_host)
    try:
        manager.handle("service.connect", {"name": "subapi"})
        manager.access_path.unlink()
        manager.reconcile()
        assert "subapi" not in controller.services
        assert state.snapshot.service_connections[0].name == "subapi"
        listed = manager.handle("service.list", {})
        assert listed["services"][0]["state"] == "failed"
    finally:
        manager.close(1.0)


def test_close_retry_drains_a_real_blocking_effect_lane(actor_host, tmp_path) -> None:
    controller = FakeController()
    controller.block_map = True
    state = FakeStatePort()
    manager = _manager(tmp_path, controller, state, actor_host=actor_host)
    close_calls: list[float] = []
    real_io_close = manager._io.close  # noqa: SLF001 - retry regression seam

    def observed_io_close(timeout: float) -> bool:
        close_calls.append(timeout)
        return real_io_close(timeout)

    manager._io.close = observed_io_close  # type: ignore[method-assign]  # noqa: SLF001
    effects: list[object] = []
    effect_thread = threading.Thread(
        target=lambda: effects.append(
            manager._io.control(  # noqa: SLF001 - drain-custody regression seam
                controller,
                "map_service",
                ("subapi", "sub2api", "tc-private", "nodekey:" + "1" * 64, 8080, 7, 18080),
                2.0,
            )
        )
    )
    effect_thread.start()
    assert controller.map_entered.wait(1.0)

    # Mutation contract: replacing the retry path with ``if self._closed:
    # return True`` makes this second assertion fail because the first close
    # fences admission before the effect lane has drained.
    assert manager.close(0.01) is False
    assert len(close_calls) == 1
    controller.map_release.set()
    effect_thread.join(1.0)
    assert not effect_thread.is_alive()
    assert manager.close(1.0) is True
    assert len(close_calls) == 2
    assert effects
    try:
        manager.handle("service.list", {})
    except RuntimeError as error:
        assert str(error) == "service manager is closed"
    else:
        raise AssertionError("closed service manager accepted work")


def test_controller_call_and_effect_request_repr_hide_private_args() -> None:
    from mobe.kernel import EffectRequest

    address = "tcPrivateAddressCanaryForRepr"
    call = ControllerCall(object(), "map_service", ("subapi", address))

    assert address not in repr(call)
    assert address not in repr(EffectRequest("operation", 1, call))


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("service.list", {}),
        ("service.guide", {"name": "subapi"}),
        ("service.connect", {"name": "subapi"}),
    ],
)
def test_catalog_io_never_inverts_manager_lock_with_reconcile(
    actor_host, tmp_path, method: str, params: dict[str, str]
) -> None:
    manager = _manager(tmp_path, FakeController(), FakeStatePort(), actor_host=actor_host)
    catalog_lock = _BoundedLock()
    manager._catalog_lock = catalog_lock  # noqa: SLF001 - exact lock-order seam
    catalog_read_entered = threading.Event()
    release_catalog_read = threading.Event()
    original_read = manager._io.read_catalog  # noqa: SLF001
    calls = 0

    def interleaved_read(registry, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            catalog_read_entered.set()
            assert release_catalog_read.wait(1.0)
        return original_read(registry, timeout)

    manager._io.read_catalog = interleaved_read  # type: ignore[method-assign]  # noqa: SLF001
    errors: list[BaseException] = []

    def run(call) -> None:
        try:
            call()
        except BaseException as error:
            errors.append(error)

    reconcile = threading.Thread(target=lambda: run(manager.reconcile))
    ipc = threading.Thread(target=lambda: run(lambda: manager.handle(method, params)))
    try:
        reconcile.start()
        assert catalog_read_entered.wait(1.0)
        ipc.start()
        assert catalog_lock.contended.wait(1.0)
        release_catalog_read.set()
        reconcile.join(1.0)
        ipc.join(1.0)
        assert not reconcile.is_alive()
        assert not ipc.is_alive()
        assert errors == []
    finally:
        release_catalog_read.set()
        reconcile.join(1.0)
        ipc.join(1.0)
        manager.close(1.0)


def test_close_returns_false_within_deadline_when_manager_lock_is_held(actor_host, tmp_path) -> None:
    manager = _manager(tmp_path, FakeController(), FakeStatePort(), actor_host=actor_host)
    held = threading.Event()
    release = threading.Event()

    def hold_manager_lock() -> None:
        with manager._lock:  # noqa: SLF001 - close deadline regression seam
            held.set()
            release.wait(2.0)

    holder = threading.Thread(target=hold_manager_lock)
    holder.start()
    try:
        assert held.wait(1.0)
        started = time.monotonic()
        assert manager.close(0.05) is False
        assert time.monotonic() - started < 0.25
    finally:
        release.set()
        holder.join(1.0)
        assert not holder.is_alive()
        manager.close(1.0)


def test_close_fences_admission_before_blocked_reconcile_drains(actor_host, tmp_path) -> None:
    controller = FakeController()
    controller.block_map = True
    state = FakeStatePort()
    state.set_service_connection("subapi", 18080)
    manager = _manager(tmp_path, controller, state, actor_host=actor_host)
    reconcile_errors: list[BaseException] = []
    admission_errors: list[BaseException] = []

    def run_reconcile() -> None:
        try:
            manager.reconcile()
        except BaseException as error:
            reconcile_errors.append(error)

    def run_admission() -> None:
        try:
            manager.handle("service.list", {})
        except BaseException as error:
            admission_errors.append(error)

    reconcile = threading.Thread(target=run_reconcile)
    admission = threading.Thread(target=run_admission)
    reconcile.start()
    assert controller.map_entered.wait(1.0)
    assert manager.close(0.05) is False
    admission.start()
    admission.join(0.2)
    admission_refused_without_lock = not admission.is_alive()

    controller.map_release.set()
    reconcile.join(1.0)
    admission.join(1.0)
    assert not reconcile.is_alive()
    assert not admission.is_alive()
    assert admission_refused_without_lock
    assert len(admission_errors) == 1
    assert isinstance(admission_errors[0], RuntimeError)
    assert str(admission_errors[0]) == "service manager is closed"
    assert reconcile_errors == []
    assert manager.close(1.0) is True


@pytest.fixture
def registry_access(actor_host, tmp_path, monkeypatch):
    state = FakeStatePort()
    manager = _manager(tmp_path, FakeController(), state, actor_host=actor_host)
    write_access(manager.access_path, space_id="space-services")
    source = [replace(CATALOG_ENTRY_PAYLOAD, name="pinned")]

    def read(registry):
        if not source:
            raise invalid_registry()
        return tuple(source)

    def guide():
        return manager.handle("service.guide", {"name": "pinned"})

    monkeypatch.setattr(CatalogRegistry, "_read_orgfs", read)
    try:
        yield manager, state, source, guide
    finally:
        assert manager.close(2.0)


def _pause_registry(state, monkeypatch, *, fail=False):
    entered = threading.Event()
    release = threading.Event()
    store = state.set_service_registry

    def paused(cache):
        entered.set()
        assert release.wait(5.0)
        if fail:
            raise OSError("catalog storage unavailable")
        return store(cache)

    monkeypatch.setattr(state, "set_service_registry", paused)
    return entered, release


def _observe_ack(manager, monkeypatch):
    settled = threading.Event()
    acknowledge = manager._persistence.acknowledge

    def observed(request):
        result = acknowledge(request)
        if result:
            settled.set()
        return result

    monkeypatch.setattr(manager._persistence, "acknowledge", observed)
    return settled


@pytest.mark.parametrize("finish_during_load", [False, True])
def test_registry_refresh_cannot_lose_a_successful_write(
    registry_access, monkeypatch, finish_during_load
):
    manager, state, source, guide = registry_access
    entered, release = _pause_registry(state, monkeypatch)
    settled = _observe_ack(manager, monkeypatch)
    load = state.load

    def old_snapshot():
        result = load()
        if finish_during_load and threading.current_thread() is threading.main_thread():
            release.set()
            assert settled.wait(2.0)
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        write = pool.submit(guide)
        try:
            assert entered.wait(2.0)
            monkeypatch.setattr(state, "load", old_snapshot)
            with manager._persistence_lock:
                manager._pending_reload = ("earlier-timeout", 1)
            with manager._lock:
                manager._refresh_desired_if_dirty()
        finally:
            release.set()
        assert write.result(timeout=2.0)["source"] == "orgfs"
    stored = load().service_registry
    assert stored is not None and len(stored.entries) == 1
    source.clear()
    assert manager.handle("service.list", {})["registry"]["source"] == "cache"
    assert guide()["entry"]["name"] == "pinned"
    assert manager._cached_registry == stored
    assert len(state.calls) == 1


@pytest.mark.parametrize("late", [False, True])
def test_registry_failed_write_never_becomes_a_fallback(registry_access, monkeypatch, late):
    manager, state, source, guide = registry_access
    first = guide()["entry"]
    source[0] = replace(source[0], local_port=19090)
    entered, release = _pause_registry(state, monkeypatch, fail=True)
    settled = _observe_ack(manager, monkeypatch)
    if late:
        monkeypatch.setattr(manager_module, "SERVICE_CONTROL_TIMEOUT_SECONDS", 0.8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        write = pool.submit(manager.handle, "service.connect", {"name": "pinned"})
        try:
            assert entered.wait(2.0)
            source.clear()
            during = guide()
            if not late:
                release.set()
            error = "remains unsettled" if late else "persistence failed"
            with pytest.raises(ServiceConnectError, match=error):
                write.result(timeout=2.0)
        finally:
            release.set()
    assert settled.wait(2.0)
    if late:
        with manager._persistence_lock:
            assert manager._pending_reload is not None
        reload = Mock(wraps=state.load)
        monkeypatch.setattr(state, "load", reload)
        manager.reconcile()
        reload.assert_called_once_with()
        with manager._persistence_lock:
            assert manager._pending_reload is None
    assert during["source"] == "cache" and during["entry"] == first
    assert guide()["entry"] == first
    assert manager._cached_registry == state.load().service_registry
    assert len(state.calls) == 1


def test_registry_late_success_is_available_before_reconcile(registry_access, monkeypatch):
    manager, state, source, guide = registry_access
    entered, release = _pause_registry(state, monkeypatch)
    settled = _observe_ack(manager, monkeypatch)
    monkeypatch.setattr(manager_module, "SERVICE_CONTROL_TIMEOUT_SECONDS", 0.3)
    try:
        with pytest.raises(ServiceConnectError, match="remains unsettled"):
            manager.handle("service.connect", {"name": "pinned"})
        assert entered.wait(1.0)
    finally:
        release.set()
    assert settled.wait(2.0)
    source.clear()
    assert manager.handle("service.list", {})["registry"]["source"] == "cache"
    assert guide()["entry"]["name"] == "pinned"
    assert manager._cached_registry == state.load().service_registry
    assert len(state.calls) == 1


def test_registry_earlier_read_cannot_overwrite_a_newer_commit(registry_access, monkeypatch):
    manager, state, source, guide = registry_access
    entered = threading.Event()
    release = threading.Event()
    serial = manager._persist_call_lock

    class PauseFirst:
        def __enter__(self):
            if not entered.is_set():
                entered.set()
                assert release.wait(5.0)
            return serial.__enter__()

        def __exit__(self, *args):
            return serial.__exit__(*args)

    monkeypatch.setattr(manager, "_persist_call_lock", PauseFirst())
    with ThreadPoolExecutor(max_workers=1) as pool:
        earlier = pool.submit(guide)
        try:
            assert entered.wait(2.0)
            source[0] = replace(source[0], local_port=19090)
            assert guide()["entry"]["localPort"] == 19090
        finally:
            release.set()
        assert earlier.result(timeout=2.0)["entry"]["localPort"] == 18080
    source.clear()
    assert guide()["entry"]["localPort"] == 19090
    assert state.load().service_registry == manager._cached_registry
    assert len(state.calls) == 1


def test_registry_return_to_previous_contents_while_write_is_late(registry_access, monkeypatch):
    manager, state, source, guide = registry_access
    original = source[0]
    first = guide()["entry"]
    source[0] = replace(original, local_port=19090)
    entered, release = _pause_registry(state, monkeypatch)
    monkeypatch.setattr(manager_module, "SERVICE_CONTROL_TIMEOUT_SECONDS", 0.3)
    submit = manager._persistence.submit

    def next_write(request):
        result = submit(request)
        release.set()
        return result

    try:
        with pytest.raises(ServiceConnectError, match="remains unsettled"):
            manager.handle("service.connect", {"name": "pinned"})
        assert entered.wait(1.0)
        monkeypatch.setattr(manager_module, "SERVICE_CONTROL_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(manager._persistence, "submit", next_write)
        source[0] = original
        assert guide()["entry"] == first
        assert release.is_set()
    finally:
        release.set()
    source.clear()
    manager.reconcile()
    assert guide()["entry"] == first
    assert manager._cached_registry == state.load().service_registry
    assert len(state.calls) == 3
