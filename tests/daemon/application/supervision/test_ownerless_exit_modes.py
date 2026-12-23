"""The ownerless loop's exit mode: own the exit unless the run stops for logout.

Decision record (2026-11-16): ``daemon run`` on an ownerless home must return
to the bootstrap loop after a pure logout, so it cannot claim unconditional
ownership of the process exit.  It also cannot give the exit up entirely: a
non-daemon thread left behind by a dependency keeps an interpreter alive
forever once the loop returns.  ``exit_unless_logout`` therefore owns the exit
for every stop except a pure logout, keeps the close-hang budget for logout
too (exiting beats hanging; the forced exit is the same ``os._exit`` a final
stop uses), and releases the timers once a logout has returned.  The tests run
the real ``run`` finally-block in a child interpreter, since the property under
test is what happens to the process.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import threading
from types import SimpleNamespace

import pytest

from mobe.core.app.application.onboarding.lifecycle.stop_reason import (
    STOP_LOGOUT,
    StopFlags,
)
from mobe.core.app.bootstrap.exit_independence import (
    LOGOUT_STOP_REASON,
    exit_guards_wanted,
    process_exit_owned,
    release_exit_guards_for_logout,
)

from mobe.core.app.application.shutdown import _ShutdownMixin
from mobe.kernel import Logger

_EXIT_CODE_STUCK = 75


def _program(
    *, source: str, wedge: bool, close: str, tail: str,
    owns: bool = False, unless: bool = True, failure: str = "startup",
) -> str:
    close = close.replace("\n", "\n" + " " * 16)
    return textwrap.dedent(
        f"""
        import os, queue, sys, threading, time
        from types import SimpleNamespace
        import mobe.core.app.application.startup as startup
        import mobe.core.app.application.shutdown as shutdown
        from mobe.core.app.application.startup import _StartupMixin
        from mobe.core.app.application.shutdown import _ShutdownMixin
        from mobe.core.app.operations.adapter_removal import service as removals
        from mobe.core.domain.cells.kinds.org import interface as org

        removals.recover_removals = org.start_org_request_mailbox_worker_for_app = lambda *_: None
        startup.TEARDOWN_BUDGETED_SECONDS = 1.0
        shutdown._EXIT_BACKSTOP_SECONDS = 1.5
        if {wedge!r}:
            threading.Thread(target=queue.Queue().get, name="unjoinable").start()

        class Stub(_StartupMixin, _ShutdownMixin):
            _owns_process_exit = {owns!r}
            _exit_unless_logout = {unless!r}
            _lock_stream = None
            _home_guard = SimpleNamespace(claim=lambda: None, close=lambda _t: True)
            node_id = "exit-modes"
            _exit_process = staticmethod(os._exit)
            state_dir = None
            _harnesses = None
            _agent_session_domains = None
            _usage_cache = None
            _restore_error = None
            _autoupdate = SimpleNamespace(start=lambda: None)
            stop_event = threading.Event()
            def _acquire_lock(self):
                if {failure!r} == "startup":
                    raise RuntimeError("synthetic startup error")
            def _noop(self, *args): pass
            _migrate_logs_at_startup = _start_runtime = _start_database_health = _noop
            _start_service_connect = _start_server = _start_mobile_admission = _noop
            _write_pid_file = _start_restore_thread = _noop
            def _startup_step(self, operation, phase): return operation()
            def _serve(self):
                if {failure!r} == "serve":
                    raise RuntimeError("synthetic serving error")
                self._request_stop({source!r})
            def _log(self, *a, **k): pass
            def _log_trace(self, level, event, **fields):
                if event.startswith("daemon.close."):
                    print(event, fields.get("resource"), flush=True)
            def _close(self, *, final=False):
                {close}
                return ()

        stub = Stub()
        stub.stop_policy.note({source!r})
        try:
            stub.run()
        except BaseException as error:
            print("RUN_RAISED", type(error).__name__, flush=True)
        print("RETURNED", flush=True)
        {tail}
        """
    )


def _run(program: str, timeout: float) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            [sys.executable, "-c", program],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None


def test_final_stop_with_a_lingering_non_daemon_thread_leaves_within_budget() -> None:
    result = _run(
        _program(source="signal", wedge=True, close="pass", tail="pass"), timeout=20
    )

    assert result is not None, "a final stop left the process hanging on a thread"
    assert result.returncode == 1, result.stderr[-600:]
    assert "RETURNED" not in result.stdout


def test_the_same_run_without_the_mode_hangs_on_that_thread() -> None:
    program = _program(source="signal", wedge=True, close="pass", tail="pass").replace(
        "_exit_unless_logout = True", "_exit_unless_logout = False"
    )

    assert _run(program, timeout=6) is None, (
        "the injected thread did not wedge the process, so the mode test above "
        "would pass without the mode"
    )


def test_a_pure_logout_returns_to_the_caller_and_releases_the_guards() -> None:
    tail = (
        "time.sleep(2.5); "
        "print('ALIVE', stub._exit_backstop_cancel.is_set(), flush=True)"
    )
    result = _run(
        _program(source="auth-logout", wedge=False, close="pass", tail=tail), timeout=20
    )

    assert result is not None
    assert result.returncode == 0, result.stderr[-600:]
    assert "RETURNED" in result.stdout
    assert "ALIVE True" in result.stdout, (
        "the exit backstop stayed armed after a logout returned to the loop"
    )
    assert "Thread 0x" not in result.stderr, "the stall dump fired after a logout"


@pytest.mark.parametrize(
    ("owns", "unless", "source", "expected_final", "returns"),
    [
        (True, False, "auth-logout", True, False),
        (False, False, "signal", False, True),
        (False, True, "auth-logout", False, True),
        (False, True, "signal", True, False),
    ],
)
def test_run_selects_close_mode_from_process_exit_ownership(
    owns: bool,
    unless: bool,
    source: str,
    expected_final: bool,
    returns: bool,
) -> None:
    result = _run(
        _program(
            source=source,
            wedge=False,
            close="print(f'FINAL={final}', flush=True)",
            tail="pass",
            owns=owns,
            unless=unless,
        ),
        timeout=20,
    )

    assert result is not None
    assert f"FINAL={expected_final}" in result.stdout
    assert ("RETURNED" in result.stdout) is returns


@pytest.mark.parametrize("retry_raises", [False, True])
def test_run_finishes_an_overridden_logout_in_final_mode(retry_raises: bool) -> None:
    close = (
        "print(f'FINAL={final}', flush=True)\n"
        "if not final:\n"
        "    self.stop_policy.note('signal')\n"
        f"    if {retry_raises}:\n"
        "        raise RuntimeError('retry stopped early')"
    )
    result = _run(_program(source="auth-logout", wedge=False, close=close, tail="pass"), timeout=20)

    assert result is not None
    assert [line for line in result.stdout.splitlines() if line.startswith("FINAL=")] == [
        "FINAL=False", "FINAL=True",
    ]
    assert result.returncode == 1


@pytest.mark.parametrize("source", ["ipc-shutdown", "signal", "auth-logout"])
def test_deliberate_stop_reports_incomplete_close_without_failing_exit(source: str) -> None:
    close = "print(f'FINAL={final}', flush=True)\nraise OSError('close failure')"
    result = _run(_program(source=source, wedge=False, close=close, tail="pass", failure=""), timeout=20)

    assert result is not None
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "daemon.close.failed shutdown" in result.stdout
    assert "daemon.close.incomplete" in result.stdout
    assert "FINAL=True" in result.stdout
    assert ("FINAL=False" in result.stdout) is (source == "auth-logout")
    assert "RETURNED" not in result.stdout


@pytest.mark.parametrize("source", ["ipc-shutdown", "signal"])
def test_deliberate_stop_during_logout_finishes_final_close(source: str) -> None:
    close = (
        "print(f'FINAL={final}', flush=True)\n"
        "if not final:\n"
        f"    self._request_stop({source!r})\n"
        "raise OSError('close failure')"
    )
    result = _run(_program(source="auth-logout", wedge=False, close=close, tail="pass", failure=""), timeout=20)

    assert result is not None
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert [line for line in result.stdout.splitlines() if line.startswith("FINAL=")] == [
        "FINAL=False", "FINAL=True",
    ]
    assert result.stdout.count("daemon.close.failed shutdown") == 2
    assert "daemon.close.incomplete" in result.stdout


def test_a_tail_failure_is_also_reported_for_a_deliberate_stop() -> None:
    result = _run(
        _program(source="signal", wedge=False, close="self._home_guard.close = lambda _t: False", tail="pass", failure=""),
        timeout=20,
    )

    assert result is not None
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "daemon.close.failed home-lease" in result.stdout
    assert "daemon.close.incomplete" in result.stdout


def test_shutdown_tail_records_failures_after_the_async_logger_closes(tmp_path, actor_host) -> None:
    logger = Logger.daemon(tmp_path, name="closed-writer", asynchronous=True, actor_host=actor_host)
    logger.info("test.before_close")
    assert logger.close(timeout=5)

    def fail_home_lease() -> None:
        raise RuntimeError("home lease still held")

    app = SimpleNamespace(
        node_id="closed-writer", _logger=logger,
        _log_trace=logger.log, _close_home_lease=fail_home_lease,
        _restore_signal_handlers=lambda _handlers: None,
    )
    errors = _ShutdownMixin._finish_shutdown_and_leave(app, None, owned=False)

    assert len(errors) == 1
    records = [json.loads(line) for line in logger.path.read_text().splitlines()]
    by_event = {record["event"]: record for record in records}
    assert by_event["daemon.close.failed"]["resource"] == "home-lease"
    assert by_event["daemon.close.incomplete"]["detail"] == "close incomplete"
    assert by_event["daemon.exiting"]["owned"] is False


@pytest.mark.parametrize(("source", "failure"), [("home-ownership-lost", ""), ("signal", "serve"), ("ipc-shutdown", "startup")])
def test_unwanted_exit_remains_nonzero(source: str, failure: str) -> None:
    result = _run(
        _program(source=source, wedge=False, close="raise OSError('close failure')", tail="pass", failure=failure),
        timeout=20,
    )

    assert result is not None
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "daemon.close.failed shutdown" in result.stdout


def test_a_logout_whose_teardown_hangs_is_forced_out_like_a_final_stop() -> None:
    result = _run(
        _program(
            source="auth-logout",
            wedge=False,
            close="threading.Event().wait()",
            tail="pass",
        ),
        timeout=20,
    )

    assert result is not None, "a hung logout teardown was not bounded"
    assert result.returncode == _EXIT_CODE_STUCK, result.stderr[-600:]
    assert "RETURNED" not in result.stdout


def test_logout_literal_matches_the_stop_reason_the_loop_compares() -> None:
    assert LOGOUT_STOP_REASON == STOP_LOGOUT


class _App:
    def __init__(self, *, owns: bool, unless: bool, source: str | None) -> None:
        self._owns_process_exit = owns
        self._exit_unless_logout = unless
        self.flags = StopFlags()
        if source is not None:
            self.flags.note(source)

    @property
    def stop_reason(self) -> str:
        return self.flags.reason


@pytest.mark.parametrize(
    ("owns", "unless", "source", "owned", "guards"),
    [
        (False, False, "signal", False, False),
        (True, False, "auth-logout", True, True),
        (False, True, "auth-logout", False, True),
        (False, True, "signal", True, True),
        (False, True, None, True, True),
    ],
)
def test_exit_ownership_truth_table(
    owns: bool, unless: bool, source: str | None, owned: bool, guards: bool
) -> None:
    app = _App(owns=owns, unless=unless, source=source)

    assert process_exit_owned(app) is owned
    assert exit_guards_wanted(app) is guards


def test_a_logout_overridden_by_any_other_stop_owns_the_exit() -> None:
    app = _App(owns=False, unless=True, source="auth-logout")
    app.flags.note("signal")

    assert process_exit_owned(app) is True


def test_a_backstop_that_expired_before_the_logout_release_does_not_exit(monkeypatch) -> None:
    import mobe.core.app.application as application_module
    import mobe.core.app.application.shutdown as shutdown_module

    exits: list[int] = []
    monkeypatch.setattr(shutdown_module.os, "_exit", exits.append)
    monkeypatch.setattr(shutdown_module, "dump_live_threads", lambda **_kwargs: None)

    class Stub:
        _exit_unless_logout = True
        stop_reason = LOGOUT_STOP_REASON
        state_dir = None

        def _log_trace(self, level, event, **fields) -> None:
            del level, event, fields

    stub = Stub()
    real = threading.Lock()

    class ReleaseBeforeTheCommitCheck:
        def __init__(self) -> None:
            self.pending = True

        def __enter__(self):
            if self.pending and threading.current_thread().name == "daemon-exit-backstop":
                self.pending = False
                release_exit_guards_for_logout(stub)
            real.acquire()
            return self

        def __exit__(self, *_exc) -> None:
            real.release()

    stub._exit_backstop_lock = ReleaseBeforeTheCommitCheck()
    started: list[threading.Thread] = []

    class RecordingThread(threading.Thread):
        def start(self) -> None:
            started.append(self)
            super().start()

    monkeypatch.setattr(threading, "Thread", RecordingThread)

    application_module.DaemonApplication._arm_exit_backstop(stub, 0)
    (backstop,) = started
    backstop.join(timeout=30)

    assert not backstop.is_alive()
    assert stub._exit_backstop_cancel.is_set()
    assert exits == [], "an expired backstop exited after the logout had released it"
