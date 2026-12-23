"""Host ready budget per driver, the slow-start notice and a host that ends on its own."""

from __future__ import annotations

import io
import os
import queue
import subprocess
import sys
import threading
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from mobe.gui.backend import lifecycle
from mobe.gui.backend import source as backend_source
from mobe.gui.errors import GuiError
from tests.shell.gui.backend.test_source_session import (
    GRANT,
    MOCK_TOKEN,
    FakeProcess,
    _plan,
    _ready_line,
    _Response,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _LateLines:
    """A captured stream that delivers one line once the fake clock reaches ``at``."""

    def __init__(self, clock: _Clock, at: float | None, line: str = "") -> None:
        self.clock = clock
        self.at = at
        self.line = line

    def get(self, timeout: float | None = None) -> Any:
        if self.at is not None and self.clock.now >= self.at:
            return self.line
        raise queue.Empty


def _start_with_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    driver: str,
    announce_at: float | None,
    notices: list[float],
) -> _Clock:
    plan = _plan(tmp_path, driver=driver)
    clock = _Clock()

    def spawn(active, argv, *, name, **kwargs):
        lines: Any
        if name == "contract-mock":
            lines = queue.Queue()
            lines.put(("endpoint", "endpoint: http://127.0.0.1:4519/daemon/request/<method>\n"))
            lines.put(("token", MOCK_TOKEN))
        else:
            lines = _LateLines(clock, announce_at, _ready_line(active))
        return lifecycle.GuiChild(name, FakeProcess(301), None, lines)

    monkeypatch.setattr(lifecycle.process, "_spawn_captured", spawn)
    monkeypatch.setattr(backend_source, "generate_launch_grant", lambda: GRANT)
    session = lifecycle.start_session(
        plan,
        run_build=lambda *args, **kwargs: None,
        wait_for_http=lambda *args, **kwargs: None,
        terminate_child=lambda child: None,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        urlopen=lambda url, timeout: _Response(
            {"ok": True, "dataMode": "hosted", "assets": "installed", "assetsVerified": True}
        ),
        on_backend_wait=lambda: notices.append(clock.now),
        popen=lambda *args, **kwargs: pytest.fail("fake Popen must not be used"),
    )
    session.stop()
    return clock


def test_a_slow_host_start_is_announced_exactly_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    notices: list[float] = []

    clock = _start_with_host(
        monkeypatch, tmp_path, driver="daemon", announce_at=40.0, notices=notices
    )

    assert 40.0 <= clock.now < 40.5
    assert len(notices) == 1 and 5.0 <= notices[0] < 5.5


def test_a_fast_host_start_is_not_announced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    notices: list[float] = []

    _start_with_host(monkeypatch, tmp_path, driver="daemon", announce_at=1.0, notices=notices)

    assert notices == []


def test_a_daemon_host_waits_for_the_sixty_second_budget_and_the_mock_host_for_thirty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    notices: list[float] = []

    clock = _start_with_host(
        monkeypatch, tmp_path / "daemon", driver="daemon", announce_at=59.0, notices=notices
    )
    assert 59.0 <= clock.now < 59.5

    with pytest.raises(GuiError) as caught:
        _start_with_host(
            monkeypatch, tmp_path / "mock", driver="contract-mock", announce_at=59.0, notices=[]
        )
    assert caught.value.code == "GUI_READY_TIMEOUT"
    assert caught.value.data["stages_seconds"]["failed"] < 31.0


WATCHER_SCRIPT = f"""
import sys
print(sys.argv[1], flush=True)
print('{{"event":"watcher_failed","detail":"bearer={MOCK_TOKEN} grant={GRANT}"}}', flush=True)
sys.exit(3)
"""


def _scripted_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    script: str,
    reports: list[tuple[int, str]],
) -> tuple[Any, Any]:
    base = _plan(tmp_path, driver="daemon")
    ready = _ready_line(base)
    plan = replace(base, frontend_argv=(sys.executable, "-c", script, ready))
    plan.project.home.mkdir(parents=True)
    monkeypatch.setattr(backend_source, "generate_launch_grant", lambda: GRANT)
    real_spawn = lifecycle.process._spawn_captured

    def spawn(active, argv, **kwargs):
        child = real_spawn(active, argv, **kwargs)
        child.redactions.add(MOCK_TOKEN)
        return child

    monkeypatch.setattr(lifecycle.process, "_spawn_captured", spawn)
    session = lifecycle.start_session(
        plan,
        run_build=lambda *args, **kwargs: None,
        wait_for_http=lambda *args, **kwargs: None,
        urlopen=lambda url, timeout: _Response(
            {"ok": True, "dataMode": "hosted", "assets": "installed", "assetsVerified": True}
        ),
        popen=subprocess.Popen,
        on_host_exit=lambda code, tail: reports.append((code, tail)),
    )
    return plan, session


def test_a_host_that_exits_after_its_ready_line_returns_its_status_and_is_explained(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reports: list[tuple[int, str]] = []
    plan, session = _scripted_session(monkeypatch, tmp_path, WATCHER_SCRIPT, reports)
    try:
        assert session.wait() == 3
        assert (plan.runtime_dir / "host.log").exists()
    finally:
        session.stop()

    assert len(reports) == 1
    code, tail = reports[0]
    assert code == 3
    assert "watcher_failed" in tail
    assert MOCK_TOKEN not in tail and GRANT not in tail
    assert not (plan.runtime_dir / "host.log").exists()


def test_a_host_that_exits_zero_is_not_explained(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reports: list[tuple[int, str]] = []
    script = "import sys\nprint(sys.argv[1], flush=True)\nsys.exit(0)\n"
    _plan_, session = _scripted_session(monkeypatch, tmp_path, script, reports)
    try:
        assert session.wait() == 0
    finally:
        session.stop()

    assert reports == []


def test_a_user_stop_while_the_host_runs_is_not_explained(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reports: list[tuple[int, str]] = []
    script = "import sys, time\nprint(sys.argv[1], flush=True)\ntime.sleep(60)\n"
    _plan_, session = _scripted_session(monkeypatch, tmp_path, script, reports)

    def interrupted(_: float) -> None:
        raise KeyboardInterrupt

    try:
        with pytest.raises(KeyboardInterrupt):
            session.wait(sleep=interrupted)
    finally:
        session.stop()

    assert reports == []


def test_a_host_that_ends_cleanly_is_not_an_error(tmp_path: Path) -> None:
    session = lifecycle.GuiSession(
        plan=_plan(tmp_path, driver="daemon"),
        frontend=lifecycle.GuiChild("frontend", FakeProcess(302, 0), None),
        backend=None,
    )

    assert session.wait(sleep=lambda _: None) == 0


@pytest.fixture(params=["host", "mock"])
def captured_readiness(request: pytest.FixtureRequest, tmp_path: Path):
    mock = request.param == "mock"
    plan = _plan(tmp_path, driver="contract-mock" if mock else "daemon")
    if mock:
        ready = (
            "endpoint: http://127.0.0.1:4519/daemon/request/<method>\n"
            f"{backend_source.MOCK_TOKEN_PREFIX}{MOCK_TOKEN}"
        )
        wait = partial(lifecycle._wait_for_mock, plan)
        expected = backend_source.mock_authority("http://127.0.0.1:4519", MOCK_TOKEN, plan)
        error = "the Contract Mock exited before publishing its private endpoint"
    else:
        ready = _ready_line(plan)

        def wait(child, **kwargs):
            return lifecycle._wait_for_host_ready(child, str, **kwargs)

        expected = ready
        error = "the GUI host exited before its readiness line"
    return plan, mock, ready, wait, expected, error


@pytest.mark.parametrize("ready", [True, False])
def test_readiness_after_child_and_reader_have_exited(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, captured_readiness, ready: bool
) -> None:
    plan, mock, output, wait, expected, error = captured_readiness
    reader_done = threading.Event()
    read = lifecycle.process._read_captured

    def read_and_signal(*args):
        read(*args)
        reader_done.set()

    monkeypatch.setattr(lifecycle.process, "_read_captured", read_and_signal)
    log = tmp_path / "child.log"
    child = lifecycle.process._spawn_captured(
        plan,
        (sys.executable, "-c", "import sys; print(sys.argv[1]); sys.exit(7)", output if ready else "startup failed"),
        name="contract-mock" if mock else "frontend",
        env=os.environ,
        cwd=tmp_path,
        log_path=log,
        popen=subprocess.Popen,
        mock_capture=mock,
    )
    assert child.process.wait(timeout=5) == 7
    assert reader_done.wait(5)
    clock = _Clock()
    if ready:
        assert wait(child, sleep=clock.sleep, monotonic=clock.monotonic) == expected
    else:
        with pytest.raises(GuiError) as caught:
            wait(child, sleep=clock.sleep, monotonic=clock.monotonic)
        assert caught.value.code == "GUI_START_FAILED"
        assert str(caught.value) == error
        assert caught.value.data["exit_code"] == 7
        assert log.read_text(encoding="utf-8") == "startup failed\n"
    assert clock.now == 0
    assert child.process.stdout.closed


def test_exited_child_can_receive_readiness_before_reader_eof(captured_readiness) -> None:
    _, mock, ready, wait, expected, _ = captured_readiness
    clock = _Clock()
    if mock:
        endpoint_line, token_line = ready.splitlines()
        token = token_line.removeprefix(backend_source.MOCK_TOKEN_PREFIX)
        output = iter((("endpoint", endpoint_line), ("token", token)))
    else:
        output = iter(("startup message", ready))

    class ReaderInFlight:
        def qsize(self) -> int:
            return 0

        def get(self, *, timeout: float):
            assert timeout > 0
            clock.sleep(min(timeout, 0.9))
            if timeout < 0.9:
                raise queue.Empty
            return next(output)

    child = lifecycle.GuiChild("child", FakeProcess(301, 0), None, ReaderInFlight())
    assert wait(child, sleep=clock.sleep, monotonic=clock.monotonic) == expected


@pytest.mark.parametrize("announces", [True, False])
def test_exited_child_drains_only_queued_output_after_a_stall(captured_readiness, announces: bool) -> None:
    _, mock, ready, wait, expected, error = captured_readiness
    clock = _Clock()
    exited = False
    noise = ("other", "still open") if mock else "still open"

    def monotonic() -> float:
        now = clock.now
        if exited and now == 0:
            clock.now = 3.0
        return now

    class ExitedChild(FakeProcess):
        def poll(self) -> int:
            nonlocal exited
            exited = True
            return 7

    class InheritedPipe(queue.Queue):
        reads = 0

        def get(self, *, timeout: float):
            assert timeout == 0
            self.reads += 1
            assert self.reads <= queued
            item = super().get(timeout=timeout)
            self.put(noise)
            return item

    lines = InheritedPipe()
    lines.put(noise)
    if announces and mock:
        endpoint, token = ready.splitlines()
        lines.put(("endpoint", endpoint))
        lines.put(("token", token.removeprefix(backend_source.MOCK_TOKEN_PREFIX)))
    elif announces:
        lines.put(ready)
    queued = lines.qsize()
    child = lifecycle.GuiChild("child", ExitedChild(301), None, lines)
    if announces:
        assert wait(child, sleep=clock.sleep, monotonic=monotonic) == expected
    else:
        with pytest.raises(GuiError) as caught:
            wait(child, sleep=clock.sleep, monotonic=monotonic)
        assert caught.value.code == "GUI_START_FAILED"
        assert str(caught.value) == error
        assert caught.value.data["exit_code"] == 7
    assert lines.reads == queued
    assert clock.now == 3.0


@pytest.mark.parametrize("remaining", [0.02, 10.0])
@pytest.mark.parametrize("keeps_writing", [False, True])
def test_exited_child_drain_is_bounded_without_eof(
    captured_readiness, remaining: float, keeps_writing: bool
) -> None:
    """Model an inherited output pipe that remains open after the child exits."""
    _, mock, _, wait, _, error = captured_readiness
    clock = _Clock()
    budget = 60.0 if mock else 30.0

    class ExitsNearDeadline(FakeProcess):
        def poll(self) -> int:
            clock.now = max(clock.now, budget - remaining)
            return 9

    class OpenPipe:
        def qsize(self) -> int:
            return 0

        def get(self, *, timeout: float):
            assert 0 < timeout <= min(remaining, 2.0) + 1e-8
            clock.sleep(min(timeout, 0.01) if keeps_writing else timeout)
            if keeps_writing:
                return ("other", "still open") if mock else "still open"
            raise queue.Empty

    child = lifecycle.GuiChild("child", ExitsNearDeadline(301), None, OpenPipe())
    with pytest.raises(GuiError) as caught:
        wait(child, sleep=clock.sleep, monotonic=clock.monotonic)
    assert caught.value.code == "GUI_START_FAILED"
    assert str(caught.value) == error
    assert caught.value.data["exit_code"] == 9
    assert clock.now - (budget - remaining) == pytest.approx(min(remaining, 2.0))


@pytest.mark.parametrize("close_error", [False, True])
def test_reader_closes_stream_before_publishing_eof(close_error: bool) -> None:
    """An already-closed stream may reject a concurrent close with ValueError."""
    class Stream(io.StringIO):
        def close(self) -> None:
            super().close()
            if close_error:
                raise ValueError("stream already closed")

    stream = Stream("output\n")
    lines: queue.Queue[Any] = queue.Queue()
    log = io.StringIO()
    lifecycle.process._read_captured(stream, lines, log, False, set())
    assert lines.get_nowait() == "output\n"
    assert lines.get_nowait() is lifecycle._EOF
    assert stream.closed and log.closed
