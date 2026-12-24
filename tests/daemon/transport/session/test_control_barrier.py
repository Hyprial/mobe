"""Registration and reconfigure beside running sends and queries (#2144), with a fake native session.

The waits of the authority (5 s for running traffic, 1 s after the seal) are
shortened where a test has to sit through them; their real values are pinned
once in ``test_the_waits_are_five_seconds_and_one_second``.
"""

from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport import session_actor as session
from mobe.core.edge.adapters.transport.transport import session_recovery
from mobe.core.edge.adapters.transport.transport.api import TransportSample
from tests.daemon.transport.session.support import WAIT, publish, query, release_all

REPLACED = "session was replaced"
OVERLAPPED = "being replaced during the query"


@pytest.fixture
def short_waits(monkeypatch):
    monkeypatch.setattr(session_recovery, "SETTLE_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(session_recovery, "SEAL_SECONDS", 0.1, raising=False)


def hold_query(rig, key="held", samples=()):
    """Hold the native ``get`` of one key; every other query is answered at once."""

    gate = rig.gate()
    original = rig.native.get

    def get(requested, **kwargs):
        if requested == key:
            gate.hold()
            return list(samples)
        return original(requested, **kwargs)

    rig.native.get = get
    return gate


def held(all_replies=False):
    return session.Query("held", None, 0.1, all_replies)


def refreshes(rig, monkeypatch):
    seen = []
    original = rig.owner._operate

    def operate(effect):
        if isinstance(effect.command.payload, session.RefreshCallbacks):
            seen.append(effect)
        return original(effect)

    monkeypatch.setattr(rig.owner, "_operate", operate)
    return seen


def test_the_waits_are_five_seconds_and_one_second():
    assert (session_recovery.SETTLE_SECONDS, session_recovery.SEAL_SECONDS) == (5.0, 1.0)


def test_registration_retirement_and_hooks_finish_while_a_query_runs(rig):
    owner = rig.open(timeout=1)
    gate = hold_query(rig)
    waiting = rig.admit(held())
    gate.wait()
    registration = owner.subscribe("sample", lambda _sample: None)
    remove = owner.on_rebuild(lambda: None)
    owner.put("other", b"body")
    assert owner.get("free") == []
    remove()
    registration.close()
    assert not waiting[1].ready.is_set()
    assert rig.native.subscriptions == ["sample"]
    assert rig.native.sent == [("other", b"body")]
    assert owner.projection().registrations == 0
    gate.release.set()
    rig.wait(waiting)


def test_an_unanswered_query_delays_a_reconfigure_only_until_both_waits_end(rig, short_waits):
    owner = rig.open()
    gate = hold_query(rig, samples=[TransportSample("held", b"late")])
    waiting = rig.admit(held())
    gate.wait()
    rebuild = rig.admit(session.Reconfigure(("new",)))
    rig.wait(rebuild, 2)
    assert rig.native.reconfigured == [("new",)]
    assert not waiting[1].ready.is_set()
    gate.release.set()
    with pytest.raises(TimeoutError, match=REPLACED):
        rig.wait(waiting)
    owner.put("after", b"body")
    assert rig.native.sent == [("after", b"body")]


def test_traffic_accepted_after_a_reconfigure_runs_while_it_waits(rig):
    owner = rig.open()
    gate = hold_query(rig)
    waiting = rig.admit(held())
    gate.wait()
    rebuild = rig.admit(session.Reconfigure(("new",)))
    rig.wait(rig.admit(session.Publish("later", b"body")), 1)
    rig.wait(rig.admit(query(0)), 1)
    assert not rebuild[1].ready.is_set()
    assert rig.native.reconfigured == []
    gate.release.set()
    rig.wait_all([waiting, rebuild])
    assert rig.native.sent == [("later", b"body")]
    assert owner.projection().pending == 0


def test_a_queued_query_is_answered_by_the_new_session(rig, short_waits):
    rig.open()
    gates = [rig.gate() for _ in range(4)]

    def get(key, **_kwargs):
        index = int(key[6:])
        if index < 4:
            gates[index].hold()
        return [TransportSample(key, str(len(rig.native.reconfigured)).encode())]

    rig.native.get = get
    pairs = rig.fill(query, 5)
    for gate in gates:
        gate.wait()
    rig.wait(rig.admit(session.Reconfigure(("new",))), 2)
    release_all(gates)
    for pair in pairs[:4]:
        with pytest.raises(TimeoutError, match=REPLACED):
            rig.wait(pair)
    assert [sample.payload for sample in rig.wait(pairs[4]).samples] == [b"1"]


@pytest.mark.parametrize("failure", ["endpoints", "drain"])
def test_a_failure_before_the_replacement_changes_nothing(rig, monkeypatch, failure):
    owner = rig.open()
    completed = []
    owner.subscribe("sample", lambda _sample: None)
    owner.on_rebuild_complete(lambda: completed.append(True))
    seen = refreshes(rig, monkeypatch)
    error = ValueError("bad endpoint") if failure == "endpoints" else TimeoutError("handlers still run")

    def fail(*_args):
        raise error

    monkeypatch.setattr(
        rig.native, "validate_endpoints" if failure == "endpoints" else "drain_queries", fail, raising=False,
    )
    before = owner.projection()
    with pytest.raises(type(error)) as caught:
        owner.reconfigure_connect(("bad",))
    assert caught.value is error
    owner.put("after", b"body")
    owner._cell.ask(session.RecoverCallbacks(), timeout=WAIT)
    assert owner.projection() == before
    assert rig.native.subscriptions == ["sample"]
    assert rig.native.reconfigured == [] and seen == [] and completed == []
    assert rig.timers.started == []
    assert rig.native.drains == ([] if failure == "endpoints" else ["resume"])
    monkeypatch.undo()
    owner.reconfigure_connect(("good",))
    assert completed == [True]
    assert owner.projection().generation == before.generation + 1


def test_a_failure_after_the_replacement_still_schedules_a_refresh(rig):
    owner = rig.open()
    before = owner.projection().generation

    def fail(_endpoints):
        raise OSError("no session could be opened")

    rig.native.reconfigure_connect = fail
    with pytest.raises(OSError, match="no session"):
        owner.reconfigure_connect(("new",))
    assert owner.projection().generation == before + 1
    assert not owner.projection().callbacks_complete
    assert rig.timers.started == [("callback-history", 1.0)]


@pytest.mark.parametrize("name", ["validate_endpoints", "drain_queries", "resume_queries"])
def test_a_native_without_the_barrier_methods_fails_before_any_change(rig, name):
    owner = rig.open()
    setattr(rig.native, name, None)
    before = owner.projection()
    with pytest.raises(TypeError, match=name):
        owner.reconfigure_connect(("new",))
    assert owner.projection() == before
    assert rig.native.drains == [] and rig.native.reconfigured == []
    owner.put("after", b"body")


@pytest.mark.parametrize(
    ("samples", "all_replies", "timed_out"),
    [((), False, True), ((b"one",), False, False), ((b"one",), True, True)],
    ids=["empty", "one-reply", "all-replies"],
)
def test_a_query_that_overlaps_a_failed_drain(rig, short_waits, samples, all_replies, timed_out):
    owner = rig.open()
    gate = hold_query(rig, samples=[TransportSample("held", item) for item in samples])
    waiting = rig.admit(held(all_replies))
    gate.wait()

    def drain():
        gate.release.set()
        assert waiting[1].ready.wait(WAIT)
        raise TimeoutError("handlers still run")

    rig.native.drain_queries = drain
    with pytest.raises(TimeoutError, match="handlers still run"):
        owner.reconfigure_connect(("new",))
    if timed_out:
        with pytest.raises(TimeoutError, match=OVERLAPPED):
            rig.wait(waiting)
    else:
        assert [sample.payload for sample in rig.wait(waiting).samples] == list(samples)


def test_an_invalid_endpoint_leaves_a_running_query_its_whole_answer(rig, short_waits):
    owner = rig.open()
    gate = hold_query(rig, samples=[TransportSample("held", b"one"), TransportSample("held", b"two")])
    waiting = rig.admit(held(all_replies=True))
    gate.wait()

    def refuse(_endpoints):
        raise ValueError("bad endpoint")

    rig.native.validate_endpoints = refuse
    with pytest.raises(ValueError, match="bad endpoint"):
        owner.reconfigure_connect(("bad",))
    gate.release.set()
    assert [sample.payload for sample in rig.wait(waiting).samples] == [b"one", b"two"]


def test_an_empty_result_beside_no_replacement_stays_an_empty_list(rig):
    owner = rig.open()
    assert owner.get("nobody", all_replies=True) == []
    owner.reconfigure_connect(("new",))
    assert owner.get("nobody", all_replies=True) == []


@pytest.mark.parametrize("native_fails", [False, True], ids=["replaced", "failed-open"])
@pytest.mark.parametrize("kind", ["partial", "liveliness", "send"])
def test_every_kind_of_cut_operation_times_out(rig, short_waits, kind, native_fails):
    owner = rig.open()
    gate = hold_query(rig, samples=[TransportSample("held", b"part")])
    if kind == "liveliness":
        rig.native.get_liveliness = lambda _key, *, timeout: gate.hold() or [TransportSample("held", b"")]
        payload = session.Query("held", None, WAIT, False, True)
    elif kind == "send":
        rig.native.put = lambda _key, _payload: gate.hold()
        payload = session.Publish("held", b"body")
    else:
        payload = held(all_replies=True)
    waiting = rig.admit(payload)
    gate.wait()

    def reconfigure(_endpoints):
        if native_fails:
            raise OSError("both opens failed")

    rig.native.reconfigure_connect = reconfigure
    rebuild = rig.admit(session.Reconfigure(("new",)))
    if native_fails:
        with pytest.raises(OSError, match="both opens failed"):
            rig.wait(rebuild, 2)
    else:
        rig.wait(rebuild, 2)
    gate.release.set()
    with pytest.raises(TimeoutError, match=REPLACED):
        rig.wait(waiting)
    assert owner._pending_by_category["send"] == owner._pending_by_category["query"] == 0


def test_two_reconfigures_under_steady_traffic_each_wait_on_their_own(rig, short_waits):
    owner = rig.open()
    gates = {name: rig.gate() for name in ("first", "second")}
    replaced = Event()

    def get(key, **_kwargs):
        if key in gates:
            gates[key].hold()
        return []

    def reconfigure(endpoints):
        rig.native.reconfigured.append(endpoints)
        replaced.set()

    rig.native.get, rig.native.reconfigure_connect = get, reconfigure
    first_query = rig.admit(session.Query("first", None, 0.1, False))
    gates["first"].wait()
    first = rig.admit(session.Reconfigure(("one",)))
    second_query = rig.admit(session.Query("second", None, 0.1, False))
    gates["second"].wait()
    second = rig.admit(session.Reconfigure(("two",)))
    traffic = [rig.admit(publish(index)) for index in range(50)]
    rig.wait(first, 2)
    assert replaced.is_set() and rig.native.reconfigured[0] == ("one",)
    rig.wait(second, 2)
    assert rig.native.reconfigured == [("one",), ("two",)]
    release_all(gates.values())
    for pair in (first_query, second_query):
        with pytest.raises(TimeoutError, match=REPLACED):
            rig.wait(pair)
    rig.wait_all(traffic)
    assert len(rig.native.sent) == 50
    assert owner.projection().pending == 0


@pytest.mark.parametrize("site", ["drain", "seal"])
def test_close_during_a_reconfigure_is_accepted_and_settles_everything(rig, site):
    owner = rig.open()
    gate = rig.gate()
    if site == "drain":
        rig.native.drain_queries = gate.hold
    else:
        rig.native.reconfigure_connect = lambda _endpoints: gate.hold()
    rebuild = rig.admit(session.Reconfigure(("new",)))
    gate.wait()
    beside = rig.admit(publish(0))
    done = rig.call(owner.close, WAIT)
    if site == "drain":
        rig.wait(beside, 1)
    assert not done.done() and rig.native.closes == 0
    gate.release.set()
    rig.wait_all([rebuild, beside])
    done.result(WAIT)
    assert rig.native.closes == 1
    assert owner.projection().pending == 0
    for lane in (owner._data, owner._send, owner._control):
        assert lane.snapshot().outstanding == 0 and lane.stopped()


def test_a_bounded_put_is_not_sent_after_a_longer_seal(rig):
    owner = rig.open()
    gate = rig.gate()
    rig.native.reconfigure_connect = lambda _endpoints: gate.hold()
    rebuild = rig.admit(session.Reconfigure(("new",)))
    gate.wait()
    waiting = rig.admit(session.Publish("unbounded", b"body"))
    with pytest.raises(TimeoutError):
        owner.put("bounded", b"body", timeout=0.2)
    assert rig.native.sent == []
    gate.release.set()
    rig.wait_all([rebuild, waiting])
    owner.put("after", b"body")
    assert rig.native.sent == [("unbounded", b"body"), ("after", b"body")]


@pytest.mark.parametrize("native_fails", [False, True], ids=["replaced", "failed-open"])
def test_an_error_while_resuming_queries_releases_the_traffic(rig, native_fails):
    owner = rig.open()

    def resume():
        raise OSError("resume failed")

    def reconfigure(_endpoints):
        if native_fails:
            raise RuntimeError("open failed")

    rig.native.resume_queries, rig.native.reconfigure_connect = resume, reconfigure
    with pytest.raises(RuntimeError if native_fails else OSError) as caught:
        owner.reconfigure_connect(("new",))
    if native_fails:
        assert str(caught.value) == "open failed"
        assert any("resume failed" in note for note in caught.value.__notes__)
    owner.put("after", b"body", timeout=1)
    assert owner.get("free") == []
    owner.close(WAIT)
    assert rig.native.closes == 1


@pytest.mark.parametrize("approved", [0, 1], ids=["before-the-first", "between-two"])
def test_no_answer_is_approved_after_retirement_returned(rig, approved):
    owner = rig.open()
    native = {}

    def declare(_key, handler):
        native["handler"] = handler
        return SimpleNamespace(close=lambda: None)

    rig.native.declare_query_handler = declare
    answers = iter([("key", b"one"), ("key", b"two")])
    registration = owner.declare_query_handler("key", lambda _selector, _payload: answers)
    replies = native["handler"]("key", None)
    for _ in range(approved):
        assert next(replies) == ("key", b"one")
    registration.close()
    assert list(replies) == []


def test_single_answer_is_dropped_when_its_handler_was_retired_meanwhile(rig):
    owner = rig.open()
    native = {}
    gate = rig.gate()

    def declare(_key, handler):
        native["handler"] = handler
        return SimpleNamespace(close=lambda: None)

    def answer(_selector):
        gate.hold()
        return b"late"

    rig.native.declare_queryable = declare
    registration = owner.declare_queryable("key", answer)
    reply = rig.call(native["handler"], "key")
    gate.wait()
    registration.close()
    gate.release.set()
    assert reply.result(WAIT) is None
