"""What a close leaves behind when one of its steps fails, or when a registration still waits (#2981)."""

import pytest

from mobe.core.app.application.messaging import orgfs_bridge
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


def test_a_runtime_that_failed_to_close_is_closed_by_the_second_pass(short_state_root, monkeypatch):
    app = _app(short_state_root)
    node = app._require_orgfs_runtime()
    close, attempts = node.close, []

    def fail_once():
        attempts.append(None)
        if len(attempts) == 1:
            raise TimeoutError("injected: the first close did not drain")
        close()

    monkeypatch.setattr(node, "close", fail_once)
    app._shutdown_completed_steps = set()
    try:
        with pytest.raises(TimeoutError, match="injected"):
            app._close()
        assert app._close(final=True) == ()
        assert len(attempts) == 2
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
    finally:
        close()
        for other in built[1:]:
            other.close()


def test_a_step_that_times_out_does_not_keep_the_later_ones_open(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    node.facade.create_space("kept")
    close_effects, calls = node.facade.close_effects, []

    def time_out_once(*args, **kwargs):
        calls.append(None)
        return False if len(calls) == 1 else close_effects(*args, **kwargs)

    monkeypatch.setattr(node.facade, "close_effects", time_out_once)
    with pytest.raises(TimeoutError, match="post-commit effects did not drain"):
        node.close()
    assert calls == [None]
    assert node.blobs._closed
    assert node.stores.snapshot() == ()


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
