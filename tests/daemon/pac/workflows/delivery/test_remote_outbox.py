"""Remote outcomes return when they are written; the 30 second scan is a fallback (#1657).

The test owns the clock, so nothing here depends on elapsed time unless a test
uses the real host on purpose.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest

import mobe.core.domain.messaging.dispatch.remote.outbox as outbox_module
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.domain.messaging.dispatch.remote.expansion import expansion_outcome_fields
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.identity import PacError
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import (
    Mesh, application, dispatch, params,
)

_WATCHDOG_SECONDS = 30.0
_EVENT = "fallback_scan.rows_found"


def eventually(predicate):
    deadline = time.monotonic() + _WATCHDOG_SECONDS
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


class HeldTimers:
    """A host whose timers fire only when the test moves the clock."""

    def __init__(self, host):
        self.host, self.cells, self.armed = host, {}, {}
        self.count, self.now = 0, 0.0

    def spawn(self, spec):
        cell = self.host.spawn(spec)
        self.cells[cell.handle.actor_id] = cell
        return cell

    def effect_lane(self, **options):
        return self.host.effect_lane(**options)

    def timers(self):
        return self

    def send_after(self, handle, delay, command):
        self.count += 1
        self.armed[str(self.count)] = self.now + delay, handle.actor_id, command
        return str(self.count)

    def cancel_after(self, timer):
        return self.armed.pop(timer, None) is not None

    def left(self):
        """Seconds to the only armed timer, once no scan is running."""

        eventually(lambda: len(self.armed) == 1)
        return next(iter(self.armed.values()))[0] - self.now

    def advance(self, seconds):
        """Move the clock, waiting for each scan it causes to arm the next timer."""

        end = self.now + seconds
        while self.left() <= end - self.now:
            before = self.count
            self.now, actor, command = self.armed.pop(next(iter(self.armed)))
            self.cells[actor].tell(command)
            eventually(lambda: self.count > before and len(self.armed) == 1)
        self.now = end


@pytest.fixture
def held(tmp_path, actor_host, monkeypatch):
    mesh = Mesh()
    clocks = [HeldTimers(actor_host), HeldTimers(actor_host)]
    monkeypatch.setattr(outbox_module, "monotonic", lambda: clocks[1].now, raising=False)
    apps = [application(tmp_path, name, mesh, clock)
            for name, clock in zip(("origin", "executor"), clocks, strict=True)]
    logs = []
    apps[1]._log = lambda *args, **fields: logs.append((args, fields))
    apps[1].clock, apps[1].logs = clocks[1], logs
    yield apps[0], apps[1], mesh
    for app in apps:
        app.remote.close()
        app._workflow_service.close()


@pytest.fixture(params=[False, True], ids=["store", "graph-authority"])
def writer(request, held):
    remote = held[1].remote
    if not request.param:
        yield
        return
    owner = PacGraphAuthority(
        remote.database, NullSender(), actor_host_fallback=standalone_actor_host_registry
    )
    remote.graph_authority = owner
    yield
    eventually(lambda: len(held[1].clock.armed) == 1)
    remote.graph_authority = None
    assert owner.close()


def row(app, request_id):
    store = PacGraphStore(app.remote.database, read_only=True)
    try:
        found = store._db.execute(
            "SELECT * FROM remote_workflow_outbox WHERE request_id=?", (request_id,)
        ).fetchone()
        return found and dict(found)
    finally:
        store.close()


def returned(app, grant):
    result = (row(app, grant["requestId"]) or {}).get("result_json")
    return result is not None and json.loads(result)["returnState"] == "accepted"


def write_elsewhere(app, grant):
    """Write a row the way another process would, without telling the service."""

    db = sqlite3.connect(app.remote.database, timeout=10)
    try:
        with db:
            db.execute(
                "INSERT INTO remote_workflow_outbox(request_id,action,reason_ref) VALUES (?,?,?)",
                (grant["requestId"], "fail", "evidence:elsewhere"),
            )
    finally:
        db.close()


def counted(app):
    return [fields for args, fields in app.logs if args[2] == _EVENT]


def settle(app):
    app.clock.left()


def dispatch_two(held):
    """Two parallel requests of one graph; completing one leaves the other current."""

    dispatch(held, nodes=[
        {"id": name, "owner": "agent:test:executor:borrowed", "task": name, "timeout": "5m"}
        for name in ("first", "second")
    ])
    app = held[1]
    eventually(lambda: len(app._pac_notification_io.messages) == 2)
    return [app.remote._lookup(message_id=each) for each in list(app._pac_notification_io.messages)]


def refuse_calls(app, monkeypatch, code, *, only=None, seconds=0):
    """Fail outcome calls the way a peer does, and list the request of each one."""

    call, calls = app.remote.wire.call, []

    def refused(actor, method, payload):
        request_id = payload["grant"]["requestId"]
        calls.append(request_id)
        if only not in (None, request_id):
            return call(actor, method, payload)
        app.clock.now += seconds
        raise PacError(code, "refused")

    monkeypatch.setattr(app.remote.wire, "call", refused)
    return calls


def count_scans(app, monkeypatch):
    scans, original = [], app.remote.outbox._pending_rows
    monkeypatch.setattr(
        app.remote.outbox, "_pending_rows", lambda: scans.append(app.clock.now) or original()
    )
    return scans


@pytest.mark.usefixtures("writer")
@pytest.mark.parametrize("path", ["enqueue", "pruned"])
def test_a_daemon_write_returns_without_the_clock_moving(held, path):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    if path == "enqueue":
        assert app.remote._enqueue(grant, "fail", "evidence:one", flush=False)["returnState"] == "pending"
    else:
        assert app.remote.request_pruned(grant["messageId"], grant["owner"])
    eventually(lambda: returned(app, grant))
    app.clock.advance(60)
    assert counted(app) == []


@pytest.mark.parametrize("path", ["enqueue", "pruned"])
def test_a_write_that_commits_after_answering_pending_returns_within_a_second(held, path):
    """An overloaded graph authority answers pending first and commits later."""

    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    owner = PacGraphAuthority(
        app.remote.database, NullSender(), call_timeout=0.2,
        actor_host_fallback=standalone_actor_host_registry,
    )
    app.remote.graph_authority = owner
    busy = sqlite3.connect(app.remote.database, isolation_level=None)
    try:
        busy.execute("BEGIN IMMEDIATE")
        with pytest.raises(PacError) as raised:
            if path == "enqueue":
                app.remote._enqueue(grant, "fail", "evidence:late", flush=False)
            else:
                app.remote.request_pruned(grant["messageId"], grant["owner"])
        assert raised.value.code == "PAC_GRAPH_PENDING"
        app.clock.advance(3)
        assert row(app, grant["requestId"]) is None
        owner._call_timeout = _WATCHDOG_SECONDS
        busy.execute("ROLLBACK")
        eventually(lambda: row(app, grant["requestId"]) is not None)
        app.clock.advance(1)
        assert returned(app, grant)
        app.clock.advance(36)
        assert app.clock.left() == 20.0
        assert counted(app) == []
    finally:
        busy.close()
        settle(app)
        app.remote.graph_authority = None
        assert owner.close()


@pytest.mark.usefixtures("writer")
def test_a_certain_refusal_keeps_the_thirty_second_period(held):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
    eventually(lambda: returned(app, grant))
    with pytest.raises(PacError) as raised:
        app.remote._enqueue(grant, "fail", "evidence:other", flush=False)
    assert raised.value.code == "WORKFLOW_OUTCOME_CONFLICT"
    assert app.clock.left() == 30.0


def test_a_row_written_elsewhere_returns_with_the_next_scan_and_is_logged_once(held):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    write_elsewhere(app, grant)
    assert row(app, grant["requestId"])["attempted_at"] == 0
    app.clock.advance(29)
    assert not returned(app, grant)
    app.clock.advance(1)
    assert returned(app, grant)
    app.clock.advance(60)
    assert [entry for entry in app.logs if entry[0][2] == _EVENT] == [
        (("info", "pac", _EVENT), {"loop": "pac-remote-outcomes", "rows": 1, "total": 1})
    ]


def test_the_real_timer_returns_a_row_written_elsewhere(tmp_path, actor_host, monkeypatch):
    monkeypatch.setattr(outbox_module, "_FALLBACK_SECONDS", 0.2)
    mesh = Mesh()
    pair = [application(tmp_path, name, mesh, actor_host) for name in ("origin", "executor")]
    try:
        _graph, grant = dispatch((*pair, mesh))
        write_elsewhere(pair[1], grant)
        eventually(lambda: returned(pair[1], grant))
    finally:
        for app in pair:
            app.remote.close()
            app._workflow_service.close()


def test_a_waiting_row_is_retried_while_the_authority_is_quarantined(tmp_path, actor_host, monkeypatch):
    mesh = Mesh()
    pair = [application(tmp_path, name, mesh, actor_host) for name in ("origin", "executor")]
    app = pair[1]
    online, attempts = app.remote.wire.call, []

    def offline(*_args, **_kwargs):
        attempts.append(1)
        raise PacError("WORKFLOW_REMOTE_UNAVAILABLE", "offline")

    try:
        _graph, grant = dispatch((*pair, mesh))
        monkeypatch.setattr(app.remote.wire, "call", offline)
        app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
        handle = app.remote._state_handle

        def quarantined():
            handle.tell(object())
            return handle.snapshot().state.value == "quarantined"

        eventually(quarantined)
        seen = len(attempts)
        eventually(lambda: len(attempts) >= seen + 2)
        monkeypatch.setattr(app.remote.wire, "call", online)
        eventually(lambda: returned(app, grant))
    finally:
        for each in pair:
            each.remote.close_registrations()
            each.remote.shutdown(5.0)
            each._workflow_service.close()


@pytest.mark.parametrize("flush", [False, True], ids=["queued", "inline"])
def test_an_offline_peer_is_retried_each_second_and_never_counted(held, monkeypatch, flush):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    online, attempts = app.remote.wire.call, []

    def offline(*_args, **_kwargs):
        attempts.append(1)
        raise PacError("WORKFLOW_REMOTE_UNAVAILABLE", "offline")

    monkeypatch.setattr(app.remote.wire, "call", offline)
    assert app.remote._enqueue(grant, "fail", "evidence:one", flush=flush)["returnState"] == "pending"
    eventually(lambda: len(attempts) == 1)
    assert app.clock.left() == 1.0
    for expected in (2, 3, 4):
        app.clock.advance(1)
        assert len(attempts) == expected
    monkeypatch.setattr(app.remote.wire, "call", online)
    app.clock.advance(1)
    assert returned(app, grant)
    assert app.clock.left() == 30.0
    assert counted(app) == []


@pytest.mark.usefixtures("writer")
def test_refused_writes_neither_send_nor_move_the_retry(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    calls = refuse_calls(app, monkeypatch, "PAC_GRAPH_OVERLOADED")
    app.remote._enqueue(grant, "fail", "evidence:one")
    app.clock.advance(0.25)
    assert (len(calls), app.clock.left()) == (1, 0.75)
    scans = count_scans(app, monkeypatch)
    for index in range(10):
        with pytest.raises(PacError) as raised:
            app.remote._enqueue(grant, "fail", f"evidence:other-{index}", flush=False)
        assert raised.value.code == "WORKFLOW_OUTCOME_CONFLICT"
        assert app.clock.left() == 0.75
    assert (len(calls), scans) == (1, [])
    app.clock.advance(0.75)
    assert len(calls) == 2


def test_a_new_row_does_not_resend_a_waiting_one_early(held, monkeypatch):
    _origin, app, _mesh = held
    waiting, new = dispatch_two(held)
    settle(app)
    old = waiting["requestId"]
    calls = refuse_calls(app, monkeypatch, "PAC_GRAPH_OVERLOADED", only=old)
    app.remote._enqueue(waiting, "complete", "evidence:old", flush=False)
    eventually(lambda: calls == [old])
    app.clock.advance(0.25)
    app.remote._enqueue(new, "complete", "evidence:new", flush=False)
    eventually(lambda: returned(app, new))
    assert app.clock.left() == 0.75
    assert calls == [old, new["requestId"]]
    app.clock.advance(0.75)
    assert calls == [old, new["requestId"], old]


@pytest.mark.parametrize("flush", [False, True], ids=["queued", "inline"])
def test_the_retry_waits_one_second_after_a_slow_attempt_ends(held, monkeypatch, flush):
    """A peer that times out takes seconds, so the start of an attempt is no measure."""

    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    calls = refuse_calls(app, monkeypatch, "WORKFLOW_REMOTE_UNAVAILABLE", seconds=4)
    app.remote._enqueue(grant, "fail", "evidence:one", flush=flush)
    eventually(lambda: len(calls) == 1)
    assert app.clock.left() == 1.0
    app.remote.outbox.rows_written()
    assert app.clock.left() == 1.0
    assert (len(calls), app.clock.now) == (1, 4.0)


@pytest.mark.usefixtures("writer")
def test_a_corrected_expansion_counts_as_never_attempted(held):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    for reason in ("evidence:first", "evidence:corrected"):
        fields = expansion_outcome_fields(json.dumps({"text": reason}), attempt_no=0)
        app.remote._write_outcome(grant["requestId"], "complete", reason, None, fields)
        found = row(app, grant["requestId"])
        assert (found["reason_ref"], found["attempted_at"]) == (reason, 0)
        rejected = {"returnState": "rejected", "error": {"code": "PAC_EXPANSION_INVALID"}}
        db = sqlite3.connect(app.remote.database, timeout=10)
        with db:
            db.execute(
                "UPDATE remote_workflow_outbox SET attempted_at=5,result_json=?",
                (json.dumps(rejected),),
            )
        db.close()


def test_an_inline_return_does_not_hide_a_later_missed_row(held):
    _origin, app, _mesh = held
    inline, elsewhere = dispatch_two(held)
    settle(app)
    assert app.remote._enqueue(inline, "complete", "evidence:one")["returnState"] == "accepted"
    write_elsewhere(app, elsewhere)
    app.clock.advance(30)
    assert returned(app, elsewhere)
    assert [entry["rows"] for entry in counted(app)] == [1]


def test_a_lost_announcement_is_logged(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    monkeypatch.setattr(app.remote.outbox, "rows_written", lambda: None)
    app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
    app.clock.advance(30)
    assert returned(app, grant)
    assert [entry["rows"] for entry in counted(app)] == [1]


def test_a_row_left_by_a_scan_that_stops_its_thread_is_not_a_missed_write(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    original, stops = app.remote.outbox._pending_rows, [SystemExit("stopped")]

    def rows():
        if stops:
            raise stops.pop()
        return original()

    monkeypatch.setattr(app.remote.outbox, "_pending_rows", rows)
    app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
    eventually(lambda: not stops)
    assert app.clock.left() == 1.0
    app.clock.advance(1)
    assert returned(app, grant)
    assert counted(app) == []


def test_an_empty_outbox_scans_once_at_start_and_then_every_thirty_seconds(
    tmp_path, actor_host, monkeypatch
):
    clock, scans, waits = HeldTimers(actor_host), [], []
    pending, condition_wait = outbox_module.RemoteOutbox._pending_rows, threading.Condition.wait

    def rows(self):
        scans.append(clock.now)
        return pending(self)

    def wait(self, timeout=None):
        if threading.current_thread().name.startswith("pac-remote-outcomes"):
            waits.append(timeout)
        return condition_wait(self, timeout)

    monkeypatch.setattr(outbox_module.RemoteOutbox, "_pending_rows", rows)
    monkeypatch.setattr(threading.Condition, "wait", wait)
    app = application(tmp_path, "origin", Mesh(), clock)
    try:
        assert clock.left() == 30.0
        clock.advance(10)
        assert scans == [0.0]
        clock.advance(50)
        assert scans == [0.0, 30.0, 60.0]
        assert set(waits) <= {None}
    finally:
        app.remote.close()
        app._workflow_service.close()


def test_writes_during_a_scan_cause_exactly_one_more(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    outbox = app.remote.outbox
    scans, entered, release, original = [], threading.Event(), threading.Event(), outbox._pending_rows

    def held_rows():
        scans.append(1)
        rows = original()
        entered.set()
        assert release.wait(_WATCHDOG_SECONDS)
        return rows

    monkeypatch.setattr(outbox, "_pending_rows", held_rows)
    outbox.rows_written()
    assert entered.wait(_WATCHDOG_SECONDS)
    try:
        app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
        for _ in range(3):
            outbox.rows_written()
    finally:
        release.set()
    eventually(lambda: returned(app, grant))
    settle(app)
    assert len(scans) == 2


def test_a_row_left_by_a_failed_scan_is_not_a_missed_write(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    original = app.remote.outbox._pending_rows

    def unreadable():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(app.remote.outbox, "_pending_rows", unreadable)
    app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
    eventually(lambda: [args[2] for args, _ in app.logs] == ["workflow.remote_returns_deferred"])
    monkeypatch.setattr(app.remote.outbox, "_pending_rows", original)
    assert app.clock.left() == 1.0
    app.clock.advance(1)
    assert returned(app, grant)
    assert counted(app) == []


def test_a_row_whose_inline_return_is_running_is_not_a_missed_write(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    entered, release = threading.Event(), threading.Event()
    original = app.remote._flush_once

    def slow(request_id):
        entered.set()
        assert release.wait(_WATCHDOG_SECONDS)
        return original(request_id)

    monkeypatch.setattr(app.remote, "_flush_once", slow)
    results = []
    caller = threading.Thread(target=lambda: results.append(
        app.remote.forward("workflow.fail", params(grant), grant["owner"])
    ))
    caller.start()
    try:
        assert entered.wait(_WATCHDOG_SECONDS)
        app.clock.advance(31)
        assert counted(app) == []
    finally:
        release.set()
        caller.join(_WATCHDOG_SECONDS)
    assert results[0]["returnState"] == "accepted"


def test_a_full_page_of_new_rows_continues_without_the_clock(held, monkeypatch):
    _origin, app, _mesh = held
    settle(app)
    waiting = [(f"request-{index}", 0) for index in range(70)]
    monkeypatch.setattr(app.remote.outbox, "_pending_rows", lambda: waiting[:32])

    def flush(request_id):
        waiting.remove((request_id, 0))
        return {"returnState": "accepted"}

    monkeypatch.setattr(app.remote.outbox, "_flush", flush)
    app.remote.outbox.rows_written()
    eventually(lambda: not waiting)
    settle(app)
    assert counted(app) == []


def test_a_full_page_of_old_rows_is_followed_after_one_second(held, monkeypatch):
    _origin, app, _mesh = held
    settle(app)
    monkeypatch.setattr(
        app.remote.outbox, "_pending_rows", lambda: [(f"request-{index}", 5) for index in range(32)]
    )
    monkeypatch.setattr(app.remote.outbox, "_flush", lambda _request: {"returnState": "accepted"})
    app.clock.advance(30)
    assert app.clock.left() == 1.0


def test_close_is_bounded_while_a_return_is_in_flight(held, monkeypatch):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    entered, release = threading.Event(), threading.Event()

    def stuck(*_args, **_kwargs):
        entered.set()
        assert release.wait(_WATCHDOG_SECONDS)
        raise PacError("WORKFLOW_REMOTE_UNAVAILABLE", "closed")

    monkeypatch.setattr(app.remote.wire, "call", stuck)
    before = sum(t.name.startswith("pac-remote-outcomes") for t in threading.enumerate())
    app.remote._enqueue(grant, "fail", "evidence:one", flush=False)
    try:
        assert entered.wait(_WATCHDOG_SECONDS)
        app.remote.close_registrations()
        started = time.monotonic()
        assert not app.remote.shutdown(0.2)
        assert time.monotonic() - started < 3.0
    finally:
        release.set()
    assert app.remote.shutdown(_WATCHDOG_SECONDS)
    after = sum(t.name.startswith("pac-remote-outcomes") for t in threading.enumerate())
    assert (before, after) == (2, 1)
    assert app.clock.armed == {}


_READERS = {
    "src/mobe/core/domain/cells/kinds/agent/state/worker_state.py",
    "src/mobe/core/domain/messaging/dispatch/remote/outbox.py",
    "src/mobe/core/domain/pac/storage/store.py",
}
_SCHEMA = {
    "src/mobe/core/domain/pac/storage/migrations/expansion.py",
    "src/mobe/core/domain/pac/storage/migrations/upgrades.py",
}
_WRITERS = {
    "src/mobe/core/domain/messaging/dispatch/remote/__init__.py",
    "src/mobe/core/domain/messaging/dispatch/remote/expansion.py",
    "src/mobe/core/domain/pac/graphs/authority/generation.py",
}


def _shipped_sources():
    root = Path(__file__).parents[5]
    for top in ("src", "sidecar", "crates", "clients"):
        for path in (root / top).rglob("*"):
            if path.is_file() and not {"node_modules", "target", "__pycache__"} & set(path.parts):
                yield path.relative_to(root).as_posix(), path.read_bytes()


def test_every_outbox_writer_is_inside_the_daemon():
    """Allows the 30 second period: no other process writes a row the service must return.

    Any code has to name the table to write to it, however it builds its SQL. The
    writers run only in the two owners below, and only the daemon builds those.
    """

    named, built, helped = set(), set(), set()
    for name, content in _shipped_sources():
        if b"remote_workflow_outbox" in content:
            named.add(name)
        if re.search(rb"\b(RemoteWorkflow|PacGraphAuthority)\(", content):
            built.add(name)
        if b"enqueue_outcome_row" in content:
            helped.add(name)
    assert named == _READERS | _SCHEMA | _WRITERS
    assert built == {"src/mobe/core/app/application/wiring/services.py"}
    remote = "src/mobe/core/domain/messaging/dispatch/remote"
    assert helped == {f"{remote}/__init__.py", f"{remote}/expansion.py"}
    root = Path(__file__).parents[5]
    changes_rows = re.compile(
        r"\b(INSERT|UPDATE|DELETE|REPLACE)\b(?![^\"]*\bON\b)[^\"]*remote_workflow_outbox"
    )
    for name in _READERS | _SCHEMA:
        assert not changes_rows.search((root / name).read_text(encoding="utf-8")), name
