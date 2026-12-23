"""Nobody begins the shared SDK download before every waiting Agent is stored (#2237).

The SDK cache is gone while three Agents run.  Two of them crash and wait for the
download.  The third gets other settings and needs it as well, but its old
process works on, so its own row stays ``running``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.runtime.harness.actor import io_port
from mobe.core.runtime.harness.actor.io_port import ProcessIoPort
from tests.daemon.harnesses.agent_sdk.dependency.restart.test_interrupted_download import (
    _life as _life,
    _Life,
    _lives as _lives,
    _uv as _uv,
)
from tests.daemon.harnesses.agent_sdk.dependency.support import claude, states, wait_for

_CRASHED = ("first", "second")
_MARKED = {"first": "failed", "second": "failed", "incumbent": "running"}
_UNMARKED = {"first": "running", "second": "running", "incumbent": "running"}


class _Shared:
    """``incumbent`` runs; its replacement and two crashed Agents need the SDK."""

    def __init__(self, life: _Life, monkeypatch: pytest.MonkeyPatch) -> None:
        self.life, self.uv = life, life.uv
        self.monkeypatch = monkeypatch
        self.answers: list[BaseException | None] = []
        self.caller = threading.Thread(target=self._replace)
        self.storing, self.stored = threading.Event(), threading.Event()
        self.may_ask = threading.Event()
        self.mark = life.store.mark_harnesses_failed
        self.uv.fill_cache()
        life.store.upsert_harness(claude("incumbent"))
        life.restore()
        life.until(lambda: [row["running"] for row in life.rows()] == [True] * 3, "all agents")
        [self.old] = [worker for worker in life.workers if worker.spec.name == "incumbent"]
        self.uv.delete_cache()

    def _replace(self) -> None:
        try:
            self.life.runtime.start(replace(claude("incumbent"), model="opus"))
        except Exception as error:  # noqa: BLE001 - the test reads the answer
            self.answers.append(error)
        else:
            self.answers.append(None)

    def crash(self, *names: str) -> None:
        for worker in self.life.workers:
            if worker.spec.name in names:
                worker.stop()

    def hold_the_store(self) -> None:
        def held(*args: object) -> object:
            self.storing.set()
            assert self.stored.wait(20.0)
            return self.mark(*args)

        self.monkeypatch.setattr(self.life.store, "mark_harnesses_failed", held)

    def hold_the_question_of(self, *names: str) -> threading.Event:
        """Keep the starts of these Agents just before they ask."""

        may_ask, go_on = ProcessIoPort._may_download, self.may_ask

        def asked(port: ProcessIoPort, *args: object, **marks: bool) -> bool:
            if str(args[2]).removeprefix("claude:") in names:
                assert go_on.wait(20.0)
            return may_ask(port, *args, **marks)

        self.monkeypatch.setattr(ProcessIoPort, "_may_download", asked)
        return go_on

    def marked(self) -> set[str]:
        rows = self.life.runtime._actor.read_harnesses()
        return {row.name for row in rows if row.download_marked}

    def starting(self) -> set[str]:
        rows = self.life.runtime._actor.read_harnesses()
        return {row.name for row in rows if row.starting}

    def assert_the_old_process_works(self) -> None:
        assert self.old.running
        assert [worker for worker in self.life.workers if worker.spec.name == "incumbent"] == [
            self.old
        ]


@pytest.fixture(name="shared")
def _shared(life: _Life, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Shared]:
    shared = _Shared(life, monkeypatch)
    yield shared
    shared.stored.set()
    shared.may_ask.set()
    life.uv.finish_downloads()
    life.end()
    if shared.caller.ident is not None:
        shared.caller.join(20.0)
        assert not shared.caller.is_alive()
    for worker in life.workers:
        worker.stop()


def test_a_replacement_waits_for_marks_that_are_being_stored(
    tmp_path: Path, lives: Callable[[Path], _Life], shared: _Shared
) -> None:
    shared.hold_the_store()
    shared.crash(*_CRASHED)
    shared.life.until(shared.storing.is_set, "the marks")
    assert shared.marked() == set(_CRASHED)
    shared.caller.start()
    shared.life.tick(seconds=1.0)
    assert shared.uv.downloads() == []
    assert states(shared.life.store) == _UNMARKED

    shared.stored.set()
    shared.life.until(shared.uv.downloads, "the download")
    assert states(shared.life.store) == _MARKED
    shared.assert_the_old_process_works()
    killed = lives(shared.life.kill_copy(tmp_path / "killed"))
    shared.uv.finish_downloads()
    shared.life.until(lambda: shared.answers, "the replacement")
    assert shared.answers == [None]
    shared.life.until(lambda: states(shared.life.store) == _UNMARKED, "both crashed agents")

    assert states(killed.store) == _MARKED
    killed.restore()
    killed.until(killed.workers.__len__, "the agent that ran")
    killed.tick(seconds=1.0)
    assert [worker.spec.name for worker in killed.workers] == ["incumbent"]


def test_a_replacement_that_asks_first_has_the_waiting_agents_stored(shared: _Shared) -> None:
    ask = shared.hold_the_question_of(*_CRASHED)
    shared.uv.hold_checks()
    shared.crash(*_CRASHED)
    shared.life.until(lambda: shared.starting() == set(_CRASHED), "both starts")
    shared.caller.start()
    shared.life.tick(seconds=0.3)
    shared.uv.release_checks()
    shared.life.until(shared.uv.downloads, "the download")
    assert states(shared.life.store) == _MARKED
    assert shared.marked() == set(_CRASHED)
    ask.set()
    shared.uv.finish_downloads()
    shared.life.until(lambda: states(shared.life.store) == _UNMARKED, "both crashed agents")
    shared.life.until(lambda: shared.answers, "the replacement")
    assert shared.answers == [None]


def test_a_later_attempt_waits_for_an_agent_that_came_in_the_pause(shared: _Shared) -> None:
    life, uv = shared.life, shared.uv
    uv.finish_downloads(broken=True)
    shared.crash("first")
    life.until(lambda: "第 1 次未成功" in str(life.runtime.last_errors), "the first failure")
    assert states(life.store) == {**_UNMARKED, "first": "failed"}
    ask = shared.hold_the_question_of("second")
    (uv.control / "release").unlink()
    shared.crash("second")
    life.pauses_passed += 31.0
    life.until(lambda: len(uv.downloads()) == 2, "the second attempt")
    assert states(life.store) == _MARKED
    ask.set()
    uv.finish_downloads()
    life.until(lambda: states(life.store) == _UNMARKED, "both crashed agents")


def _follow(shared: _Shared) -> BaseException | None:
    """What a change of a running Agent does while it waits for the SDK."""

    try:
        shared.life.runtime._actor.follow_preparation(replace(claude("incumbent"), model="opus"))
    except Exception as error:  # noqa: BLE001 - the test reads the answer
        return error
    return None


def test_a_change_that_carries_the_download_on_has_new_waiting_agents_stored(
    shared: _Shared,
) -> None:
    life, uv = shared.life, shared.uv
    uv.finish_downloads(broken=True)
    life.until(lambda: "第 1 次未成功" in str(_follow(shared)), "the first failure")
    assert states(life.store) == _UNMARKED
    ask = shared.hold_the_question_of("first")
    (uv.control / "release").unlink()
    shared.crash("first")
    life.until(lambda: "first" in shared.starting(), "the start of the crashed agent")
    life.pauses_passed += 31.0
    assert getattr(_follow(shared), "start_deferred", False)
    life.until(lambda: len(uv.downloads()) == 2, "the second attempt")
    assert states(life.store) == {**_UNMARKED, "first": "failed"}
    shared.assert_the_old_process_works()
    ask.set()
    uv.finish_downloads()
    life.until(lambda: states(life.store) == _UNMARKED, "the crashed agent")
    assert _follow(shared) is None


def test_a_change_of_an_agent_that_has_ended_downloads_nothing(shared: _Shared) -> None:
    assert shared.life.runtime.remove("claude", "incumbent")
    assert getattr(_follow(shared), "start_deferred", False)
    shared.life.tick(seconds=0.5)
    assert shared.uv.downloads() == []


def test_a_mark_that_cannot_be_stored_blocks_nobody_for_long(shared: _Shared) -> None:
    refused: list[object] = []

    def refuse(*args: object) -> object:
        refused.append(args)
        raise OSError("disk is full")

    shared.monkeypatch.setattr(shared.life.store, "mark_harnesses_failed", refuse)
    shared.crash(*_CRASHED)
    shared.life.until(lambda: refused, "the first refusal")
    shared.caller.start()
    shared.life.until(lambda: shared.answers, "the answer to the replacement")
    assert shared.answers[0] is not None
    assert shared.uv.downloads() == []
    shared.assert_the_old_process_works()

    shared.monkeypatch.setattr(shared.life.store, "mark_harnesses_failed", shared.mark)
    shared.life.until(shared.uv.downloads, "the download of the crashed agents")
    assert states(shared.life.store) == _MARKED


def test_an_answer_that_never_comes_blocks_nobody_for_long(shared: _Shared) -> None:
    shared.monkeypatch.setattr(io_port, "_DOWNLOAD_ANSWER_SECONDS", 0.5)
    shared.hold_the_store()
    shared.crash(*_CRASHED)
    shared.life.until(shared.storing.is_set, "the marks")
    shared.caller.start()
    shared.life.until(lambda: shared.answers, "the answer to the replacement")
    assert shared.answers[0] is not None
    assert shared.uv.downloads() == []
    shared.assert_the_old_process_works()
    shared.stored.set()
    shared.life.until(shared.uv.downloads, "the download of the crashed agents")
    assert states(shared.life.store) == _MARKED


def test_stopping_the_daemon_ends_every_question(shared: _Shared) -> None:
    shared.hold_the_store()
    shared.crash(*_CRASHED)
    shared.life.until(shared.storing.is_set, "the marks")
    shared.caller.start()
    asked = shared.life.runtime._actor._io._download_answers
    wait_for(lambda: len(asked) >= 3, "the questions of all three")
    began = time.monotonic()
    ending = threading.Thread(target=shared.life.end)
    ending.start()
    shared.caller.join(3.0)
    assert not shared.caller.is_alive() and time.monotonic() - began < 3.0
    assert shared.answers[0] is not None
    shared.stored.set()
    ending.join(20.0)
    assert not ending.is_alive()
    assert shared.life.runtime._actor.close_runtime(5.0)
    assert shared.uv.downloads() == []
    assert states(shared.life.store) == _MARKED
