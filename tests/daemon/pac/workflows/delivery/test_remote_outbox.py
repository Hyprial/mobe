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
def held(tmp_path, actor_host):
    mesh = Mesh()
    clocks = [HeldTimers(actor_host), HeldTimers(actor_host)]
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


def test_the_real_timer_is_armed_again_after_an_authority_restart(tmp_path, actor_host, monkeypatch):
    """The engine drops timers of the crashed generation; only a new one finds this row."""

    monkeypatch.setattr(outbox_module, "_FALLBACK_SECONDS", 0.2)
    mesh = Mesh()
    pair = [application(tmp_path, name, mesh, actor_host) for name in ("origin", "executor")]
    app = pair[1]
    try:
        _graph, grant = dispatch((*pair, mesh))
        handle = app.remote._state_handle
        for _crash in range(3):
            generation = handle.snapshot().generation
            handle.tell(object())
            eventually(lambda: handle.snapshot().generation > generation)
        time.sleep(0.5)
        write_elsewhere(app, grant)
        eventually(lambda: returned(app, grant))
    finally:
        for each in pair:
            each.remote.close()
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
    eventually(lambda: len(attempts) == 1 + flush)
    assert app.clock.left() == 1.0
    for expected in (2, 3, 4):
        app.clock.advance(1)
        assert len(attempts) == expected + flush
    monkeypatch.setattr(app.remote.wire, "call", online)
    app.clock.advance(1)
    assert returned(app, grant)
    assert app.clock.left() == 30.0
    assert counted(app) == []


def test_an_authority_restart_scans_and_arms_the_timer_again(held):
    _origin, app, _mesh = held
    _graph, grant = dispatch(held)
    settle(app)
    write_elsewhere(app, grant)
    generation = app.remote._state_handle.snapshot().generation
    app.remote._state_handle.tell(object())
    eventually(lambda: returned(app, grant))
    settle(app)
    eventually(lambda: app.remote._state_handle.snapshot().generation > generation)
    app.clock.advance(60)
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


def test_a_restart_with_a_full_mailbox_still_scans(held, monkeypatch):
    """The scan request of the new generation is refused, so its first turn must make it."""

    _origin, app, _mesh = held
    settle(app)
    scans, outbox = count_scans(app, monkeypatch), app.remote.outbox
    monkeypatch.setattr(outbox, "_cell", type("Full", (), {
        "handle": outbox._cell.handle, "tell": lambda self, _command: None,
    })())
    outbox.restarted()
    assert scans == []
    app.remote._state_handle.tell(outbox_module.OutboxScanDue(-1))
    eventually(lambda: scans == [0.0])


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
                yield str(path.relative_to(root)), path.read_bytes()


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
