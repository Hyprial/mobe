"""A pass shares directory reads, but not between flush, missing checks or passes."""

from collections import Counter
from dataclasses import replace
from itertools import islice, product
from string import ascii_lowercase
from time import perf_counter
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.app.composition.cells.wiring import _RegistryHolder
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.kinds.org.interface import OrgAgentExclusionStore
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.runtime import CellCache, CellRuntime
from mobe.core.domain.cells.runtime.layout import cell_path
from tests.daemon.cells.runtime.cell_runtime_support import Log, identity_for, org_fs
from tests.daemon.cells.runtime.holder.test_rows import SPEC


class CountingStorage:
    def __init__(self, fs):
        self.fs = fs
        self.calls = Counter()

    def __getattr__(self, name):
        value = getattr(self.fs, name)
        if not callable(value):
            return value

        def counted(*args, **kwargs):
            self.calls[name] += 1
            return value(*args, **kwargs)

        return counted


def _measure(tmp_path, count, excluded=False):
    storage, sid = org_fs()

    def holder(_aid):
        return True

    holder.excluded_spaces = lambda aid: frozenset({sid}) if excluded else frozenset()
    fs = CountingStorage(storage)
    log = Log()
    rt = CellRuntime(
        fs=fs,
        spaces=CellSpaces(fs),
        cache=CellCache(tmp_path / str(count)),
        identity=identity_for(fs.author),
        documents=CellDocuments(fs, fs.author),
        agent_holder=holder,
        logger=log,
    )
    try:
        for i in range(count):
            rt.ensure(replace(SPEC, binding=CellBinding.subject(f"a.worker{i:04d}")))
        fs.calls.clear()
        rt.run_once()
        assert not rt.dirty() and fs.calls["write_text"] == (0 if excluded else count)
        first = fs.calls.copy()
        rt.run_once()
        fs.calls.clear()
        rt.run_once()
        assert not rt.dirty() and "cell.pass_failed" not in log.names()
        assert fs.calls["listdir"] and fs.calls["spaces"] and not fs.calls["write_text"]
        idle = fs.calls.copy()
        fs.calls.clear()

        def unavailable():
            fs.calls["spaces"] += 1
            raise OSError("spaces unavailable")

        fs.spaces = unavailable
        rt.run_once()
        assert (
            fs.calls["spaces"]
            and not rt.dirty()
            and "cell.pass_failed" not in log.names()
        )
        return first, idle, fs.calls.copy()
    finally:
        rt.close()


@pytest.mark.parametrize("excluded", [False, True])
def test_pass_lists_each_space_independently_of_agent_count(tmp_path, excluded):
    first_small, idle_small, unavailable_small = _measure(tmp_path, 2, excluded)
    first_large, idle_large, unavailable_large = _measure(tmp_path, 12, excluded)
    assert idle_small == idle_large
    assert unavailable_small == unavailable_large
    for method in ("listdir", "spaces"):
        assert first_small[method] == first_large[method]


@pytest.mark.parametrize("failed_listing", [None, "scan", "requeue"])
def test_missing_check_uses_only_this_pass_after_flush(
    tmp_path, monkeypatch, failed_listing
):
    fs, space = org_fs()
    cache = CellCache(tmp_path / "cache")
    rt = CellRuntime(
        fs=fs,
        spaces=CellSpaces(fs),
        cache=cache,
        identity=identity_for(fs.author),
        agent_holder=lambda _: True,
    )
    try:
        cells = [
            rt.ensure(replace(SPEC, binding=CellBinding.subject(f"a.worker{i:04d}")))
            for i in range(2)
        ]
        rt.run_once()
        assert not rt.dirty()
        before = [cache.copies(c.cell_id) for c in cells]
        for cell in cells:
            fs.remove(space, cell_path("agent", cell.cell_id, fs.author))
        listing = fs.listdir
        failed = []
        requeue = rt._requeue_missing_copies

        def fail_once(sid, parent):
            if not failed:
                failed.append(parent)
                raise OSError("transient listing failure")
            return listing(sid, parent)

        def fail_during_requeue():
            with monkeypatch.context() as patch:
                patch.setattr(fs, "listdir", fail_once)
                requeue()

        if failed_listing:
            with monkeypatch.context() as patch:
                if failed_listing == "scan":
                    patch.setattr(fs, "listdir", fail_once)
                else:
                    patch.setattr(rt, "_requeue_missing_copies", fail_during_requeue)
                rt.run_once()
            assert failed and not rt.dirty()
            assert [cache.copies(c.cell_id) for c in cells] == before
        rt.run_once()
        assert rt.dirty() == {c.cell_id for c in cells}
        rt.run_once()
        assert not rt.dirty()
        for cell in cells:
            assert fs.stat(space, cell_path("agent", cell.cell_id, fs.author))
    finally:
        rt.close()


def _settings_cost(tmp_path, monkeypatch, count, *, excluded=False, fail_first=False):
    home = tmp_path / str(count)
    home.mkdir(mode=0o700)
    storage, sid = org_fs()
    fs = CountingStorage(storage)
    agents = {
        aid: SimpleNamespace(agent_id=aid, actor=aid[2:])
        for aid in (
            "a." + "a" * 24 + x + y
            for x, y in islice(product(ascii_lowercase, repeat=2), count)
        )
    }
    registry = SimpleNamespace(list=agents.values, by_agent_id=agents.get)
    store = OrgAgentExclusionStore(home)
    if excluded:
        for aid in agents:
            store.exclude(aid, sid)
    else:
        store.exclude("a." + "z" * 26, sid)
    log = Log()
    calls = Counter()
    original = OrgAgentExclusionStore.list
    carried = OrgAgentExclusionStore.carried

    def read(store):
        calls["settings"] += 1
        if fail_first and calls["settings"] == 1:
            raise OSError("settings temporarily unavailable")
        return original(store)

    def check(store, actor):
        calls["carried"] += 1
        return carried(store, actor)

    with monkeypatch.context() as patch:
        patch.setattr(OrgAgentExclusionStore, "list", read)
        patch.setattr(OrgAgentExclusionStore, "carried", check)
        rt = CellRuntime(
            fs=fs,
            spaces=CellSpaces(fs),
            cache=CellCache(home / "cache"),
            identity=identity_for(fs.author),
            documents=CellDocuments(fs, fs.author),
            agent_holder=_RegistryHolder(registry, home),
            logger=log,
        )
        try:
            for aid in agents:
                rt.ensure(replace(SPEC, binding=CellBinding.subject(aid)))
            rt.run_once()
            if fail_first:
                assert len(rt.dirty()) == count and not fs.calls["write_text"]
                assert calls["settings"] == 1
                rt.run_once()
            assert not rt.dirty() and fs.calls["write_text"] == (
                0 if excluded else count
            )
            calls.clear()
            rt.run_once()
            assert calls == Counter(settings=1, carried=count)
            fs.calls.clear()
            calls.clear()
            start = perf_counter()
            rt.run_once()
            elapsed_ms = (perf_counter() - start) * 1000
            assert not rt.dirty() and not fs.calls["write_text"]
            assert "cell.pass_failed" not in log.names()
            return calls, fs.calls, elapsed_ms
        finally:
            rt.close()


@pytest.mark.parametrize("excluded", [False, True])
def test_idle_settings_reads_do_not_grow_with_agent_count(
    tmp_path, monkeypatch, excluded
):
    for count in (5, 100):
        calls, _, _ = _settings_cost(tmp_path, monkeypatch, count, excluded=excluded)
        assert calls == Counter(settings=1, carried=count)


def test_failed_settings_snapshot_defers_every_agent_for_one_pass(
    tmp_path, monkeypatch
):
    _settings_cost(tmp_path, monkeypatch, 5, fail_first=True)
