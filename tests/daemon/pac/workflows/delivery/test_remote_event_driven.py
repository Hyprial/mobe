"""Remote workflow effects park while idle and close within their limit (#1657)."""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.error.pac import PacError
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import (
    Mesh, application, dispatch, pair as pair, params,
)

_WATCHDOG_SECONDS = 30.0
_EFFECTS = "pac-remote-effect"


def eventually(predicate):
    deadline = time.monotonic() + _WATCHDOG_SECONDS
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def threads(prefix):
    return [t for t in threading.enumerate() if t.name.startswith(prefix)]


@pytest.fixture
def timeouts(monkeypatch):
    """Timeout of every condition wait, by thread name."""

    seen = {}
    original = threading.Condition.wait

    def wait(self, timeout=None):
        seen.setdefault(threading.current_thread().name, []).append(timeout)
        return original(self, timeout)

    monkeypatch.setattr(threading.Condition, "wait", wait)
    return seen


@pytest.fixture
def writer(pair):
    """The origin's effects need the graph authority; only then do they leave the turn."""

    origin = pair[0].remote
    owner = PacGraphAuthority(
        origin.database, NullSender(), actor_host_fallback=standalone_actor_host_registry
    )
    origin.graph_authority = owner
    yield owner
    origin.graph_authority = None
    assert owner.close()


def test_idle_effect_workers_wait_without_a_timeout(tmp_path, actor_host, timeouts):
    app = application(tmp_path, "origin", Mesh(), actor_host)
    try:
        eventually(lambda: sum(name.startswith(_EFFECTS) for name in timeouts) == 2)
        observed = {t for name, waits in timeouts.items() if name.startswith(_EFFECTS) for t in waits}
        assert observed == {None}
    finally:
        app.remote.close()
        app._workflow_service.close()


@pytest.mark.usefixtures("writer")
def test_a_finished_effect_leaves_its_worker_parked(pair, timeouts):
    _graph, grant = dispatch(pair)
    pair[1].remote.forward("workflow.complete", params(grant), grant["owner"])
    eventually(lambda: pair[0].remote.state_stats()["effectQueued"] == 0)
    workers = [t.name for t in threads(_EFFECTS)]
    eventually(lambda: all(timeouts.get(name, [None])[-1] is None for name in workers))


@pytest.mark.usefixtures("writer")
def test_an_effect_error_reaches_the_caller_with_its_code(pair, monkeypatch):
    origin = pair[0].remote
    _graph, grant = dispatch(pair)

    def refuse(*_args, **_kwargs):
        raise PacError("WORKFLOW_REQUEST_STALE", "refused in the effect", {"field": "grant"})

    monkeypatch.setattr(origin, "_handle_direct", refuse)
    with pytest.raises(PacError) as error:
        origin.handle("outcome", {"grant": grant, "action": "complete", "reasonRef": "x"})
    assert (error.value.code, error.value.data) == ("WORKFLOW_REQUEST_STALE", {"field": "grant"})


@pytest.mark.usefixtures("writer")
def test_an_effect_that_stops_its_thread_answers_and_leaves_the_worker(pair, monkeypatch):
    origin = pair[0].remote
    _graph, grant = dispatch(pair)

    def stop(*_args, **_kwargs):
        raise SystemExit("effect stopped")

    monkeypatch.setattr(origin, "_handle_direct", stop)
    before = len(threads(_EFFECTS))
    with pytest.raises(PacError) as error:
        origin.handle("outcome", {"grant": grant, "action": "complete", "reasonRef": "x"})
    assert error.value.code == "WORKFLOW_REMOTE_UNAVAILABLE"
    assert "remains pending" not in str(error.value)
    assert len(threads(_EFFECTS)) == before


@pytest.mark.usefixtures("writer")
def test_close_is_bounded_and_answers_effects_that_never_ran(pair, monkeypatch):
    origin = pair[0].remote
    _graph, grant = dispatch(pair)
    others = len(threads(_EFFECTS)) - 2
    release, running, ran, answers = threading.Event(), threading.Semaphore(0), [], []

    def held(method, _data):
        ran.append(method)
        running.release()
        assert release.wait(_WATCHDOG_SECONDS)
        return {"ok": True}

    def call():
        try:
            answers.append(origin.handle(
                "outcome", {"grant": grant, "action": "complete", "reasonRef": "x"}
            ))
        except PacError as error:
            answers.append(str(error))

    monkeypatch.setattr(origin, "_handle_direct", held)
    callers = [threading.Thread(target=call) for _ in range(3)]
    for caller in callers:
        caller.start()
    try:
        assert running.acquire(timeout=_WATCHDOG_SECONDS)
        assert running.acquire(timeout=_WATCHDOG_SECONDS)
        eventually(lambda: origin.state_stats()["effectQueued"] == 3)
        origin.close_registrations()
        started = time.monotonic()
        assert not origin.shutdown(0.2)
        assert time.monotonic() - started < 3.0
    finally:
        release.set()
    for caller in callers:
        caller.join(_WATCHDOG_SECONDS)
    assert ran == ["outcome", "outcome"]
    assert sorted(map(str, answers)) == ["remote workflow is closing", "{'ok': True}", "{'ok': True}"]
    assert origin.shutdown(_WATCHDOG_SECONDS)
    assert len(threads(_EFFECTS)) == others


@pytest.mark.usefixtures("writer")
def test_a_queued_effect_waits_for_a_worker_while_the_service_closes(pair, monkeypatch):
    """With both workers busy, the caller keeps its own limit of four seconds."""

    origin = pair[0].remote
    _graph, grant = dispatch(pair)
    release, running, ran, answers = threading.Event(), threading.Semaphore(0), [], []

    def held(method, _data):
        ran.append(method)
        running.release()
        assert release.wait(_WATCHDOG_SECONDS)

    def call():
        with pytest.raises(PacError) as error:
            origin.handle("outcome", {"grant": grant, "action": "complete", "reasonRef": "x"})
        answers.append(str(error.value))

    monkeypatch.setattr(origin, "_handle_direct", held)
    callers = [threading.Thread(target=call) for _ in range(3)]
    try:
        for caller in callers[:2]:
            caller.start()
            assert running.acquire(timeout=_WATCHDOG_SECONDS)
        started = time.monotonic()
        callers[2].start()
        eventually(lambda: origin.state_stats()["effectQueued"] == 3)
        origin.close_registrations()
        assert not origin.shutdown(0.05)
        callers[2].join(_WATCHDOG_SECONDS)
        assert 3.5 < time.monotonic() - started < 10
        for caller in callers[:2]:
            caller.join(_WATCHDOG_SECONDS)
        assert len(answers) == 3
    finally:
        release.set()
    for caller in callers:
        caller.join(_WATCHDOG_SECONDS)
    assert answers == ["remote state operation remains pending"] * 3
    assert origin.shutdown(_WATCHDOG_SECONDS)
    assert ran == ["outcome", "outcome"]
    assert origin.state_stats()["effectQueued"] == 0


@pytest.mark.usefixtures("writer")
def test_an_effect_that_outlives_its_authority_still_frees_its_worker(pair, monkeypatch):
    origin = pair[0].remote
    _graph, grant = dispatch(pair)
    entered, release = threading.Event(), threading.Event()

    def held(_method, _data):
        entered.set()
        assert release.wait(_WATCHDOG_SECONDS)

    monkeypatch.setattr(origin, "_handle_direct", held)
    monkeypatch.setattr(origin, "_complete_remote_state", lambda _completion: None)
    caller = threading.Thread(target=lambda: pytest.raises(
        PacError, origin.handle, "outcome", {"grant": grant, "action": "complete", "reasonRef": "x"}
    ))
    caller.start()
    assert entered.wait(_WATCHDOG_SECONDS)
    assert origin._state_handle.stop(_WATCHDOG_SECONDS)
    release.set()
    eventually(lambda: origin.state_stats()["effectQueued"] == 0)
    caller.join(_WATCHDOG_SECONDS)
