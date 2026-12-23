"""A restored Agent whose SDK download does not end well is not tried again (#2237).

It is stored as ``failed`` before the first network attempt and as ``running``
again once it has started, so a daemon that ends in between leaves ``failed``.
Actor, start path, dependency owner and store are the product's; only uv and
the launched process are fakes.
"""

from __future__ import annotations

import contextlib
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependency
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.agent.desired_state.documents import stored_start_failure
from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agent_sdk.dependency.support import (
    DISK_FULL,
    FakeUv,
    Worker,
    build_launcher,
    build_runtime,
    claude,
    states,
    wait_for,
)
from tests.daemon.harnesses.agent_sdk.dependency.test_deferred_start import (
    _ensure,
    _lifecycle_actor,
)

_INTERRUPTED = "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动"
_FAILED = {"first": "failed", "second": "failed"}
_RUNNING = {"first": "running", "second": "running"}


def _ignore_log(*_args: object, **_fields: object) -> None:
    return None


def _reasons(store: DesiredStateStore) -> list[str | None]:
    state = store.load()
    failures = [stored_start_failure(state, spec) for spec in state.harnesses]
    return [None if failure is None else failure[0] for failure in failures]


class _Life:
    """One daemon life on the state directory ``root / "state"``."""

    def __init__(self, root: Path, uv: FakeUv) -> None:
        self.uv = uv
        self.state = root / "state"
        self.state.mkdir(exist_ok=True)
        self.store = DesiredStateStore(self.state / "desired-state.json")
        self.workers: list[Worker] = []
        self.pauses_passed = 0.0
        self.ended = False
        self.runtime: ManagedHarnessRuntime = build_runtime(
            uv, self.store, self.workers, start_timeout_seconds=10.0,
            agent_sdk_dependency=AgentSdkDependency(
                uv.cache, log=_ignore_log, clock=lambda: time.monotonic() + self.pauses_passed
            ),
        )

    def restore(self) -> None:
        """What a boot does: only rows that ran are restored."""

        rows = self.store.load().harnesses
        self.runtime.restore(tuple(spec for spec in rows if spec.status == "running"))

    def end(self) -> None:
        if not self.ended:
            self.ended = True
            self.runtime.stop(5.0)

    def tick(self, seconds: float = 0.0) -> None:
        until = time.monotonic() + seconds
        while True:
            self.runtime.reconcile()
            if time.monotonic() >= until:
                return
            time.sleep(0.05)

    def until(self, predicate: Callable[[], object], what: str) -> None:
        wait_for(lambda: (self.tick(), predicate())[1], what)

    def rows(self) -> list[dict[str, object]]:
        return list(self.runtime.status())

    def all_run(self) -> bool:
        return len(self.rows()) == 2 and all(row["running"] for row in self.rows())

    def kill_copy(self, root: Path) -> Path:
        """The state directory as a kill at this moment would leave it."""

        def copy(source: str, target: str) -> None:
            with contextlib.suppress(FileNotFoundError):
                shutil.copy2(source, target)

        root.mkdir()
        shutil.copytree(self.state, root / "state", copy_function=copy)
        return root


@pytest.fixture(name="uv")
def _uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    return FakeUv(tmp_path, monkeypatch)


@pytest.fixture(name="lives")
def _lives(tmp_path: Path, uv: FakeUv) -> Iterator[Callable[[Path], _Life]]:
    opened: list[_Life] = []
    seed = DesiredStateStore(_state(tmp_path / "home") / "desired-state.json")
    for name in ("first", "second"):
        seed.upsert_harness(claude(name))

    def begin(root: Path) -> _Life:
        opened.append(_Life(root, uv))
        return opened[-1]

    yield begin
    for life in opened:
        life.end()


def _state(root: Path) -> Path:
    (root / "state").mkdir(parents=True)
    return root / "state"


@pytest.fixture(name="life")
def _life(tmp_path: Path, lives: Callable[[Path], _Life]) -> _Life:
    return lives(tmp_path / "home")


def _starts_nothing(life: _Life) -> None:
    """Two seconds of the next daemon life: no start, no uv, the reason stays."""

    calls = len(life.uv.calls())
    assert states(life.store) == _FAILED
    assert _reasons(life.store) == [_INTERRUPTED] * 2
    life.restore()
    life.tick(seconds=2.0)
    assert life.workers == []
    assert len(life.uv.calls()) == calls
    assert states(life.store) == _FAILED
    assert life.runtime.drain_failed_events() == ()


def _starts_manually(root: Path, uv: FakeUv) -> None:
    store = DesiredStateStore(root / "state" / "desired-state.json")
    workers: list[Worker] = []
    launcher = build_launcher(
        uv, workers, agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log)
    )
    actor, events = _lifecycle_actor(launcher, store, time.monotonic, start_timeout_seconds=10.0)
    uv.finish_downloads()
    try:
        events.wait(_ensure(actor, "manual", claude("first")), 20.0)
        assert HarnessRuntimeFacade(actor).status()[0]["running"]
        assert states(store) == {"first": "running", "second": "failed"}
        assert _reasons(store) == [None, _INTERRUPTED]
    finally:
        assert actor.close_runtime(5.0)
        for worker in workers:
            worker.stop()


def test_both_are_failed_before_the_first_download_begins(
    life: _Life, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads_before: list[int] = []
    mark = life.store.mark_harnesses_failed

    def observed(*args: object) -> object:
        time.sleep(0.3)
        downloads_before.append(len(uv.preparations(offline=False)))
        outcome = mark(*args)
        assert states(life.store) == _FAILED
        return outcome

    monkeypatch.setattr(life.store, "mark_harnesses_failed", observed)
    life.restore()
    life.until(uv.downloads, "the download")
    assert downloads_before[0] == 0
    assert states(life.store) == _FAILED
    assert _reasons(life.store) == [_INTERRUPTED] * 2


def test_a_waiting_agent_is_never_shown_or_reported_as_failed(life: _Life, uv: FakeUv) -> None:
    life.restore()
    life.until(uv.downloads, "the download")
    life.tick(seconds=2.5)
    assert states(life.store) == _FAILED
    assert {row["state"] for row in life.rows()} == {"retrying"}
    assert all("正在下载依赖" in str(row["error"]) for row in life.rows())
    assert life.runtime.drain_failed_events() == ()
    assert {report.verdict for report in life.runtime.drain_readiness_reports()} == {"deferred"}


def test_a_full_cache_stores_nothing_before_the_start(
    life: _Life, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv.fill_cache()
    marked: list[object] = []
    monkeypatch.setattr(life.store, "mark_harnesses_failed", lambda *args: marked.append(args))
    life.restore()
    life.until(life.all_run, "both agents")
    assert marked == []
    assert states(life.store) == _RUNNING


def test_nothing_is_downloaded_when_the_mark_cannot_be_stored(
    life: _Life, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[object] = []

    def refuse(*args: object) -> object:
        asked.append(args)
        raise OSError("disk is full")

    monkeypatch.setattr(life.store, "mark_harnesses_failed", refuse)
    life.restore()
    life.until(lambda: asked, "the attempt to store the mark")
    life.tick(seconds=1.0)
    assert uv.preparations(offline=False) == []
    assert not any(row.download_marked for row in life.runtime._actor.read_harnesses())


def test_a_finished_download_leaves_running_and_the_next_restart_restores(
    tmp_path: Path, lives: Callable[[Path], _Life], life: _Life, uv: FakeUv
) -> None:
    life.restore()
    life.until(uv.downloads, "the download")
    uv.finish_downloads()
    life.until(lambda: states(life.store) == _RUNNING, "the stored success")
    assert life.all_run()
    assert _reasons(life.store) == [None, None]
    life.end()

    following = lives(tmp_path / "home")
    following.restore()
    following.until(following.all_run, "both agents after the restart")
    assert len(uv.downloads()) == 1


def test_a_normal_stop_during_the_download_ends_the_automatic_start(
    tmp_path: Path, lives: Callable[[Path], _Life], life: _Life, uv: FakeUv
) -> None:
    life.restore()
    life.until(uv.downloads, "the download")
    life.end()
    _starts_nothing(lives(tmp_path / "home"))
    _starts_manually(tmp_path / "home", uv)


@pytest.mark.parametrize("moment", ["before-the-download", "during-it", "before-the-start"])
def test_a_kill_ends_the_automatic_start(
    tmp_path: Path, lives: Callable[[Path], _Life], life: _Life, uv: FakeUv,
    monkeypatch: pytest.MonkeyPatch, moment: str,
) -> None:
    copies: list[Path] = []

    def keep_copy() -> None:
        if not copies:
            copies.append(life.kill_copy(tmp_path / "killed"))

    if moment == "before-the-download":
        mark = life.store.mark_harnesses_failed

        def marked(*args: object) -> object:
            outcome = mark(*args)
            keep_copy()
            assert uv.preparations(offline=False) == []
            return outcome

        monkeypatch.setattr(life.store, "mark_harnesses_failed", marked)
    if moment == "before-the-start":
        launch = life.runtime._launcher._agent_sdk_factory

        def launched(spec: HarnessLaunchSpec) -> Worker:
            keep_copy()
            return launch(spec)

        monkeypatch.setattr(life.runtime._launcher, "_agent_sdk_factory", launched)
    life.restore()
    life.until(uv.downloads, "the download")
    if moment == "during-it":
        keep_copy()
    uv.finish_downloads()
    life.until(life.all_run, "the end of the first life")
    life.end()
    [killed] = copies
    uv.delete_cache()
    _starts_nothing(lives(killed))
    _starts_manually(killed, uv)


@pytest.mark.parametrize("ending", ["three-attempts", "disk-full"])
def test_a_failed_round_is_an_ordinary_failed_restore(
    tmp_path: Path, lives: Callable[[Path], _Life], life: _Life, uv: FakeUv, ending: str
) -> None:
    uv.finish_downloads(broken=True, **({"text": DISK_FULL} if ending == "disk-full" else {}))
    attempts = 1 if ending == "disk-full" else 3
    category = "磁盘空间不足" if ending == "disk-full" else "网络错误"
    life.restore()
    if attempts == 3:
        life.until(lambda: len(uv.downloads()) == 1, "the first attempt")
        life.until(lambda: "网络错误" in str(life.rows()[0]["error"]), "its failure")
        assert {row["state"] for row in life.rows()} == {"retrying"}
        life.pauses_passed += 31.0
        life.until(lambda: len(uv.downloads()) == 2, "the second attempt")
        life.tick(seconds=0.5)
        life.pauses_passed += 121.0
    life.until(lambda: {row.get("state") for row in life.rows()} == {"failed"}, "the end")
    life.pauses_passed += 10_000.0
    life.tick(seconds=3.0)

    assert len(uv.downloads()) == attempts
    assert life.workers == []
    assert sorted(life.runtime.drain_failed_events()) == ["claude:first", "claude:second"]
    verdicts = [report.verdict for report in life.runtime.drain_readiness_reports()]
    assert verdicts.count("failed") == 2 and set(verdicts) <= {"deferred", "failed"}
    assert states(life.store) == _FAILED
    for reason in _reasons(life.store):
        assert reason is not None and "请手动启动" in reason and reason.endswith(category)
    calls = len(uv.calls())
    life.end()

    following = lives(tmp_path / "home")
    following.restore()
    following.tick(seconds=2.0)
    assert (len(uv.calls()), following.workers) == (calls, [])


def test_the_start_after_the_wait_is_the_only_attempt(
    life: _Life, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[str] = []

    def refuse(spec: HarnessLaunchSpec) -> Worker:
        attempts.append(spec.name)
        raise RuntimeError("credentials are missing")

    monkeypatch.setattr(life.runtime._launcher, "_agent_sdk_factory", refuse)
    life.restore()
    life.until(uv.downloads, "the download")
    uv.finish_downloads()
    life.until(lambda: len(attempts) == 2, "both launches")
    life.tick(seconds=3.0)
    assert sorted(attempts) == ["first", "second"]
    assert {row["state"] for row in life.rows()} == {"failed"}
    assert sorted(life.runtime.drain_failed_events()) == ["claude:first", "claude:second"]
    life.until(lambda: _reasons(life.store) == [None, None], "the end of the download's reason")
    assert states(life.store) == _FAILED


@pytest.mark.parametrize("change", ["stopped", "removed"])
def test_the_success_does_not_undo_what_the_user_did_meanwhile(
    life: _Life, uv: FakeUv, change: str
) -> None:
    life.restore()
    life.until(uv.downloads, "the download")
    if change == "stopped":
        assert life.store.mark_harness_stopped("claude", "first")
    else:
        life.store.remove_harness("claude", "first")
    uv.finish_downloads()
    left = {"second": "running"} if change == "removed" else {"first": "stopped", "second": "running"}
    life.until(lambda: states(life.store) == left, "the stored success of the other agent")
    life.tick(seconds=1.0)
    assert states(life.store) == left
