"""Agent holder rules through the runtime and isolated organization storage."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.agents import (
    AgentCellRegistrar,
    DEFERRED,
    RECORDED,
)
from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.model import CellBinding, CellError, CellMember, CellScope
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.domain.cells.runtime import CellCache, CellRuntime
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from mobe.kernel import subject_cell_id
from tests.daemon.cells.runtime.cell_runtime_support import (
    Log,
    identity_for,
    org_fs,
    write_as_older_release,
)

AID = "a.worker01"
CID = subject_cell_id("agent", AID)
SPEC = CellSpec(
    kind="agent",
    binding=CellBinding.subject(AID),
    scope=CellScope.of_org(),
    name="worker",
    members=(CellMember("member", "harness"),),
    params={"owner.note": "keep"},
)


@pytest.fixture
def world(tmp_path):
    fs, space = org_fs()
    w = SimpleNamespace(
        fs=fs,
        space=space,
        path=cell_path("agent", CID, fs.author),
        old=cell_path("agent", CID),
        now=1000,
        held=True,
        log=Log(),
    )
    opened = []

    def start(name="local", holder=None, repair=False):
        cache = CellCache(tmp_path / name)
        opened.append(cache)
        w.cache = cache
        return CellRuntime(
            fs=fs,
            spaces=CellSpaces(fs),
            cache=cache,
            identity=identity_for(fs.author),
            clock_ms=lambda: w.now,
            logger=w.log,
            agent_holder=holder or (lambda aid: w.held),
            monotonic_ms=lambda: w.now,
            documents=CellDocuments(fs, fs.author, monotonic=lambda: w.now / 1000)
            if repair
            else None,
        )

    def put(cell, space=space):
        node = fs.stat(space, w.path)
        return fs.write_text(
            space, f"id:{node.node_id}", encode(cell), expect_version=node.version
        )

    def seed(rt, spec=SPEC):
        cell = rt.ensure(spec)
        rt.run_once()
        assert CID not in rt.dirty()
        return cell

    w.start, w.put, w.seed = start, put, seed
    w.read = lambda sid=space: decode(fs.read_text(sid, w.path)[0])
    w.warnings = lambda: w.log.names().count("cell.holder_conflict")
    yield w
    for cache in opened:
        cache.close()
    assert "cell.pass_failed" not in w.log.names()


def test_registry_failure_defers_pass_and_checks_live_requests(world):
    w = world
    rt = w.start()
    c = w.seed(rt)
    before = w.cache.copies(CID)
    w.put(replace(c, name="different", revision=4))
    w.held = None
    rt.run_once()
    assert rt.lookup(CID) == c and w.cache.copies(CID) == before
    for request in (
        lambda: rt.ensure(SPEC),
        lambda: rt.update(CID, name="edit"),
        lambda: rt.retire(CID),
    ):
        with pytest.raises(CellError) as failure:
            request()
        assert failure.value.code == "registry-unavailable"
    w.held = True
    rt.run_once()
    assert w.read().name == c.name


def test_non_holder_without_copy_stays_empty(world):
    world.held = False
    rt = world.start()
    rt.run_once()
    with pytest.raises(CellError) as failure:
        rt.ensure(SPEC)
    assert failure.value.code == "not-authority"
    rt.run_once()
    assert rt.lookup(CID) is None and not rt.dirty()


@pytest.mark.parametrize("retired", [True, False])
def test_non_holder_adopts_verified_copy_without_local_cell(world, retired):
    w = world
    owner = w.start("owner")
    c = w.seed(owner)
    if retired:
        c = owner.retire(CID)
        owner.run_once()
    reader = w.start(holder=lambda _: False)
    reader.run_once()
    assert reader.lookup(CID) == c and not reader.dirty()
    assert w.space in w.cache.copies(CID)


def test_f1_non_holder_device_adopts_updates_and_retirement(world):
    w = world
    owner = w.start("owner")
    w.seed(owner)
    reader = w.start(holder=lambda _: False)
    reader.run_once()
    updated = owner.update(
        CID,
        name="next",
        params={"owner.key": 7},
        members=(CellMember("new", "adapter"),),
    )
    owner.run_once()
    reader.run_once()
    assert reader.lookup(CID) == updated
    gone = owner.retire(CID)
    owner.run_once()
    reader.run_once()
    assert reader.lookup(CID) == gone and not reader.dirty()


def test_non_holder_dirty_cache_is_read_only_and_converges(world):
    w = world
    owner = w.start("owner")
    reader = w.start()
    reader.ensure(replace(SPEC, name="stale"))
    w.held = False
    reader.run_once()
    assert CID in reader.dirty() and not w.cache.copies(CID)
    w.held = True
    c = w.seed(owner)
    w.held = False
    reader.run_once()
    assert reader.lookup(CID) == w.read() == c and not reader.dirty()
    with pytest.raises(CellError, match="not-authority"):
        reader.retire(CID)


def test_held_agent_creates_revision_one_over_only_remote_retirement(world):
    w = world
    owner = w.start("owner")
    w.seed(owner)
    gone = owner.retire(CID)
    owner.run_once()
    rt = w.start()
    rt.run_once()
    assert rt.lookup(CID) is None and not w.cache.copies(CID)
    assert rt.ensure(SPEC).revision == 1 and CID in rt.dirty()
    rt.run_once()
    assert w.read().revision == gone.revision + 1 and not w.read().retired


def test_holder_adopts_first_verified_live_copy(world):
    w = world
    c = w.seed(w.start("owner"))
    before = w.fs.stat(w.space, w.path).version
    rt = w.start()
    rt.run_once()
    rt.run_once()
    assert rt.lookup(CID) == c and not rt.dirty()
    assert w.fs.stat(w.space, w.path).version == before


def test_held_missing_live_document_is_requeued(world):
    w = world
    rt = w.start()
    c = w.seed(rt)
    w.fs.remove(w.space, w.path)
    rt.run_once()
    assert CID in rt.dirty() and not w.cache.copies(CID)
    rt.run_once()
    assert w.read() == c and not rt.dirty()


@pytest.mark.parametrize("retire", [True, False])
def test_f5_concurrent_edit_during_requeue_missing_copies_survives_restart(
    world, monkeypatch, retire
):
    w = world
    rt = w.start()
    w.seed(rt)
    w.fs.remove(w.space, w.path)
    original = w.fs.listdir
    changed = []

    def race(*args, **kwargs):
        rows = original(*args, **kwargs)
        if not changed and not rows:
            changed.append(rt.retire(CID) if retire else rt.update(CID, name="edit"))
        return rows

    monkeypatch.setattr(w.fs, "listdir", race)
    rt.run_once()
    rt.close()
    assert changed and w.start().lookup(CID) == changed[0]


def test_retired_missing_document_is_never_recreated(world):
    w = world
    rt = w.start()
    w.seed(rt)
    retired = rt.retire(CID)
    w.held = False
    rt.close()
    rt = w.start()
    rt.run_once()
    assert w.read() == retired and not rt.dirty()
    w.held = True
    new = w.fs.create_space(org_space_name("group-next")).space_id
    rt.run_once()
    rt.run_once()
    with pytest.raises(StorageError):
        w.read(new)


@pytest.mark.parametrize("stale", [True, False])
def test_same_content_with_new_revision_is_not_a_conflict(world, stale):
    w = world
    rt = w.start()
    c = w.seed(rt)
    if stale:
        c = rt.update(CID, name="edit")
    other = replace(c, revision=10, updated_at_ms=2000)
    version = w.put(other).version
    rt.run_once()
    rt.run_once()
    assert rt.lookup(CID) == other and not rt.dirty() and not w.warnings()
    assert w.fs.stat(w.space, w.path).version == version


@pytest.mark.parametrize("stale", [True, False])
def test_lower_matching_copy_waits_for_write_of_local_revision(world, stale):
    w = world
    other = w.fs.create_space(org_space_name("group-second")).space_id
    rt = w.start()
    original = w.seed(rt)
    if stale:
        w.now += 1
    rt.update(CID, name="intermediate")
    final = rt.update(CID, name=original.name)
    if not stale:
        rt.run_once()
    row = w.put(replace(original, updated_at_ms=original.updated_at_ms + 1))
    rt.run_once()
    match = replace(final, updated_at_ms=original.updated_at_ms + 1)
    assert w.cache.load()[CID] == (match, True) and CID in rt.dirty()
    assert w.cache.copies(CID)[w.space] == (row.node_id, str(row.version))
    assert w.read().revision == 1 and w.read(other).revision == 3
    version = w.fs.stat(other, w.path).version
    rt.run_once()
    assert rt.lookup(CID) == w.read() == match and not rt.dirty()
    assert w.fs.stat(other, w.path).version == version and not w.warnings()


def test_matching_copy_in_conflict_wait_is_not_recorded(world):
    w = world
    rt = w.start()
    c = w.seed(rt)
    w.put(replace(c, name="conflict"))
    rt.run_once()
    corrected = rt.lookup(CID)
    before = w.cache.copies(CID)
    remote = replace(corrected, revision=9)
    w.put(remote)
    rt.run_once()
    assert rt.lookup(CID) == corrected and w.cache.copies(CID) == before
    w.now += 5000
    rt.run_once()
    assert rt.lookup(CID) == remote and w.cache.copies(CID) != before
    assert w.warnings() == 1


@pytest.mark.parametrize("revision, retired", [(1, False), (2, True), (8, False)])
def test_held_content_conflict_is_rewritten_above_both_revisions(
    world, revision, retired
):
    w = world
    rt = w.start()
    w.seed(rt)
    c = rt.update(CID, members=(*SPEC.members, CellMember("extra", "adapter")))
    rt.run_once()
    other = w.start("peer")
    other.run_once()
    w.put(
        replace(
            c, name="remote", revision=revision, retired=retired, members=(), params={}
        )
    )
    rt.run_once()
    assert (
        w.read() == replace(c, revision=max(c.revision, revision + 1)) == rt.lookup(CID)
    )
    assert w.warnings() == 1


def test_f2_restart_during_backoff_wait_still_corrects_differing_copy(world):
    w = world
    rt = w.start()
    c = w.seed(rt)
    w.put(replace(c, name="other"))
    rt.run_once()
    before = w.cache.copies(CID)
    w.put(replace(c, retired=True, revision=9))
    rt.run_once()
    assert before == w.cache.copies(CID) and w.read().retired
    rt.close()
    w.start().run_once()
    assert w.read().revision == 10 and not w.read().retired


def test_f3_differing_copy_seen_at_same_monotonic_ms_as_rewrite_is_corrected(
    world, monkeypatch
):
    w = world
    rt = w.start()
    c = w.seed(rt)
    w.put(replace(c, name="other"))
    real = w.fs.write_text

    def race(*args, **kwargs):
        result = real(*args, **kwargs)
        monkeypatch.setattr(w.fs, "write_text", real)
        w.put(replace(c, name="raced", revision=8))
        return result

    monkeypatch.setattr(w.fs, "write_text", race)
    rt.run_once()
    rt.run_once()
    assert w.read().name == "raced" and w.warnings() == 1
    w.now += 5000
    rt.run_once()
    assert w.read().name == c.name and w.read().revision == 9


def test_f9_stale_write_during_conflict_respects_backoff_and_warning_limit(
    world, monkeypatch
):
    w = world
    rt = w.start()
    c = w.seed(rt)
    rt.update(CID, name="intent")
    original = w.fs.write_text
    attempts = []

    def collide(*args, **kwargs):
        attempts.append(w.now)
        row = w.fs.stat(w.space, w.path)
        original(
            w.space,
            w.path,
            encode(replace(c, name="racer", revision=10 + len(attempts))),
            expect_version=row.version,
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(w.fs, "write_text", collide)
    for delta in (0, 4999, 1, 9999, 1):
        w.now += delta
        rt.run_once()
        expected = 1 + (w.now >= 6000) + (w.now >= 16000)
        assert w.warnings() == expected and len(attempts) == 2 * expected
        assert CID in rt.dirty()


def test_one_org_wait_does_not_rewrite_other_org(world):
    w = world
    second = w.fs.create_space(org_space_name("group-second")).space_id
    rt = w.start()
    c = w.seed(rt)
    w.put(replace(c, name="different", revision=4))
    rt.run_once()
    w.put(replace(c, name="racing", revision=6))
    rt.run_once()
    assert w.read(second).revision == 5
    rt.update(CID, name="edit")
    rt.run_once()
    assert w.read(second).name == "edit" and w.read(second).revision == 6
    before = w.fs.stat(second, w.path).version
    for _ in range(3):
        rt.run_once()
    assert w.read().name == "racing" and w.warnings() == 1
    assert w.fs.stat(second, w.path).version == before and rt.lookup(CID).revision == 6
    w.now += 5000
    rt.run_once()
    assert w.read().name == "edit" and w.read().revision == 7
    rt.run_once()
    assert not rt.dirty() and w.read(second) == w.read()


def test_local_edit_during_holder_wait_is_written_after_wait(world):
    w = world
    rt = w.start()
    c = w.seed(rt)
    w.put(replace(c, name="different"))
    rt.run_once()
    edited = rt.update(CID, name="local edit")
    w.now += 4999
    rt.run_once()
    assert w.read().name == c.name and w.cache.load()[CID] == (edited, True)
    w.now += 1
    rt.run_once()
    assert w.read() == edited and not rt.dirty() and w.warnings() == 1


def test_unreadable_space_is_retried(world, monkeypatch):
    w = world
    rt = w.start()
    c = w.seed(rt)
    edited = rt.update(CID, name="edit")
    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "listdir", unavailable)
        rt.run_once()
    assert CID in rt.dirty() and w.read() == c
    rt.run_once()
    assert w.read() == edited and not rt.dirty()


def unavailable(*args, **kwargs):
    raise OSError("unreadable")


def test_held_unverified_owner_document_is_repaired(world):
    w = world
    rt = w.start(repair=True)
    c = w.seed(rt)
    w.fs.remove(w.space, w.path)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(w.fs, w.space, w.path, "{}", "user:other")
    for _ in range(3):
        w.now += 6000
        rt.run_once()
    assert w.read() == c and not w.warnings()


@pytest.mark.parametrize("held", [None, False])
def test_non_holder_or_unreadable_registry_leaves_unverified_document(world, held):
    w = world
    rt = w.start(repair=True)
    c = w.seed(rt)
    w.fs.remove(w.space, w.path)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(w.fs, w.space, w.path, "{}", "user:other")
    w.held = held
    rt.run_once()
    assert w.fs.read_text(w.space, w.path)[0] == "{}" and not rt.dirty()
    w.now += 5000
    assert "cell.document_blocked" not in w.log.names()
    w.held = True
    rt.run_once()
    rt.run_once()
    assert w.read() == c


class PowerLoss(BaseException):
    pass


@pytest.mark.parametrize(
    "scenario,step",
    [
        (case, point)
        for case, points in {
            "match": ["put", "copy"],
            "lower-match": ["put", "copy", "write", "written", "clean"],
            "stale-lower-match": ["put", "copy", "write", "written", "clean"],
            "stale-match": ["put", "copy", "clean"],
            "conflict": ["put", "copy", "write", "written", "clean"],
            "stale-conflict": ["put", "copy", "write", "written", "clean"],
            "local-higher": ["put", "copy", "write", "written", "clean"],
            "stale-local-higher": ["put", "copy", "write", "written", "clean"],
        }.items()
        for point in points
    ],
)
def test_restart_after_each_commit(world, monkeypatch, scenario, step):
    w = world
    rt = w.start()
    c = w.seed(rt)
    higher = scenario.endswith(("local-higher", "lower-match"))
    if higher:
        c = rt.update(CID, name="newer")
        rt.run_once()
    if scenario.startswith("stale"):
        c = rt.update(CID, name="intent")
    same = scenario.endswith("match")
    remote = replace(c, revision=1 if higher else 8, name=c.name if same else "other")
    w.put(remote)
    events = []

    def stop_after(target, method, event):
        original = getattr(target, method)

        def interrupt(*args, **kwargs):
            result = original(*args, **kwargs)
            point = "written" if event == "copy" and "write" in events else event
            events.append(point)
            if point == step:
                raise PowerLoss
            return result

        monkeypatch.setattr(target, method, interrupt)

    stop_after(w.cache, "put", "put")
    stop_after(w.cache, "set_copy", "copy")
    stop_after(w.cache, "mark_clean", "clean")
    stop_after(w.fs, "write_text", "write")
    with pytest.raises(PowerLoss):
        for _ in range(3):
            rt.run_once()
    assert events[0] == "put"
    rt.close()
    monkeypatch.undo()
    again = w.start()
    for _ in range(3):
        again.run_once()
    assert not again.dirty()
    expected = c if higher else replace(c, revision=8 if same else 9)
    assert again.lookup(CID) == w.read() == expected


def test_f8_registrar_retries_after_transient_registry_unavailable(world):
    w = world
    w.held = None
    rt = w.start()
    record = SimpleNamespace(
        agent_id=AID,
        actor="worker",
        owner=w.fs.author[5:],
        machine="prior",
        cell_id=CID,
        uri="member",
        capabilities={},
    )
    registry = SimpleNamespace(
        list=lambda: [record], get=lambda _: record, agent_set_revision=lambda: 1
    )
    registrar = AgentCellRegistrar(rt, registry, None)
    try:
        assert registrar.settle(record.actor)["state"] == DEFERRED
        rt.run_once()
        assert rt.lookup(CID) is None
        w.held = True
        assert registrar.reconcile() == 1
        rt.run_once()
        assert registrar.settle(record.actor)["state"] == RECORDED
        assert w.read().param("agent.device") == record.machine
    finally:
        registrar.detach()


@pytest.mark.parametrize("retired", [False, True])
def test_f4_old_layout_copy_must_not_overwrite_or_retire_held_cell(world, retired):
    w = world
    rt = w.start(repair=True)
    c = w.seed(rt)
    write_as_older_release(
        w.fs,
        w.space,
        w.old,
        encode(replace(c, name="old", revision=9, retired=retired)),
        w.fs.author,
    )
    for _ in range(3):
        rt.run_once()
    assert rt.lookup(CID) == w.read() == c
    with pytest.raises(StorageError):
        w.fs.stat(w.space, w.old)


@pytest.mark.parametrize(
    "held, retired",
    [(True, False), (True, True), (False, False), (False, True), (None, False)],
)
def test_old_layout_without_local_copy_is_migrated(world, held, retired):
    w = world
    c = w.seed(w.start("source"))
    w.fs.remove(w.space, w.path)
    write_as_older_release(
        w.fs, w.space, w.old, encode(replace(c, retired=retired)), w.fs.author
    )
    w.held = held
    rt = w.start(repair=True)
    for _ in range(3):
        rt.run_once()
    if held and not retired:
        assert rt.lookup(CID) == w.read() == c
        with pytest.raises(StorageError):
            w.fs.stat(w.space, w.old)
    else:
        expected = replace(c, retired=retired) if held is False else None
        assert rt.lookup(CID) == expected and not rt.dirty() and not w.cache.copies(CID)
        assert w.fs.stat(w.space, w.old)
        with pytest.raises(StorageError):
            w.fs.stat(w.space, w.path)


@pytest.mark.parametrize("held", [None, False])
def test_old_layout_with_local_cell_requires_readable_membership(world, held):
    w = world
    rt = w.start(repair=True)
    c = w.seed(rt)
    write_as_older_release(
        w.fs, w.space, w.old, encode(replace(c, name="old", revision=9)), w.fs.author
    )
    w.held = held
    rt.run_once()
    expected = replace(c, name="old", revision=9) if held is False else c
    assert rt.lookup(CID) == expected and w.read() == c and not rt.dirty()
    assert w.fs.stat(w.space, w.old)
    w.held = True
    rt.run_once()
    if held is False:
        assert w.read() == expected and w.fs.stat(w.space, w.old)
        w.now += 5000
        rt.run_once()
    assert w.read() == expected and not rt.dirty()
    with pytest.raises(StorageError):
        w.fs.stat(w.space, w.old)


@pytest.mark.parametrize("repair", [False, True])
def test_non_holder_keeps_unverified_copy_and_last_valid_version(world, repair):
    w = world
    rt = w.start(repair=repair)
    c = w.seed(rt)
    before = w.cache.copies(CID)
    w.held = False
    w.fs.remove(w.space, w.path)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(w.fs, w.space, w.path, "{}", "user:other")
    for _ in range(2):
        w.now += 6000
        rt.run_once()
        assert rt.lookup(CID) == c and not rt.dirty()
        assert (
            w.cache.copies(CID) == before
            and "cell.document_blocked" not in w.log.names()
        )
        assert w.fs.read_text(w.space, w.path)[0] == "{}"


def test_migration_retries_current_write_before_deleting_old_document(
    world, monkeypatch
):
    w = world
    c = w.seed(w.start("source"))
    w.fs.remove(w.space, w.path)
    write_as_older_release(w.fs, w.space, w.old, encode(c), w.fs.author)
    rt = w.start(repair=True)
    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "write_text", unavailable)
        rt.run_once()
        rt.run_once()
    assert w.cache.load()[CID] == (c, True)
    assert w.fs.stat(w.space, w.old)
    rt.close()
    rt = w.start(repair=True)
    rt.run_once()
    assert rt.lookup(CID) == w.read() == c and not rt.dirty()
    with pytest.raises(StorageError):
        w.fs.stat(w.space, w.old)
