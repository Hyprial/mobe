# Decisions (slice #1550, critic report on 2b9e65f32f, blockers 1 and 2):
# - One invariant for every fault: an answer of success means the write is on
#   disk, a failure means it is not, and anything else must be
#   ``SUBMIT_OUTCOME_UNKNOWN``.  Every caller gets one prompt answer.
# - Disk is judged by a second runtime opened on a copy of the home taken right
#   after the answers, never by the runtime that had the fault.
# - ``STORE_STEPS`` names every ``FileOps`` step a write commit or its recovery
#   can take; ``test_the_sweep_covers_every_step_of_a_commit`` fails when a
#   commit takes a step the sweep does not know.  Each step fails once (the
#   store recovers) and for good (recovery fails too).
# - The sweep covers a single write to an existing file, a write creating a
#   file, a mkdir (one document: the append path with rollback) and a batch of
#   two.  Rollback steps run only after a failed append, so those cases fail
#   ``delta.fsync`` as well.
# - ``AFTER_STEPS`` are the in-memory steps after a commit; the first call made
#   while the fault is armed raises.
# - A command may run a second time only when nothing of the first run was
#   durable (a poisoned batch).  Every write is an append to the old text, so a
#   write applied twice reads back wrong.
"""No answer contradicts the disk, whichever step of a commit fails."""

from __future__ import annotations

import itertools
import shutil
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN
from tests.daemon.orgfs.batch_commit.support import Gate, start

PROMPT_SECONDS = 8.0
STORE_STEPS = (
    "pending.write", "pending.fsync", "pending.rename", "pending.fsync-dir",
    "delta.write", "delta.fsync", "delta.fsync-dir",
    "pending.unlink", "pending.unlink-fsync-dir",
)
ROLLBACK_STEPS = ("delta.rollback-truncate", "delta.rollback-fsync")
AFTER_STEPS = (
    "_after_local_commit", "refresh_vectors", "forget_vectors", "_recheck",
    "_defer_publication", "_maybe_compact", "_stamp_versions", "_node_info", "_publish_snapshots",
)
WRITES = {
    "write": ("a.md",),
    "create": ("new.md",),
    "mkdir": ("dir",),
    "batch": ("a.md", "b.md"),
}
_COPIES = itertools.count()


class Fault:
    """Raise at the named store steps, once each or for good, while armed."""

    def __init__(self, monkeypatch) -> None:
        self.armed = threading.Event()
        self.steps: dict[str, bool] = {}
        self.fired: list[str] = []
        self.seen: list[str] = []
        fault = self

        def before(_ops: FileOps, step: str) -> None:
            if not fault.armed.is_set():
                return
            fault.seen.append(step)
            if step in fault.steps and (fault.steps[step] or step not in fault.fired):
                fault.fired.append(step)
                raise OSError(5, f"injected failure at {step}")

        monkeypatch.setattr(FileOps, "before", before)


def _space(tmp_path, runtime):
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("sweep").space_id
    for name in ("a.md", "b.md", "gate.md"):
        rt.facade.write_text(space, name, "old")
        rt.facade.read_text(space, name)
    rt.facade.watch(space, "*.md", lambda _event: None)
    return rt, space


def _run(facade, space, kind, arm):
    calls = {
        "a.md": lambda: facade.write_text(space, "a.md", "old+a"),
        "b.md": lambda: facade.write_text_stored(space, "b.md", "old+b"),
        "new.md": lambda: facade.write_text(space, "new.md", "old+new"),
        "dir": lambda: facade.mkdir(space, "dir"),
    }
    names = WRITES[kind]
    if len(names) == 1:
        arm.set()
        outcomes = [start(calls[name]) for name in names]
        for outcome in outcomes:
            assert outcome.done.wait(PROMPT_SECONDS), "a write never got its answer"
        return dict(zip(names, outcomes, strict=True))
    gate = Gate(facade, space)
    outcomes = gate.queue([calls[name] for name in names])
    real = facade._execute_batch

    def after_gate(space_id, leader, owner):
        if getattr(leader.operation, "node", None) != "gate.md":
            arm.set()
        return real(space_id, leader, owner)

    facade._execute_batch = after_gate
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    return dict(zip(names, outcomes, strict=True))


def _on_disk(tmp_path, runtime, space, names) -> dict[str, bool]:
    copy = tmp_path / f"copy-{next(_COPIES)}"
    shutil.copytree(tmp_path / "home", copy)
    facade = runtime(copy, node="node-check").facade
    durable = {}
    for name in names:
        paths = {node.name for node in facade.listdir(space, "")}
        if name == "dir" or name not in paths:
            durable[name] = name in paths
            continue
        text = facade.read_text(space, name)[0]
        written = "old+" + name.removesuffix(".md")
        assert text in ("old", written), text
        durable[name] = text == written
    return durable


def _verdict(outcome) -> str:
    if outcome.error is None:
        return "success"
    code = getattr(outcome.error, "code", None)
    assert code != "invalid-argument", outcome.error
    return "unknown" if code == SUBMIT_OUTCOME_UNKNOWN else "failed"


def _check(tmp_path, runtime, space, outcomes) -> dict[str, str]:
    durable = _on_disk(tmp_path, runtime, space, outcomes)
    verdicts = {name: _verdict(outcome) for name, outcome in outcomes.items()}
    for name, verdict in verdicts.items():
        if verdict != "unknown":
            assert (verdict == "success") == durable[name], (name, verdict, durable, outcomes[name].error)
    return verdicts


@pytest.mark.parametrize("kind", WRITES)
@pytest.mark.parametrize("lasting", [False, True], ids=["once", "lasting"])
@pytest.mark.parametrize("step", STORE_STEPS)
def test_a_failed_store_step_never_gives_a_false_answer(
    tmp_path, runtime, monkeypatch, step, lasting, kind,
) -> None:
    fault = Fault(monkeypatch)
    rt, space = _space(tmp_path, runtime)
    fault.steps = {step: lasting}
    outcomes = _run(rt.facade, space, kind, fault.armed)
    fault.armed.clear()
    verdicts = _check(tmp_path, runtime, space, outcomes)
    if not lasting:
        assert "unknown" not in verdicts.values(), verdicts
    if not fault.fired:
        assert set(verdicts.values()) == {"success"}


@pytest.mark.parametrize("lasting", [False, True], ids=["once", "lasting"])
@pytest.mark.parametrize("step", ROLLBACK_STEPS)
def test_a_failed_rollback_never_gives_a_false_answer(
    tmp_path, runtime, monkeypatch, step, lasting,
) -> None:
    fault = Fault(monkeypatch)
    rt, space = _space(tmp_path, runtime)
    fault.steps = {"delta.fsync": False, step: lasting}
    outcomes = _run(rt.facade, space, "mkdir", fault.armed)
    fault.armed.clear()
    assert set(fault.fired) == {"delta.fsync", step}
    _check(tmp_path, runtime, space, outcomes)


@pytest.mark.parametrize("kind", WRITES)
@pytest.mark.parametrize("step", AFTER_STEPS)
def test_a_failure_after_the_commit_never_gives_a_false_answer(
    tmp_path, runtime, monkeypatch, step, kind,
) -> None:
    rt, space = _space(tmp_path, runtime)
    facade = rt.facade
    armed, fired = threading.Event(), []
    owner = DocRegistry if step in ("refresh_vectors", "forget_vectors") else type(facade)
    real = getattr(owner, step)

    def failing(*args, **kwargs):
        if armed.is_set() and not fired:
            fired.append(step)
            raise RuntimeError(f"injected in {step}")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, step, failing)
    outcomes = _run(facade, space, kind, armed)
    verdicts = _check(tmp_path, runtime, space, outcomes)
    if step != "_node_info":
        assert set(verdicts.values()) == {"success"}, verdicts
    assert facade.read_text(space, "gate.md")[0] in ("old", "gate")


def test_the_sweep_covers_every_step_of_a_commit(tmp_path, runtime, monkeypatch) -> None:
    fault = Fault(monkeypatch)
    rt, space = _space(tmp_path, runtime)
    for kind in WRITES:
        _run(rt.facade, space, kind, fault.armed)
    fault.armed.clear()
    assert set(fault.seen) == set(STORE_STEPS)
