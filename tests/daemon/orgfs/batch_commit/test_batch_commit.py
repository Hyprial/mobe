# Decisions (slice #1550, design gui-polls-and-write-locks §B.5 item 5, §B.7):
# - Writes go to files that already exist, so no file creation adds its own
#   directory fsync and the expected count is exact: one ``batch.pending``
#   (write, fsync, fsync-dir, unlink fsync-dir) plus one delta fsync per
#   touched document (k content documents and the shared tree) = k + 4.
# - Unbatched, the same k writes cost one pending batch each: 5k fsync-class
#   steps.  The tests count named ``FileOps`` steps, never wall time.
# - The parked gate write commits on its own after release (it started before
#   the others were queued), so every count adds that one unbatched commit:
#   one more ``pending.write`` and ``GATE_FSYNCS`` fsync-class steps.
"""G1: the space actor commits every queued write in one ``StateStore`` batch."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError

from .support import Gate, Steps


K = 6
GATE_FSYNCS = 5


def _space(tmp_path, monkeypatch, runtime):
    steps = Steps(monkeypatch)
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("batch").space_id
    for index in range(K):
        rt.facade.write_text(space, f"f{index}.md", "old")
    rt.facade.write_text(space, "gate.md", "start")
    return rt, space, steps


def _text(rt, space, name):
    return rt.facade.read_text(space, name)[0]


def test_k_queued_writes_commit_one_pending_batch(tmp_path, monkeypatch, runtime) -> None:
    rt, space, steps = _space(tmp_path, monkeypatch, runtime)
    gate = Gate(rt.facade, space)
    writes = [lambda i=i: rt.facade.write_text(space, f"f{i}.md", f"new {i}") for i in range(K)]
    outcomes = gate.queue(writes)
    steps.reset()
    gate.open(outcomes)
    assert [o.error for o in outcomes] == [None] * K
    assert steps.count("pending.write") == 2, steps.names
    assert steps.fsyncs() == GATE_FSYNCS + K + 4, steps.names
    assert [_text(rt, space, f"f{i}.md") for i in range(K)] == [f"new {i}" for i in range(K)]
    names = sorted(node.path for node in rt.facade.listdir(space, "", recursive=True))
    rt.close()
    reopened = runtime(tmp_path / "home")
    assert sorted(node.path for node in reopened.facade.listdir(space, "", recursive=True)) == names
    assert [reopened.facade.read_text(space, f"f{i}.md")[0] for i in range(K)] == [
        f"new {i}" for i in range(K)
    ]


def test_a_command_failing_its_guard_is_answered_alone(tmp_path, monkeypatch, runtime) -> None:
    rt, space, steps = _space(tmp_path, monkeypatch, runtime)
    gate = Gate(rt.facade, space)
    writes = [lambda i=i: rt.facade.write_text(space, f"f{i}.md", f"new {i}") for i in range(K)]
    writes[2] = lambda: rt.facade.write_text(
        space, "f2.md", "guarded", guards=(("f0.md", "no-such-version"),),
    )
    outcomes = gate.queue(writes)
    steps.reset()
    gate.open(outcomes)
    assert isinstance(outcomes[2].error, OrgFsError) and outcomes[2].error.code == "stale-write"
    assert [o.error for i, o in enumerate(outcomes) if i != 2] == [None] * (K - 1)
    assert steps.count("pending.write") == 2, steps.names
    assert _text(rt, space, "f2.md") == "old"
    assert [_text(rt, space, f"f{i}.md") for i in range(K) if i != 2] == [
        f"new {i}" for i in range(K) if i != 2
    ]


def test_a_failed_batch_fails_every_caller_and_keeps_the_store_usable(tmp_path, monkeypatch, runtime) -> None:
    rt, space, steps = _space(tmp_path, monkeypatch, runtime)
    gate = Gate(rt.facade, space)
    writes = [lambda i=i: rt.facade.write_text(space, f"f{i}.md", f"new {i}") for i in range(K)]
    outcomes = gate.queue(writes)
    steps.reset()
    steps.fail("pending.rename", skip=1)
    gate.open(outcomes)
    assert all(isinstance(o.error, OrgFsError) for o in outcomes), [o.error for o in outcomes]
    assert steps.count("pending.write") == 2, steps.names
    assert [_text(rt, space, f"f{i}.md") for i in range(K)] == ["old"] * K
    rt.facade.write_text(space, "f0.md", "after")
    assert _text(rt, space, "f0.md") == "after"
    rt.close()
    reopened = runtime(tmp_path / "home")
    assert reopened.facade.read_text(space, "f1.md")[0] == "old"
    assert reopened.facade.read_text(space, "f0.md")[0] == "after"


def test_a_command_raising_mid_mutation_fails_alone_after_an_unbatched_rerun(
    tmp_path, monkeypatch, runtime,
) -> None:
    from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument

    rt, space, steps = _space(tmp_path, monkeypatch, runtime)
    real_set = _ContentDocument.set

    def poisoned(self, value, **kwargs):
        real_set(self, value, **kwargs)
        if value == "poison":
            raise RuntimeError("op failed after mutating its doc")

    monkeypatch.setattr(_ContentDocument, "set", poisoned)
    gate = Gate(rt.facade, space)
    writes = [lambda i=i: rt.facade.write_text(space, f"f{i}.md", f"new {i}") for i in range(K)]
    writes[3] = lambda: rt.facade.write_text(space, "f3.md", "poison")
    outcomes = gate.queue(writes)
    gate.open(outcomes)
    assert outcomes[3].error is not None
    assert [o.error for i, o in enumerate(outcomes) if i != 3] == [None] * (K - 1)
    expected = {f"f{i}.md": f"new {i}" for i in range(K) if i != 3} | {"f3.md": "old"}
    assert {name: _text(rt, space, name) for name in expected} == expected
    rt.close()
    reopened = runtime(tmp_path / "home")
    assert {name: reopened.facade.read_text(space, name)[0] for name in expected} == expected


@pytest.mark.parametrize("count", [1, 3])
def test_unbatched_writes_still_commit_and_read_back(tmp_path, monkeypatch, runtime, count) -> None:
    rt, space, steps = _space(tmp_path, monkeypatch, runtime)
    for i in range(count):
        rt.facade.write_text(space, f"f{i}.md", f"solo {i}")
    assert [_text(rt, space, f"f{i}.md") for i in range(count)] == [f"solo {i}" for i in range(count)]


def test_buffered_diffs_merge_without_losing_dependent_structs() -> None:
    from pycrdt import Doc, Map

    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.commit import BatchStore
    from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch

    live = Doc()
    rows = live.get("rows", type=Map)
    rows["a"] = "1"
    base = live.get_update()
    diffs = []
    for key in ("b", "c", "a"):
        before = live.get_state()
        rows[key] = f"v-{key}"
        diffs.append(live.get_update(before))

    class _Disk:
        space_id = "space"
        recovered_batch = False
        recovered_digest = None
        interrupted = None

        def load(self, doc_id):
            return base

    buffer = BatchStore(_Disk())
    for diff in diffs:
        buffer.commit(Batch(appends=(("tree", diff),)))
    merged = dict(buffer.merged().appends)["tree"]
    replay = Doc()
    replay.apply_update(base)
    replay.apply_update(merged)
    assert dict(replay.get("rows", type=Map)) == dict(rows)
    reloaded = Doc()
    reloaded.apply_update(buffer.load("tree"))
    assert dict(reloaded.get("rows", type=Map)) == dict(rows)
