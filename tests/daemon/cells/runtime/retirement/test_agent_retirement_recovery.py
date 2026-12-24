"""Adversarial changes between a stable read and conditional publication."""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.retirement.test_retirement import (
    missing,
    path,
    read,
    remove,
)
from tests.daemon.cells.runtime.retirement.test_retirement import world as world


def test_multiple_spaces_one_offline_no_false_conflict(world, monkeypatch):
    w = world
    extra = [
        w.fs.create_space(org_space_name("group-" + name)).space_id
        for name in ("one", "two")
    ]
    for _ in range(2):
        w.rt.run_once()
    original = w.fs.listdir

    def offline(sid, *args, **kw):
        if sid == extra[0]:
            raise StorageError("offline")
        return original(sid, *args, **kw)

    w.reg.destroy("worker", cleanup_reason="destroyed")
    with monkeypatch.context() as m:
        m.setattr(w.fs, "listdir", offline)
        w.rt.run_once()
        assert read(w.fs, w.sid, w.a).retired and read(w.fs, extra[1], w.a).retired
        assert not read(w.fs, extra[0], w.a).retired
    w.rt.run_once()
    assert read(w.fs, extra[0], w.a).retired
    assert "cell.holder_conflict" not in w.log.names()


@pytest.mark.parametrize("reason", ["destroyed", "moved"])
def test_device_changes_in_conditional_write(world, monkeypatch, reason):
    w = world
    remove(w.reg, w.a, reason)
    original = w.fs.write_text
    old = read(w.fs, w.sid, w.a)
    successor = replace(old, params={"agent.device": "new"})
    attempts = []

    def race(sid, ref, text, **kw):
        assert not w.rt._lock._is_owned() and not w.reg._db.in_transaction
        attempts.append(kw["expect_version"])
        original(sid, ref, encode(successor), **kw)
        return original(sid, ref, text, **kw)

    monkeypatch.setattr(w.fs, "write_text", race)
    for _ in range(3):
        w.rt.run_once()
    assert len(attempts) == 1 and read(w.fs, w.sid, w.a) == successor
    assert w.log.names().count("cell.cleanup_deferred") == 1


@pytest.mark.parametrize("reason", ["destroyed", "moved", None, "rollback", "rotate"])
def test_storage_runs_outside_lock_and_transaction(world, monkeypatch, reason):
    w = world
    calls = []
    for name in dir(type(w.fs)):
        call = getattr(w.fs, name)
        if name.startswith("_") or not callable(call):
            continue

        def recorded(*args, _call=call, **kwargs):
            calls.append(w.rt._lock._is_owned() or w.reg._db.in_transaction)
            return _call(*args, **kwargs)

        monkeypatch.setattr(w.fs, name, recorded)
    remove(w.reg, w.a, reason)
    assert calls == []
    w.rt.run_once()
    assert calls and not any(calls)
    monkeypatch.undo()
    w.sync()
    if reason == "destroyed":
        assert read(w.member, w.sid, w.a).retired
    else:
        missing(w.member, w.sid, path(w.a))


def test_reregister_after_listing_before_retirement(world, monkeypatch):
    w = world
    w.reg.destroy("worker", cleanup_reason="destroyed")
    original = w.rt._mirror.write
    calls = []

    def restore(*args, **options):
        calls.append(True)
        w.reg.save(w.a)
        return original(*args, **options)

    monkeypatch.setattr(w.rt._mirror, "write", restore)
    w.rt.run_once()
    assert calls and not read(w.fs, w.sid, w.a).retired


def test_withdrawn_document_stays_absent_after_repair(world):
    w = world
    w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    assert read(w.fs, w.sid, w.a).retired
    w.fs.remove(w.sid, path(w.a), expect_version=w.fs.stat(w.sid, path(w.a)).version)
    for _ in range(3):
        w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))
    assert w.rt.lookup(w.a.cell_id).retired


def test_missing_cleanup_documents_share_the_space_listing(world, monkeypatch):
    w = world
    original = w.fs.listdir
    requests = []

    def counted(*args, **kwargs):
        requests.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(w.fs, "listdir", counted)

    def measure(n):
        for _ in range(n):
            w.reg.create("temporary")
            w.reg.destroy("temporary", cleanup_reason="destroyed")
        w.rt.run_once()
        requests.clear()
        w.rt.run_once()
        return len(requests)

    assert measure(1) == measure(8)
