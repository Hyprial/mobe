# Decisions (slice #1550, G1 failure isolation after the durable commit):
# - Once the merged batch is durable its commands have succeeded.  Whatever
#   fails afterwards (vectors, publication, snapshots) must neither change an
#   answer nor run a command again, and no caller may sit out the 60 s effect
#   wait.  ``PROMPT_SECONDS`` is the bound that tells the two apart.
# - A ``watch`` makes every command hold a post-commit effect reservation,
#   which is what a caller waits on; ``_settled`` proves none is left behind.
# - ``PanicException`` is the payload type of a panic in the native CRDT
#   library; it derives from ``BaseException``, so an ``except Exception``
#   guard is not enough.  ``KeyboardInterrupt`` and ``SystemExit`` are failures
#   like any other (design §B.5.1): they are answered and never leave the
#   worker's execute call.
# - When the memory cannot be rebuilt after the commit, the answer is
#   ``commitState=saved``, never an ordinary failure.
# - Both files are read before the batch, so lock-free readers hold published
#   snapshots of the old text that a failure must not leave in place.
#   The injected snapshot failure first consumes ``touched``, as the real
#   function does; otherwise the batch's next scope would republish and hide
#   a table that was never dropped.
"""After a durable commit every command gets one prompt answer and none reruns."""

from __future__ import annotations

import threading
from collections import Counter

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN

from .support import Gate, start, wait_until


class PanicException(BaseException):
    """Shaped like the panic payload that PyO3 raises; it is no ``Exception``."""

PROMPT_SECONDS = 8.0


def _space(tmp_path, runtime):
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("after").space_id
    for name in ("a.md", "b.md", "gate.md"):
        rt.facade.write_text(space, name, "old")
    for name in ("a.md", "b.md"):
        assert _read_all_ways(rt.facade, space, name) == "old"
    events = []
    rt.facade.watch(space, "*.md", events.append)
    return rt, space, events


def _read_all_ways(facade, space, name) -> str:
    text, version = facade.read_text(space, name)
    snapshot = facade.read_text_snapshot(space, name)
    assert (snapshot.content, snapshot.version) == (text, version)
    assert facade.stat(space, name).version == version
    return text


def _raised_by_the_worker(facade, monkeypatch) -> list[type]:
    raised: list[type] = []
    real = facade._execute_space_state

    def execute(space_id, command):
        try:
            return real(space_id, command)
        except BaseException as error:
            raised.append(type(error))
            raise

    monkeypatch.setattr(facade, "_execute_space_state", execute)
    return raised


def _settled(facade) -> None:
    wait_until(lambda: not facade._effect_waiters and facade._effect_lane.snapshot().outstanding == 0)


def _count_executions(facade) -> Counter:
    seen: Counter = Counter()
    real = facade._execute_space_operation

    def execute(operation):
        seen[getattr(operation, "node", None)] += 1
        return real(operation)

    facade._execute_space_operation = execute
    return seen


@pytest.mark.parametrize(
    "error", [RuntimeError, PanicException, KeyboardInterrupt, SystemExit],
)
@pytest.mark.parametrize("step", ["refresh_vectors", "_defer_publication", "_publish_snapshots"])
def test_a_failure_after_the_durable_commit_changes_no_answer(
    tmp_path, runtime, monkeypatch, step, error,
) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    seen = _count_executions(facade)
    raised = _raised_by_the_worker(facade, monkeypatch)
    armed = threading.Event()
    fired = []
    owner = DocRegistry if step == "refresh_vectors" else type(facade)
    real = getattr(owner, step)

    def failing(*args, **kwargs):
        if armed.is_set() and not fired:
            fired.append(step)
            if step == "_publish_snapshots":
                args[2].touched = set()
            raise error(f"injected in {step}")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, step, failing)
    flush = type(facade)._flush_batch

    def flush_then_arm(self, state, registry, batch, staged):
        if len(batch.appends) >= 3:
            armed.set()
        return flush(self, state, registry, batch, staged)

    monkeypatch.setattr(type(facade), "_flush_batch", flush_then_arm)
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "new a"),
        lambda: facade.write_text_stored(space, "b.md", "new b"),
    ])
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    assert fired == [step]
    assert [outcome.error for outcome in outcomes] == [None, None]
    assert outcomes[1].value.text in (None, "new b")
    assert [_read_all_ways(facade, space, name) for name in ("a.md", "b.md")] == ["new a", "new b"]
    assert outcomes[0].value.version == facade.stat(space, "a.md").version
    assert (seen["a.md"], seen["b.md"]) == (1, 1)
    _settled(facade)
    assert raised == []
    registry = facade._registries[space]
    for name in ("a.md", "b.md"):
        doc_id = facade.stat(space, name).doc_id
        assert registry.vectors.get(doc_id) in (None, registry.content(doc_id).doc.get_state())
    facade.write_text(space, "a.md", "newer a")
    rt.close()
    reopened = runtime(tmp_path / "home").facade
    assert [reopened.read_text(space, name)[0] for name in ("a.md", "b.md")] == ["newer a", "new b"]


def test_a_rebuild_that_fails_too_answers_that_the_writes_are_saved(
    tmp_path, runtime, monkeypatch,
) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    seen = _count_executions(facade)
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "new a"),
        lambda: facade.write_text(space, "b.md", "new b"),
    ])
    real = DocRegistry.refresh_vectors

    def failing(self, doc_ids):
        if len(doc_ids) >= 3:
            raise RuntimeError("injected")
        return real(self, doc_ids)

    def unrecoverable(*_args):
        raise RuntimeError("injected recovery failure")

    monkeypatch.setattr(DocRegistry, "refresh_vectors", failing)
    monkeypatch.setattr(DocRegistry, "reset", unrecoverable)
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    assert [
        (outcome.error.code, outcome.error.details["commitState"]) for outcome in outcomes
    ] == [(SUBMIT_OUTCOME_UNKNOWN, "saved")] * 2
    assert (seen["a.md"], seen["b.md"]) == (1, 1)
    _settled(facade)
    assert facade._registries[space].broken
    rt.close()
    reopened = runtime(tmp_path / "home").facade
    assert [reopened.read_text(space, name)[0] for name in ("a.md", "b.md")] == ["new a", "new b"]


@pytest.mark.parametrize("operation", ["write_text", "mkdir"])
def test_a_command_that_dies_outside_its_operation_releases_its_reservation(
    tmp_path, runtime, monkeypatch, operation,
) -> None:
    rt, space, events = _space(tmp_path, runtime)
    facade = rt.facade
    real = facade._space_lock
    failed = []

    def failing_lock(space_id):
        if getattr(facade._space_state_context, "running", False) and not failed:
            failed.append(space_id)
            raise RuntimeError("injected before the operation")
        return real(space_id)

    monkeypatch.setattr(facade, "_space_lock", failing_lock)
    if operation == "write_text":
        outcome = start(lambda: facade.write_text(space, "a.md", "lost"))
    else:
        outcome = start(lambda: facade.mkdir(space, "folder"))
    assert outcome.done.wait(PROMPT_SECONDS), "the caller waited for an effect that never comes"
    assert failed == [space] and isinstance(outcome.error, Exception)
    _settled(facade)
    assert facade.read_text(space, "a.md")[0] == "old"
    events.clear()
    facade.write_text(space, "a.md", "after")
    wait_until(lambda: len(events) >= 1)
    assert len(events) == 1


def test_an_effect_submission_failure_keeps_the_durable_answers(tmp_path, runtime, monkeypatch) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    seen = _count_executions(facade)
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "new a"),
        lambda: facade.write_text(space, "b.md", "new b"),
    ])
    real = facade._submit_post_commit_effects

    def failing(operation_id, generation, effects):
        if gate.parked.done.is_set():
            raise RuntimeError("injected submission failure")
        return real(operation_id, generation, effects)

    gate_done = facade._execute_batch

    def after_gate(space_id, leader, owner):
        if leader.operation.node != "gate.md":
            assert gate.parked.done.wait(PROMPT_SECONDS)
        return gate_done(space_id, leader, owner)

    monkeypatch.setattr(facade, "_execute_batch", after_gate)
    monkeypatch.setattr(facade, "_submit_post_commit_effects", failing)
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    assert [outcome.error for outcome in outcomes] == [None, None]
    assert (seen["a.md"], seen["b.md"]) == (1, 1)
    _settled(facade)


def test_a_panic_inside_one_command_fails_only_it_and_leaves_clean_documents(
    tmp_path, runtime, monkeypatch,
) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    real = _ContentDocument.set

    def panicking(self, value, **kwargs):
        real(self, value, **kwargs)
        if value == "panic":
            raise PanicException("injected native panic")

    monkeypatch.setattr(_ContentDocument, "set", panicking)
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "panic"),
        lambda: facade.write_text(space, "b.md", "new b"),
    ])
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    assert outcomes[0].error is not None and outcomes[1].error is None
    _settled(facade)
    live = [facade.read_text(space, name)[0] for name in ("a.md", "b.md", "gate.md")]
    assert live == ["old", "new b", "gate"]
    facade.write_text(space, "gate.md", "later")
    rt.close()
    reopened = runtime(tmp_path / "home").facade
    assert [reopened.read_text(space, name)[0] for name in ("a.md", "b.md", "gate.md")] == [
        "old", "new b", "later",
    ]


@pytest.mark.parametrize("error", [RuntimeError, PanicException, SystemExit])
def test_a_failed_verification_answers_no_text(tmp_path, runtime, monkeypatch, error) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    raised = _raised_by_the_worker(facade, monkeypatch)
    real = _ContentDocument.value

    def failing(self):
        if getattr(facade._space_state_context, "running", False):
            raise error("injected in the verification")
        return real(self)

    flush = type(facade)._flush_batch

    def flush_then_fail(self, state, registry, batch, staged):
        result = flush(self, state, registry, batch, staged)
        monkeypatch.setattr(_ContentDocument, "value", failing)
        return result

    monkeypatch.setattr(type(facade), "_flush_batch", flush_then_fail)
    outcome = start(lambda: facade.write_text_stored(space, "a.md", "new a"))
    assert outcome.done.wait(PROMPT_SECONDS) and outcome.error is None
    monkeypatch.setattr(_ContentDocument, "value", real)
    assert outcome.value.text is None
    assert _read_all_ways(facade, space, "a.md") == "new a"
    _settled(facade)
    assert raised == []


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_an_interrupt_inside_a_command_fails_only_that_command(
    tmp_path, runtime, monkeypatch, error,
) -> None:
    rt, space, _events = _space(tmp_path, runtime)
    facade = rt.facade
    raised = _raised_by_the_worker(facade, monkeypatch)
    real = _ContentDocument.set

    def interrupted(self, value, **kwargs):
        real(self, value, **kwargs)
        if value == "interrupt":
            raise error("injected")

    monkeypatch.setattr(_ContentDocument, "set", interrupted)
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "new a"),
        lambda: facade.write_text(space, "b.md", "interrupt"),
    ])
    gate.open(outcomes, timeout=PROMPT_SECONDS)
    assert raised == []
    _settled(facade)
    expected = ["new a", "old"]
    assert outcomes[0].error is None and outcomes[1].error.code == "unavailable"
    assert [_read_all_ways(facade, space, name) for name in ("a.md", "b.md")] == expected
    facade.write_text(space, "gate.md", "later")
    rt.close()
    reopened = runtime(tmp_path / "home").facade
    assert [reopened.read_text(space, name)[0] for name in ("a.md", "b.md")] == expected
