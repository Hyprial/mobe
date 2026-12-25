"""What a close leaves behind when one of its steps fails, or when a registration still waits (#2981)."""

from types import SimpleNamespace
import time

import pytest

from mobe.core.app.application.messaging import orgfs_bridge
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.storage import blob_authority
from tests.daemon.application.transport.resilience.support import (
    _app,
    _close_application_domains as _close_application_domains,
    short_state_root as short_state_root,
)
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import inventory
from tests.daemon.orgfs.runtime_state.support import reclaim_until


@pytest.fixture
def waiting(tmp_path, runtime, monkeypatch):
    """A runtime with two new spaces whose registration was refused so far and is accepted from now on."""
    home = tmp_path / "home"
    node = runtime(home)
    reclaim_until(node, lambda: node._known_spaces._write is None, attempt=node._register_spaces)
    call, refusing = node.blobs._call, [True]

    def refuse_for_now(operation):
        if refusing[0] and isinstance(operation, blob_authority._RegisterKnownSpaces):
            return None
        return call(operation)

    monkeypatch.setattr(node.blobs, "_call", refuse_for_now)
    spaces = [node.facade.create_space(name).space_id for name in ("first", "second")]
    node._register_spaces(*spaces)
    assert node._known_spaces.pending == set(spaces)
    assert inventory(home) == set()
    refusing[0] = False
    return home, node, spaces


def failing_once(operation, failure):
    """``operation`` whose first call fails: it returns False or raises the given error."""
    calls = []

    def call(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) > 1:
            return operation(*args, **kwargs)
        if failure is False:
            return False
        raise failure

    return call, calls


def test_a_runtime_that_failed_to_close_is_closed_by_the_second_pass(short_state_root, monkeypatch):
    app = _app(short_state_root)
    node = app._require_orgfs_runtime()
    close = node.close
    close_effects, calls = failing_once(node.facade.close_effects, False)
    monkeypatch.setattr(node.facade, "close_effects", close_effects)
    app._shutdown_completed_steps = set()
    try:
        with pytest.raises(TimeoutError, match="post-commit effects did not drain"):
            app._close()
        assert app._close(final=True) == ()
        assert len(calls) == 2
        assert node._closed
        assert app._orgfs_runtime is None
    finally:
        app._shutdown_completed_steps = None
        close()


def test_a_late_caller_does_not_open_a_second_runtime_during_the_close(short_state_root, monkeypatch):
    app = _app(short_state_root)
    built, original = [], orgfs_bridge.OrgFsRuntime

    def counted(*args, **kwargs):
        made = original(*args, **kwargs)
        built.append(made)
        return made

    monkeypatch.setattr(orgfs_bridge, "OrgFsRuntime", counted)
    node = app._require_orgfs_runtime()
    close, late_calls = node.close, []

    def close_with_a_late_caller():
        late_calls.append(None)
        try:
            app._require_orgfs_runtime()
        except Exception:
            pass
        close()

    monkeypatch.setattr(node, "close", close_with_a_late_caller)
    try:
        app._close()
        assert late_calls == [None]
        assert built == [node]
        with pytest.raises(OrgFsError, match="unavailable"):
            app._require_orgfs_runtime()
        assert built == [node]
    finally:
        close()
        for other in built[1:]:
            other.close()


def test_a_step_that_times_out_does_not_keep_the_later_ones_open(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    node.facade.create_space("kept")
    close_effects, calls = failing_once(node.facade.close_effects, False)
    monkeypatch.setattr(node.facade, "close_effects", close_effects)
    with pytest.raises(TimeoutError, match="post-commit effects did not drain"):
        node.close()
    assert len(calls) == 1
    assert node.blobs._closed
    assert node.stores.snapshot() == ()


def test_the_second_close_handles_only_the_store_that_was_left(tmp_path, runtime, monkeypatch):
    """An earlier step fails too, so the error of the store is not the one that is raised.

    The document layer closes every store as well, so the stores given up by the runtime are compared, not the calls.
    """
    node = runtime(tmp_path / "home")
    stuck_id, other_id = (node.facade.create_space(name).space_id for name in ("stuck", "other"))
    stuck, other = node.stores.get(stuck_id), node.stores.get(other_id)
    close_effects, _calls = failing_once(node.facade.close_effects, False)
    stuck_close, stuck_calls = failing_once(stuck.close, OSError("injected"))
    detach, given_up = node.stores.detach, []

    def record_detach(space_id, **kwargs):
        given_up.append(space_id)
        return detach(space_id, **kwargs)

    monkeypatch.setattr(node.facade, "close_effects", close_effects)
    monkeypatch.setattr(stuck, "close", stuck_close)
    monkeypatch.setattr(node.stores, "detach", record_detach)
    with pytest.raises(TimeoutError, match="post-commit effects did not drain"):
        node.close()
    assert len(stuck_calls) == 1
    assert other._closed and not stuck._closed
    assert given_up == [other_id]
    assert node.stores.snapshot() == (stuck,)
    assert not node._closed
    node.close()
    assert given_up == [other_id, stuck_id]
    assert stuck._closed
    assert node.stores.snapshot() == ()
    assert node._closed


def test_the_waits_after_a_failure_share_one_second(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    node.facade.create_space("kept")
    limits, passes = [], [1]

    def watched(name, operation, fails):
        def call(timeout):
            limits.append((passes[0], name, timeout))
            if passes[0] > 2:
                return operation(timeout=timeout)
            time.sleep(min(timeout, 0.4))
            return not fails

        return call

    monkeypatch.setattr(node, "_close_lifecycle", watched("lifecycle", node._close_lifecycle, True))
    monkeypatch.setattr(node.facade, "close_effects", watched("effects", node.facade.close_effects, False))
    monkeypatch.setattr(node.blobs, "close", watched("blobs", node.blobs.close, False))
    monkeypatch.setattr(node, "_actor_hosts", SimpleNamespace(
        shutdown=watched("hosts", lambda timeout, hosts=node._actor_hosts: hosts.shutdown(timeout), False),
    ))
    for _ in range(2):
        with pytest.raises(TimeoutError, match="directory lifecycle did not drain"):
            node.close()
        passes[0] += 1
    given = {(number, name): limit for number, name, limit in limits}
    assert given[1, "lifecycle"] == 5.0
    assert given[1, "effects"] <= 1.0
    assert given[1, "blobs"] <= 0.6
    assert given[1, "hosts"] <= 0.2
    assert given[2, "lifecycle"] <= 1.0
    assert given[2, "effects"] <= 0.6
    assert given[2, "blobs"] <= 0.2
    assert given[2, "hosts"] == 0.0


def test_a_registration_that_raises_does_not_keep_the_contents_open(waiting, monkeypatch):
    _home, node, _spaces = waiting
    logged = []

    def broken(*_args, **_kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(node, "logger", lambda _level, event, **_fields: logged.append(event))
    monkeypatch.setattr(node._known_spaces, "flush", broken)
    node.close()
    assert node.blobs._closed
    assert node._closed
    assert "orgfs.space.registration-unfinished" in logged


def test_a_waiting_registration_is_written_by_the_close(waiting):
    home, node, spaces = waiting
    node.close()
    assert inventory(home) == set(spaces)


def test_the_close_does_not_register_a_space_that_is_being_removed(waiting):
    home, node, spaces = waiting
    with node._resource_lock:
        node._purging_spaces.add(spaces[0])
    node.close()
    assert spaces[0] not in inventory(home)
