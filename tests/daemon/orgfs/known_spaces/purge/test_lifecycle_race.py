"""A checkout or join request that meets a running purge of the same space."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.runtime_state.support import reclaim_until


def saved_checkouts(home):
    path = home / "orgfs" / "checkouts.json"
    return json.loads(path.read_text(encoding="utf-8"))["spaces"] if path.exists() else []


@pytest.mark.parametrize("operation", ["checkout", "join"])
def test_a_request_that_passed_the_first_check_is_refused(tmp_path, runtime, monkeypatch, operation):
    """The request is held after its first look at the mark, the purge after it has waited for requests.

    An offline join of an open space never becomes a request, so its shortcut is switched off here.
    """
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("purge-target").space_id
    prepare, wait = node._ensure_lifecycle_authority, node._wait_for_space_lifecycle
    asked, ask, waited, finish = Event(), Event(), Event(), Event()
    executed = []

    def hold_request():
        authority = prepare()
        asked.set()
        assert ask.wait(10)
        return authority

    def hold_purge(*args, **kwargs):
        wait(*args, **kwargs)
        waited.set()
        assert finish.wait(10)

    monkeypatch.setattr(node, "_join_shortcut", lambda _space_id: None)
    monkeypatch.setattr(node, "_checkout_sync", lambda *args: executed.append(args))
    monkeypatch.setattr(node, "_join_sync", lambda *args: executed.append(args))
    monkeypatch.setattr(node, "_ensure_lifecycle_authority", hold_request)
    monkeypatch.setattr(node, "_wait_for_space_lifecycle", hold_purge)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            request = pool.submit(node.checkout, sid, True) if operation == "checkout" else pool.submit(node.join, sid)
            assert asked.wait(5)
            purge = pool.submit(node.purge_space, sid)
            assert waited.wait(5)
            ask.set()
            error = request.exception(timeout=10)
        finally:
            ask.set()
            finish.set()
        assert executed == []
        assert purge.result(timeout=10)["purged"]
    assert isinstance(error, OrgFsError)
    assert (error.code, error.details["spaceId"]) == ("unknown-space", sid)
    assert sid not in node._checkouts and sid not in saved_checkouts(home)
    assert not (home / "orgfs" / "spaces" / sid).exists()


def test_a_purge_waits_for_a_checkout_that_came_first(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("purge-target").space_id
    execute = node._checkout_sync
    running, proceed = Event(), Event()

    def hold(*args):
        running.set()
        assert proceed.wait(10)
        return execute(*args)

    monkeypatch.setattr(node, "_checkout_sync", hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            request = pool.submit(node.checkout, sid, True)
            assert running.wait(5)
            purge = pool.submit(node.purge_space, sid)
            reclaim_until(node, lambda: sid in node._purging_spaces, attempt=lambda: None)
            assert not purge.done()
        finally:
            proceed.set()
        assert request.result(timeout=10)["enabled"] is True
        assert purge.result(timeout=10)["purged"]
    assert sid not in node._checkouts and sid not in saved_checkouts(home)
    assert not (home / "orgfs" / "spaces" / sid).exists()


def test_a_request_that_runs_after_the_purge_creates_nothing(tmp_path, runtime, monkeypatch):
    """The mark is already gone here; the missing space must stop the queued request."""
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("purge-target").space_id
    ask = node._ask_lifecycle
    queued, proceed = Event(), Event()

    def hold(operation, **kwargs):
        queued.set()
        assert proceed.wait(10)
        return ask(operation, **kwargs)

    monkeypatch.setattr(node, "_ask_lifecycle", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            request = pool.submit(node.checkout, sid, True)
            assert queued.wait(5)
            assert node.purge_space(sid)["purged"]
            with node._resource_lock:
                node._purging_spaces.discard(sid)
        finally:
            proceed.set()
        with pytest.raises(OrgFsError):
            request.result(timeout=10)
    assert sid not in node._checkouts and sid not in saved_checkouts(home)
    assert not (home / "orgfs" / "spaces" / sid).exists()
