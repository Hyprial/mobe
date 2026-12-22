"""The engine guard fails a module that leaves an engine open, and its ledger only shrinks (#1761).

The guard cases run a real pytest session with real native engines in a child
process, so a guard that never counted anything could not pass them.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.ci import check_engine_leaks as gate
from tests.support import engine_guard
from tests.support.engine_guard import threads as engine_threads

ROOT = Path(__file__).resolve().parents[4]
HEAD = "import pytest\nfrom mobe.kernel import create_actor_host\n"
LEAK = HEAD + "def test_leaves_one_open():\n    create_actor_host()\n"
CLOSED = HEAD + "def test_closes():\n    assert create_actor_host().shutdown()\n"
MODULE_OWNED = HEAD + """
from tests.support.actor_hosts import module_actor_host_registry, new_actor_host

@pytest.fixture(scope="module")
def shared():
    host = create_actor_host()
    yield host
    assert host.shutdown()

def test_first(shared):
    new_actor_host()

def test_second(shared):
    module_actor_host_registry().host_for("probe")
"""
DROPPED = """
import gc
from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.engine.off_turn_release import release_off_turn
from tests.support.actor_hosts import module_actor_host_registry
from mobe.core.app.actor_custody import standalone_actor_host_registry

class Owner:
    def __init__(self, fallback):
        self.custody = ActorHostCustody(owner="probe", fallback=fallback)
        self.custody.host

    def close(self):
        assert self.custody.shutdown()

    def __del__(self):
        release_off_turn(self.close)

"""
CLOSED_BY_FINALIZER = DROPPED + """
def test_drops_an_owner_it_never_closed():
    Owner(standalone_actor_host_registry)
    gc.collect()
"""
KEPT_UNTIL_THE_COUNT = DROPPED + """
KEPT = []

def test_keeps_an_owner_it_never_closed():
    KEPT.append(Owner(standalone_actor_host_registry))
"""
OWNER_CLOSED = DROPPED + """
def test_closes_the_owner_before_it_is_dropped():
    owner = Owner(standalone_actor_host_registry)
    owner.close()
    del owner
    gc.collect()
"""
MODULE_HOST_CLOSED_EARLY = DROPPED + """
def test_drops_an_owner_that_borrows_a_module_host():
    Owner(module_actor_host_registry)
    gc.collect()
"""

MODULE_HOST_CLOSED_BY_A_FINALIZER_MEANWHILE = DROPPED + """
import threading
from tests.support.engine_guard import own_for_module

started, closing, closed = threading.Event(), threading.Event(), threading.Event()

class SlowOwner(Owner):
    def close(self):
        started.set()
        assert closing.wait(10)
        super().close()
        closed.set()

class ClosesFirst:
    def shutdown(self, timeout):
        closing.set()
        return closed.wait(10)

def test_drops_an_owner_whose_finalizer_overlaps_the_module_close():
    owners = [SlowOwner(module_actor_host_registry)]
    own_for_module(ClosesFirst())
    dropper = threading.Thread(target=owners.clear)
    dropper.start()
    dropper.join()
    assert started.wait(10)
"""
IGNORES_THE_LIMIT = """
import threading
from tests.support import engine_guard

engine_guard.CLOSE_SECONDS = 0.1
engine_guard.LATE_SECONDS = 0.1
engine_guard.SLOW_SECONDS = 0.2
engine_guard.TOTAL_SECONDS = {total}
lock = threading.Lock()
lock.acquire()

class WaitsForALock:
    def __init__(self, host):
        self.host = host

    def shutdown(self, timeout):
        wait_for_the_registry_lock()
        return self.host.shutdown(5.0)

def wait_for_the_registry_lock():
    with lock:
        pass

class ReleasesLater:
    def shutdown(self, timeout):
        timer = threading.Timer({held}, lock.release)
        timer.daemon = True
        timer.start()
        return True

def test_lends_a_host():
    from mobe.kernel import create_actor_host
    engine_guard.own_for_module(WaitsForALock(create_actor_host()))
    engine_guard.own_for_module(ReleasesLater())
"""
HELD_HOST = """
import threading
import time
from tests.support import engine_guard

engine_guard.CLOSE_SECONDS = {limit}
engine_guard.SLOW_SECONDS = 0.2

class Held:
    def __init__(self, host):
        self.host = host

    def shutdown(self, timeout):
        return hold_the_close(self.host, timeout)

def hold_the_close(host, timeout):
    time.sleep(min(timeout, {needs}))
    return timeout >= {needs} and host.shutdown(timeout)

def test_lends_a_host():
    from mobe.kernel import create_actor_host
    engine_guard.own_for_module(Held(create_actor_host()))
"""
MANY_IDLE_WORKERS = """
import os
import sys
import threading
import time

from mobe.core.engine.effects import EffectLane
from tests.support import engine_guard
from tests.support.turn_guard import TurnGuard

if wrapped:
    TurnGuard(engine_guard.ROOT).install()

engine_guard.SLOW_SECONDS = 0.2
engine_guard.SECOND_LOOK_SECONDS = 0.6
private_name = "synthetic-private-name"
reported = threading.Event()
waiting_elsewhere = threading.Event()
elsewhere = threading.Condition()
write = os.write
reports = 0


def observe_write(fd, data):
    global reports
    written = write(fd, data)
    if data.startswith(b"engine guard: test_many.py is still closing its engines"):
        reports += 1
        if reports == 2:
            reported.set()
    return written


def busy_elsewhere():
    with elsewhere:
        waiting_elsewhere.set()
        elsewhere.wait(20)


class Held:
    def shutdown(self, timeout):
        try:
            assert reported.wait(15), f"expected two reports, saw {reports}"
        finally:
            with elsewhere:
                elsewhere.notify()
            lane._condition.release()
        assert lane.close(timeout)
        return True


def test_starts_more_idle_workers_than_faulthandler_shows():
    global lane
    os.write = observe_write
    threading.Thread(target=busy_elsewhere, name=private_name, daemon=True).start()
    assert waiting_elsewhere.wait(15)
    with elsewhere:
        assert len(elsewhere._waiters) == 1
    lane = EffectLane(name=private_name, execute=print, complete=print, workers=100)
    condition = lane._condition
    deadline = time.monotonic() + 15
    while True:
        condition.acquire()
        if len(condition._waiters) == len(lane._threads):
            break
        condition.release()
        assert time.monotonic() < deadline
        time.sleep(0)
    blocked = threading.Thread(target=lane._take_request, name=private_name, daemon=True)
    blocked.start()
    while sys._current_frames()[blocked.ident].f_code is not threading.Condition.__enter__.__code__:
        assert time.monotonic() < deadline
        time.sleep(0)
    engine_guard.own_for_module(Held())
"""


def _session(
    tmp_path: Path, files: dict[str, str], allowed: dict[str, int] | None = None, *options: str
):
    (tmp_path / "conftest.py").write_text(
        "from tests.support.engine_guard import configure\n"
        f"def pytest_configure(config):\n    configure(config, allowed={allowed or {}!r})\n"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    environment = {k: v for k, v in os.environ.items() if k != "MOBE_ENGINE_GUARD_REPORT"}
    environment["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *options, *sorted(files)],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60,
    )


def test_a_module_that_leaves_an_engine_open_fails_and_the_next_one_does_not(tmp_path: Path) -> None:
    result = _session(tmp_path, {"test_a_leak.py": LEAK, "test_b_closed.py": CLOSED})
    assert result.returncode == 1, result.stdout
    assert "test_a_leak.py left 1 actor engine(s) without a successful shutdown (allowed: 0)" in result.stdout
    assert "2 passed, 1 error" in result.stdout


def test_closed_and_module_owned_engines_pass(tmp_path: Path) -> None:
    result = _session(tmp_path, {"test_closed.py": CLOSED, "test_owned.py": MODULE_OWNED})
    assert result.returncode == 0, result.stdout
    assert "3 passed" in result.stdout


@pytest.mark.parametrize(("allowance", "code"), [(1, 1), (2, 0)])
def test_a_listed_module_fails_only_above_its_count(tmp_path: Path, allowance: int, code: int) -> None:
    text = LEAK + "def test_leaves_another_open():\n    create_actor_host()\n"
    result = _session(tmp_path, {"test_listed.py": text}, {"test_listed.py": allowance})
    assert result.returncode == code, result.stdout


@pytest.mark.parametrize("text", [CLOSED_BY_FINALIZER, KEPT_UNTIL_THE_COUNT])
def test_a_finalizer_is_not_a_close_whenever_it_runs(tmp_path: Path, text: str) -> None:
    result = _session(tmp_path, {"test_dropped.py": text})
    assert result.returncode == 1, result.stdout
    assert "test_dropped.py left 1 actor engine(s) without a successful shutdown" in result.stdout


@pytest.mark.parametrize("text", [OWNER_CLOSED, MODULE_HOST_CLOSED_EARLY, MODULE_HOST_CLOSED_BY_A_FINALIZER_MEANWHILE])
def test_a_finalizer_after_or_for_a_real_owner_is_no_leak(tmp_path: Path, text: str) -> None:
    result = _session(tmp_path, {"test_owned.py": text})
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("workers", [(), ("-n", "1")])
def test_a_quick_close_reports_its_time_and_no_stacks(tmp_path: Path, workers: tuple[str, ...]) -> None:
    result = _session(tmp_path, {"test_owned.py": MODULE_OWNED}, None, *workers)
    assert result.returncode == 0, result.stdout
    assert "engine guard: closed the hosts of 1 module(s); slowest close 0." in result.stdout
    assert "Timeout" not in result.stderr
    assert "is still closing its engines" not in result.stderr


@pytest.mark.parametrize("workers", [(), ("-n", "1")])
def test_a_slow_close_passes_and_shows_the_threads(tmp_path: Path, workers: tuple[str, ...]) -> None:
    text = HELD_HOST.format(limit=20.0, needs=0.6)
    result = _session(tmp_path, {"test_slow.py": text}, None, *workers)
    assert result.returncode == 0, result.stdout
    assert "WARNING: test_slow.py took 0." in result.stdout
    assert "in hold_the_close" in result.stderr


@pytest.mark.parametrize("wrapped", [False, True], ids=["stdlib", "turn-guard"])
def test_the_closing_thread_is_shown_twice_however_many_workers_are_idle(tmp_path: Path, wrapped: bool) -> None:
    result = _session(tmp_path, {"test_many.py": f"wrapped = {wrapped!r}\n{MANY_IDLE_WORKERS}"})
    assert result.returncode == 0, result.stdout + result.stderr
    marker = "engine guard: test_many.py is still closing its engines"
    reports = result.stderr.split(marker)[1:]
    assert len(reports) == 2, result.stderr
    assert "synthetic-private-name" not in result.stdout + result.stderr
    for report in reports:
        assert len((marker + report).encode()) <= 32 * 1024
        assert "100 of them idle" in report, report
        assert "[thread report truncated]" not in report
        threads = report.split("\nThread ")
        closing = threads[1].splitlines()
        assert closing[0] == "closing (1 thread)"
        assert any(line.endswith("in shutdown") for line in closing)
        assert any(line.endswith("in <module>") for line in closing)
        assert closing[-1].endswith("in _run_module_as_main")
        other = [stack for stack in threads if stack.startswith("other ")]
        elsewhere, = (stack for stack in other if "in busy_elsewhere\n" in stack)
        assert "in wait\n" in elsewhere
        assert sum(stack.count("in _take_request") for stack in other) == 1
        assert "in __enter__" in next(stack for stack in other if "in _take_request" in stack)
        assert threads[-1].startswith("idle (100 threads)\n")
        assert "in _take_request" in threads[-1]


def test_a_notified_worker_has_a_separate_idle_stack() -> None:
    from mobe.core.engine.effects import EffectLane

    lane = EffectLane(name="probe", execute=print, complete=print, workers=2)
    condition = lane._condition
    deadline = time.monotonic() + 5
    try:
        while True:
            with condition:
                if len(condition._waiters) == 2:
                    break
            assert time.monotonic() < deadline, "workers did not enter Condition.wait"
            time.sleep(0)
        with condition:
            condition.notify()
            while True:
                frames = sys._current_frames()
                stacks = [frames[thread.ident] for thread in lane._threads]
                if all(engine_threads._idle(frame) for frame in stacks) and stacks[0].f_lineno != stacks[1].f_lineno:
                    break
                assert time.monotonic() < deadline, "notified worker did not try to reacquire the condition"
                time.sleep(0)
            assert all(frame.f_back is not None and not engine_threads._idle(frame.f_back) for frame in stacks)
            report = engine_threads.describe_threads(threading.get_ident()).decode()
        assert "2 of them idle" in report
        idle = report.split("\nThread idle (1 thread)\n")[1:]
        assert len(idle) == 2
        assert all("in wait\n" in stack and "in _take_request\n" in stack for stack in idle)
        assert all("\nThread other " not in stack for stack in idle)
    finally:
        assert lane.close(5)


def test_a_large_report_is_capped_and_keeps_both_priority_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    def frames(depth):
        return frames(depth - 1) if depth else sys._getframe()

    namespace = {"frames": frames}
    exec(compile("def deep():\n    return frames(300)", "界" * 300 + ".py", "exec"), namespace)
    deep = namespace["deep"]()
    monkeypatch.setattr(engine_threads, "sys", SimpleNamespace(_current_frames=lambda: {1: deep, 2: deep, 3: deep, 4: deep}))
    monkeypatch.setattr(engine_threads, "threading", SimpleNamespace(
        get_ident=lambda: 5, main_thread=lambda: SimpleNamespace(ident=2),
        enumerate=list, Condition=threading.Condition,
    ))
    report = engine_threads.describe_threads(1)
    data = report.encode() if isinstance(report, str) else report
    assert len(data) <= 32 * 1024
    text = data.decode()
    assert text.index("0 of them idle") < text.index("Thread closing") < text.index("Thread main")
    assert text.split("Thread main (1 thread)\n", 1)[1].startswith('  File "')
    assert text.endswith("[thread report truncated]\n")


def _record_timers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(engine_guard, "faulthandler", SimpleNamespace(
        dump_traceback_later=lambda *args, **kwargs: calls.append("armed"),
        cancel_dump_traceback_later=lambda: calls.append("canceled"),
    ))
    return calls


def test_a_start_failure_cancels_the_armed_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_timers(monkeypatch)
    watch = engine_guard._StallWatch(2, "probe.py")

    def fail():
        raise RuntimeError("start failed")

    monkeypatch.setattr(watch._watcher, "start", fail)
    with pytest.raises(RuntimeError, match="start failed"), watch:
        pytest.fail("the guard body ran")
    assert not calls or calls == ["armed", "canceled"]


def test_an_interrupted_join_cancels_the_armed_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_timers(monkeypatch)
    watch = engine_guard._StallWatch(2, "probe.py")

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt), watch:
        monkeypatch.setattr(watch._watcher, "join", interrupted)
    assert calls == ["armed", "canceled"]


def test_a_blocked_report_does_not_hold_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_timers(monkeypatch)
    writing, release, finished = threading.Event(), threading.Event(), threading.Event()
    watch = engine_guard._StallWatch(2, "probe.py")

    def block(fd, data):
        writing.set()
        assert release.wait(10)
        return len(data)

    monkeypatch.setattr(engine_guard, "SLOW_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "os", SimpleNamespace(dup=os.dup, close=os.close, write=block))

    def close():
        with watch:
            assert writing.wait(5)
        finished.set()

    closer = threading.Thread(target=close)
    closer.start()
    try:
        assert finished.wait(2), "teardown is waiting for the diagnostic write"
        assert calls == ["armed", "canceled"]
    finally:
        release.set()
        closer.join(5)
        watch._watcher.join(5)


def test_a_full_pipe_allows_only_one_watcher_until_drained(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_timers(monkeypatch)
    reader, writer = os.pipe()
    descriptors: set[int] = set()
    writing = threading.Event()
    watches = []
    report = b"engine guard: test report\n"

    def duplicate(fd):
        duplicate_fd = os.dup(fd)
        descriptors.add(duplicate_fd)
        return duplicate_fd

    def close(fd):
        os.close(fd)
        descriptors.remove(fd)

    def write(fd, data):
        writing.set()
        return os.write(fd, data)

    def start_slow_close():
        writing.clear()
        watch = engine_guard._StallWatch(writer, "probe.py")
        watches.append(watch)
        with watch:
            if watch._watcher.ident is not None:
                assert writing.wait(5), "watcher never tried to write"
        return watch

    monkeypatch.setattr(engine_guard, "SLOW_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "describe_threads", lambda *args: report)
    monkeypatch.setattr(engine_guard, "os", SimpleNamespace(dup=duplicate, close=close, write=write))
    try:
        os.set_blocking(writer, False)
        filled = 0
        for chunk in (b"x" * 4096, b"x"):
            while True:
                try:
                    written = os.write(writer, chunk)
                except BlockingIOError:
                    break
                if written == 0:
                    break
                filled += written
        os.set_blocking(writer, True)
        assert filled > 0
        for _ in range(4):
            start_slow_close()
        assert (sum(watch._watcher.is_alive() for watch in watches), len(descriptors)) == (1, 1)
        assert sum(watch._watcher.ident is not None for watch in watches) == 1
        assert calls == ["armed", "canceled"] * 4

        while filled:
            filled -= len(os.read(reader, filled))
        watches[0]._watcher.join(5)
        assert not watches[0]._watcher.is_alive()
        assert not descriptors
        assert os.read(reader, len(report)) == report

        recovered = start_slow_close()
        assert recovered._watcher.ident is not None
        recovered._watcher.join(5)
        assert not recovered._watcher.is_alive()
        assert os.read(reader, len(report)) == report
        assert calls == ["armed", "canceled"] * 5
    finally:
        os.close(reader)
        os.close(writer)
        for watch in watches:
            if watch._watcher.ident is not None:
                watch._watcher.join(5)


@pytest.mark.parametrize("error", [errno.EPIPE, errno.EBADF])
def test_a_closed_stderr_ends_the_watcher_quietly(monkeypatch: pytest.MonkeyPatch, error: int) -> None:
    _record_timers(monkeypatch)
    attempted, exceptions = [], []

    def fail(fd, data):
        attempted.append(error)
        raise OSError(error, "closed stderr")

    monkeypatch.setattr(engine_guard, "SLOW_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "SECOND_LOOK_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "os", SimpleNamespace(dup=os.dup, close=os.close, write=fail))
    monkeypatch.setattr(threading, "excepthook", lambda args: exceptions.append(args.exc_value))
    watch = engine_guard._StallWatch(2, "probe.py")
    with watch:
        watch._watcher.join(5)
    assert attempted == [error]
    assert exceptions == []


def test_a_formatter_error_only_reports_its_type_and_allows_the_second_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record_timers(monkeypatch)
    output, exceptions = [], []
    attempts = 0

    def format_threads(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ValueError("synthetic-private-message")
        return b"second look\n"

    def write(fd, data):
        output.append(data)
        return len(data)

    monkeypatch.setattr(engine_guard, "SLOW_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "SECOND_LOOK_SECONDS", 0)
    monkeypatch.setattr(engine_guard, "describe_threads", format_threads)
    monkeypatch.setattr(engine_guard, "os", SimpleNamespace(dup=os.dup, close=os.close, write=write))
    monkeypatch.setattr(threading, "excepthook", lambda args: exceptions.append(args.exc_value))
    watch = engine_guard._StallWatch(2, "probe.py")
    with watch:
        watch._watcher.join(5)
    assert output == [b"engine guard: thread report failed (ValueError)\n", b"second look\n"]
    assert exceptions == []


def test_a_stuck_close_still_fails_and_shows_the_threads(tmp_path: Path) -> None:
    text = HELD_HOST.format(limit=0.5, needs=60.0)
    result = _session(tmp_path, {"test_stuck.py": text})
    assert result.returncode == 1, result.stdout
    assert "test_stuck.py left 1 actor engine(s) without a successful shutdown" in result.stdout
    assert "slowest close of a module host: 0.5" in result.stdout
    assert "in hold_the_close" in result.stderr


@pytest.mark.parametrize("workers", [(), ("-n", "1")])
def test_a_close_that_ignores_its_limit_and_returns_late_fails(
    tmp_path: Path, workers: tuple[str, ...]
) -> None:
    text = IGNORES_THE_LIMIT.format(held=1.0, total=20.0)
    result = _session(tmp_path, {"test_deaf.py": text}, {"test_deaf.py": 5}, *workers)
    assert result.returncode == 1, result.stdout
    assert "test_deaf.py: 1 module host(s) returned from shutdown long after the limit" in result.stdout
    assert "in wait_for_the_registry_lock" in result.stderr


@pytest.mark.parametrize("workers", [(), ("-n", "1", "--max-worker-restart=0")])
def test_a_close_that_never_returns_ends_the_process_and_leaves_the_stack(
    tmp_path: Path, workers: tuple[str, ...]
) -> None:
    text = IGNORES_THE_LIMIT.format(held=300.0, total=1.5)
    result = _session(tmp_path, {"test_deaf.py": text}, None, *workers)
    assert result.returncode != 0, result.stdout
    assert "engine guard: test_deaf.py is still closing its engines" in result.stderr
    assert result.stderr.count("in wait_for_the_registry_lock") == 2
    assert not workers or "crashed while running 'test_deaf.py::test_lends_a_host'" in result.stdout


def test_a_listed_module_that_is_clean_fails_until_its_row_is_deleted(tmp_path: Path) -> None:
    result = _session(tmp_path, {"test_closed.py": CLOSED}, {"test_closed.py": 2})
    assert result.returncode == 1, result.stdout
    assert "test_closed.py is listed with 2 actor engine(s) but leaves none" in result.stdout


@pytest.mark.parametrize("options", [("-k", "closes"), ()])
def test_a_partial_run_does_not_call_a_listed_module_clean(tmp_path: Path, options: tuple[str, ...]) -> None:
    other = "def test_leaves_one_open():\n    create_actor_host()\n" if options else (
        "def test_skipped_here():\n    pytest.skip('not on this host')\n"
    )
    result = _session(tmp_path, {"test_listed.py": CLOSED + other}, {"test_listed.py": 1}, *options)
    assert result.returncode == 0, result.stdout


@pytest.fixture
def repository(tmp_path: Path):
    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *arguments],
            cwd=tmp_path, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def write(rows: dict[str, object]) -> None:
        for module in rows:
            (tmp_path / module).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / module).touch()
        (tmp_path / gate.LEDGER).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / gate.LEDGER).write_text(json.dumps({"modules": rows}))

    def commit() -> str:
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "x")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    return tmp_path, write, commit


def _check(root: Path, base: str) -> int:
    return gate.main(["--base-ref", base], root=root)


def test_the_ledger_may_shrink_but_not_grow(repository) -> None:
    root, write, commit = repository
    empty = commit()
    write({"tests/test_a.py": 2, "tests/test_b.py": 1})
    assert _check(root, empty) == 0
    base = commit()
    assert _check(root, base) == 0
    write({"tests/test_a.py": 1})
    assert _check(root, base) == 0
    write({"tests/test_a.py": 3, "tests/test_b.py": 1})
    assert _check(root, base) == 1
    write({"tests/test_a.py": 2, "tests/test_c.py": 1})
    assert _check(root, base) == 1


def test_a_bad_ledger_or_base_is_refused(repository) -> None:
    root, write, commit = repository
    write({"tests/test_a.py": 1})
    base = commit()
    assert _check(root, "0" * 40) == 1
    assert _check(root, base[:12]) == 1
    (root / "tests/test_a.py").unlink()
    assert _check(root, base) == 1
    for count in (0, True, "1"):
        write({"tests/test_a.py": count})
        assert _check(root, base) == 1


def test_the_static_job_checks_the_ledger_against_the_base() -> None:
    text = (ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    static = text.split("\n  static:", 1)[1].split("\n  pytest:", 1)[0]
    assert "scripts/ci/check_engine_leaks.py" in static
    assert '--base-ref "${ENGINE_LEAKS_BASE_SHA}"' in static
