# Decisions (slice #1550, design gui-polls-and-write-locks §B.5.1):
# - Each case names its fault, asserts that it FIRED, and states the answer the
#   phase table gives for it.  A fault that never fires is a failure, so only
#   combinations that can happen are listed: ``PATHS`` holds the ``FileOps``
#   steps each kind of write takes, and ``test_the_table_is_what_a_commit_does``
#   compares it with a recorded commit.
# - Disk is judged by a second runtime opened on a copy of the home, never by
#   the runtime that had the fault.
# - Every case then makes two more writes, one per commit path, and opens a new
#   copy: a store that is written to before its redo has run loses files there.
# - ``once`` fails one call, ``lasting`` fails recovery too; ``interrupt`` and
#   ``panic`` are not ``Exception``s.  A phase gives the same answer for each.
# - History and watch notifications are counted in rows: one per change that the
#   rebuilt state shows, none otherwise, also when the answer is ``unknown``.
# - Text writes are prepared as a batch, so their bookkeeping and version stamps
#   belong to the preparation cases.  A batch that fails while it is prepared is
#   rebuilt and run again one by one, which includes a batch of one.
"""Every phase a commit can fail in gives the answer the design states."""

from __future__ import annotations

import itertools
import shutil
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import commit as commit_module
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN
from tests.daemon.orgfs.batch_commit.support import Gate, start, wait_until

PROMPT_SECONDS = 8.0
PREPARE = ("pending.write", "pending.fsync", "pending.rename")
APPLY = ("pending.fsync-dir", "delta.write", "delta.fsync")
REMOVE = ("pending.unlink", "pending.unlink-fsync-dir")
ERASE = ("doc.unlink-state", "doc.unlink-delta", "doc.fsync-dir")
APPEND = ("delta.write", "delta.fsync")
PATHS = {
    "write": PREPARE + APPLY + REMOVE,
    "create": PREPARE + APPLY + ("delta.fsync-dir",) + REMOVE,
    "batch": PREPARE + APPLY + REMOVE,
    "delete": PREPARE + APPLY + ERASE + REMOVE,
    "mkdir": APPEND,
    "move": APPEND,
}
OLD = {"a.md": "old", "b.md": "old"}
CHANGES = {
    "write": ({"a.md": "A"},),
    "create": ({"new.md": "N"},),
    "batch": ({"a.md": "A"}, {"b.md": "B"}),
    "delete": ({"a.md": None},),
    "mkdir": ({"dir": "<dir>"},),
    "move": ({"a.md": None, "z.md": "old"},),
}
LASTING = {
    "pending.fsync-dir": {"success"},
    "pending.unlink": {"saved"},
    "pending.unlink-fsync-dir": {"success"},
    "delta.fsync-dir": {"success", "unknown"},
}
AFTER = {
    "_after_local_commit": ("delete", "mkdir", "move"),
    "refresh_vectors": tuple(PATHS),
    "_defer_publication": tuple(PATHS),
    "_maybe_compact": tuple(PATHS),
    "_stamp_versions": ("delete", "mkdir", "move"),
    "_node_info": tuple(PATHS),
}
_COPIES = itertools.count()


class PanicException(BaseException):
    """Shaped like the exception a native panic raises."""


ERRORS = {"once": OSError, "lasting": OSError, "interrupt": KeyboardInterrupt, "panic": PanicException}


def _view(facade, space) -> dict[str, str]:
    return {
        node.name: "<dir>" if node.kind == "dir" else facade.read_text(space, node.name)[0]
        for node in facade.listdir(space, "") if node.name != "gate.md"
    }


def _versions(facade, space) -> dict[str, str]:
    return {node.name: node.version for node in facade.listdir(space, "")}


def _merged(view, *changes) -> dict[str, str]:
    result = dict(view)
    for change in changes:
        result.update(change)
    return {name: text for name, text in result.items() if text is not None}


class Case:
    """One write, or one batch, with one fault armed."""

    def __init__(self, tmp_path, runtime, monkeypatch, kind) -> None:
        self.tmp_path, self.runtime, self.monkeypatch, self.kind = tmp_path, runtime, monkeypatch, kind
        self.facade = runtime(tmp_path / "home").facade
        self.space = self.facade.create_space("sweep").space_id
        for name in ("a.md", "b.md", "gate.md"):
            self.facade.write_text(self.space, name, "old")
            self.facade.read_text(self.space, name)
        self.cursor = self.facade.change_cursor(self.space)
        self.notified: list[str] = []
        self.facade.watch(self.space, "*", lambda event: self.notified.append(event.node.name))
        self.armed = threading.Event()
        self.saved = threading.Event()
        self.steps: list[str] = []
        self.fired: list[str] = []
        self.attempts = 0
        self.faults: dict[str, tuple[type[BaseException], bool]] = {}
        real = FileStateStore.commit
        case = self

        def commit(store, batch):
            if not case.armed.is_set():
                return real(store, batch)
            case.attempts += 1
            result = real(store, batch)
            case.saved.set()
            return result

        def before(_ops, step):
            if case.armed.is_set():
                case.steps.append(step)
                error, lasting = case.faults.get(step, (None, False))
                if error is not None and (lasting or step not in case.fired):
                    case.fired.append(step)
                    raise error(f"injected at {step}")

        monkeypatch.setattr(FileStateStore, "commit", commit)
        monkeypatch.setattr(FileOps, "before", before)

    def fail_call(self, owner, name, *, after_save: bool) -> None:
        real = getattr(owner, name)
        case = self

        def failing(*args, **kwargs):
            ready = case.saved if after_save else case.armed
            if case.armed.is_set() and ready.is_set() and not case.fired:
                case.fired.append(name)
                raise RuntimeError(f"injected in {name}")
            return real(*args, **kwargs)

        self.monkeypatch.setattr(owner, name, failing)

    def calls(self):
        facade, space = self.facade, self.space
        return {
            "write": [lambda: facade.write_text(space, "a.md", "A")],
            "create": [lambda: facade.write_text(space, "new.md", "N")],
            "batch": [
                lambda: facade.write_text(space, "a.md", "A"),
                lambda: facade.write_text_stored(space, "b.md", "B"),
            ],
            "delete": [lambda: facade.remove(space, "a.md", permanent=True)],
            "mkdir": [lambda: facade.mkdir(space, "dir")],
            "move": [lambda: facade.move(space, "a.md", "z.md")],
        }[self.kind]

    def run(self) -> list[str]:
        calls = self.calls()
        if len(calls) == 1:
            self.armed.set()
            outcomes = [start(call) for call in calls]
            for outcome in outcomes:
                assert outcome.done.wait(PROMPT_SECONDS), "a write never got its answer"
        else:
            gate = Gate(self.facade, self.space)
            outcomes = gate.queue(calls)
            real = self.facade._execute_batch

            def after_gate(space_id, leader, owner):
                if getattr(leader.operation, "node", None) != "gate.md":
                    self.armed.set()
                return real(space_id, leader, owner)

            self.facade._execute_batch = after_gate
            gate.open(outcomes, timeout=PROMPT_SECONDS)
            del self.facade._execute_batch
        self.armed.clear()
        return [_answer(outcome) for outcome in outcomes]

    def on_disk(self):
        copy = self.tmp_path / f"copy-{next(_COPIES)}"
        shutil.copytree(self.tmp_path / "home", copy)
        facade = self.runtime(copy, node="node-check").facade
        return _view(facade, self.space), _versions(facade, self.space)

    def rows(self) -> int:
        events = self.facade.changes_since(self.space, "*", self.cursor)
        return sum(event.node.name != "gate.md" for event in events)

    def check(self, answers: list[str], expected: set[str]) -> None:
        assert set(answers) <= expected, (answers, self.fired)
        changes = CHANGES[self.kind]
        disk, versions = self.on_disk()
        if "unknown" not in answers:
            saved = [change for answer, change in zip(answers, changes, strict=True) if answer != "failed"]
            assert disk == _merged(OLD, *saved), answers
        if not self._readable():
            assert set(answers) <= {"unknown", "saved"}
            return
        assert _view(self.facade, self.space) == disk
        assert _versions(self.facade, self.space) == versions
        seen = sum(disk == _merged(disk, change) for change in changes)
        assert self.rows() == seen
        wait_until(lambda: sum(name != "gate.md" for name in self.notified) >= seen, timeout=2)
        assert sum(name != "gate.md" for name in self.notified) == seen
        self.check_later_writes(disk)

    def check_later_writes(self, before) -> None:
        self.facade.mkdir(self.space, "later")
        self.facade.write_text(self.space, "b.md", "later")
        wanted = _merged(before, {"later": "<dir>", "b.md": "later"})
        assert _view(self.facade, self.space) == wanted
        assert self.on_disk()[0] == wanted

    def _readable(self) -> bool:
        try:
            self.facade.listdir(self.space, "")
        except Exception as error:
            assert getattr(error, "code", None) == "unavailable", error
            return False
        return True


def _answer(outcome) -> str:
    if outcome.error is None:
        return "success"
    code = getattr(outcome.error, "code", None)
    if code == SUBMIT_OUTCOME_UNKNOWN:
        return "saved" if outcome.error.details.get("commitState") == "saved" else "unknown"
    assert code == "unavailable", repr(outcome.error)
    return "failed"


def _expected(kind: str, step: str, mode: str) -> set[str]:
    if step in PREPARE or PATHS[kind] == APPEND:
        return {"failed"}
    if mode == "lasting":
        return LASTING.get(step, {"unknown"})
    return {"success"}


def _store_cases():
    for kind, steps in PATHS.items():
        modes = ("once", "lasting", "interrupt", "panic") if kind in ("write", "mkdir") else (
            "once", "lasting", "interrupt")
        for step, mode in itertools.product(steps, modes):
            yield pytest.param(kind, step, mode, id=f"{kind}-{step}-{mode}")


@pytest.mark.parametrize(("kind", "step", "mode"), _store_cases())
def test_a_failed_store_step(tmp_path, runtime, monkeypatch, kind, step, mode) -> None:
    case = Case(tmp_path, runtime, monkeypatch, kind)
    case.faults = {step: (ERRORS[mode], mode == "lasting")}
    answers = case.run()
    assert case.fired and case.attempts == 1, (case.fired, case.attempts)
    case.check(answers, _expected(kind, step, mode))


@pytest.mark.parametrize("step", ["delta.rollback-truncate", "delta.rollback-fsync"])
def test_a_failed_rollback_is_unknown(tmp_path, runtime, monkeypatch, step) -> None:
    case = Case(tmp_path, runtime, monkeypatch, "mkdir")
    case.faults = {"delta.fsync": (OSError, False), step: (OSError, False)}
    answers = case.run()
    assert set(case.fired) == {"delta.fsync", step}
    case.check(answers, {"unknown"})


TEXT_WRITES = ("write", "create", "batch")


@pytest.mark.parametrize(("name", "kind"), [
    *(("local_commit", kind) for kind in TEXT_WRITES), ("merge_updates", "batch"),
    *(("_after_local_commit", kind) for kind in TEXT_WRITES),
    *(("_stamp_versions", kind) for kind in TEXT_WRITES),
])
def test_a_text_write_that_fails_in_preparation_is_run_again(
    tmp_path, runtime, monkeypatch, name, kind,
) -> None:
    case = Case(tmp_path, runtime, monkeypatch, kind)
    owner = commit_module if hasattr(commit_module, name) else type(case.facade)
    case.fail_call(owner, name, after_save=False)
    answers = case.run()
    assert case.fired == [name] and case.attempts == len(answers), (case.fired, case.attempts)
    case.check(answers, {"success"})


@pytest.mark.parametrize("kind", ["delete", "mkdir", "move"])
def test_a_tree_change_that_fails_in_preparation_leaves_nothing(
    tmp_path, runtime, monkeypatch, kind,
) -> None:
    case = Case(tmp_path, runtime, monkeypatch, kind)
    case.fail_call(commit_module, "local_commit", after_save=False)
    assert case.run() == ["failed"]
    assert case.fired == ["local_commit"] and case.attempts == 0
    assert case.on_disk()[0] == OLD == _view(case.facade, case.space) and case.rows() == 0
    assert case.run() == ["success"] and case.attempts == 1
    case.check(["success"], {"success"})


@pytest.mark.parametrize(("name", "kind"), [
    pytest.param(name, kind, id=f"{name}-{kind}") for name, kinds in AFTER.items() for kind in kinds
])
def test_a_failure_after_the_commit(tmp_path, runtime, monkeypatch, name, kind) -> None:
    case = Case(tmp_path, runtime, monkeypatch, kind)
    owner = DocRegistry if name == "refresh_vectors" else type(case.facade)
    case.fail_call(owner, name, after_save=True)
    answers = case.run()
    assert case.fired == [name] and case.attempts == 1, (case.fired, case.attempts)
    case.check(answers, {"success", "saved"} if name == "_node_info" else {"success"})


@pytest.mark.parametrize("kind", PATHS)
def test_the_table_is_what_a_commit_does(tmp_path, runtime, monkeypatch, kind) -> None:
    case = Case(tmp_path, runtime, monkeypatch, kind)
    answers = case.run()
    assert set(case.steps) == set(PATHS[kind]) and case.attempts == 1
    case.check(answers, {"success"})
