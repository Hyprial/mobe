from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from mobe.kernel import (
    ProcessLiveness,
    ProcessLivenessState,
    process_birth_identity,
    process_exited_unreaped,
    scoped_process_birth_marker,
)
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority


class _Process:
    def __init__(self, gate: threading.Event | None = None) -> None:
        self.gate = gate
        self.entered = threading.Event()
        self.probes = 0

    def liveness(self) -> ProcessLiveness:
        self.probes += 1
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(2)
        return ProcessLiveness(
            ProcessLivenessState.DEAD, observed=True, pid=123, marker="birth:1"
        )

    def stop(self) -> None:
        pass


class _PidProcess:
    def __init__(self, child: subprocess.Popen[bytes]) -> None:
        self.pid = child.pid
        self._child = child

    def poll(self) -> int | None:
        return self._child.poll()


class _PidOnlyProcess:
    def __init__(self, child: subprocess.Popen[bytes]) -> None:
        self.pid = child.pid
        self._child = child

    def wait(self, timeout: float | None = None) -> int:
        return self._child.wait(timeout=timeout)


def _sleep_process(*, ignore_term: bool = False, own_group: bool = True) -> subprocess.Popen[bytes]:
    source = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
        if ignore_term
        else "import time; time.sleep(30)"
    )
    return subprocess.Popen(
        [sys.executable, "-c", source],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=own_group,
    )


def test_authority_requires_an_actor_host(tmp_path) -> None:
    with pytest.raises(ValueError, match="orphan process custody requires an actor host"):
        OrphanProcessAuthority(tmp_path / "orphans.json", identity_reader=lambda _pid: None)


def test_custody_mutations_and_collection_publish_immutable_snapshot(tmp_path, actor_host) -> None:
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json", identity_reader=lambda _pid: "birth:1", actor_host=actor_host
    )
    process = _Process()
    orphan_id = authority.observe_start("pi:worker", process, pid=123, marker="birth:1")
    assert authority.observe_stop(
        "pi:worker", process, pid=123, marker="birth:1"
    ) == orphan_id
    rows = authority.status()
    assert rows[0]["orphanId"] == orphan_id
    rows[0]["state"] = "tampered"
    assert authority.status()[0]["state"] != "tampered"
    assert authority.collect_once() == 1
    assert authority.status() == ()
    assert process.probes == 1
    assert authority.close(2)


def test_blocked_probe_prevents_custody_teardown(tmp_path, actor_host) -> None:
    gate = threading.Event()
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json", identity_reader=lambda _pid: "birth:1", actor_host=actor_host
    )
    process = _Process(gate)
    authority.observe_stop("pi:worker", process, pid=123, marker="birth:1")
    result: list[int] = []
    worker = threading.Thread(target=lambda: result.append(authority.collect_once()))
    worker.start()
    assert process.entered.wait(1)
    assert not authority.close(0.02)
    gate.set()
    worker.join(2)
    assert result == [1]
    assert authority.close(2)


@pytest.mark.skipif(os.name == "nt", reason="the process-group fence is POSIX-specific")
def test_final_cleanup_terminates_a_current_daemon_process(tmp_path, actor_host) -> None:
    child = _sleep_process()
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    try:
        marker = process_birth_identity(child.pid)
        assert marker is not None
        authority.observe_start(
            "pi:worker", _PidProcess(child), pid=child.pid, marker=marker
        )
        assert authority.final_cleanup(5.0)
        assert child.wait(timeout=5.0) is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.skipif(os.name == "nt", reason="the process-group fence is POSIX-specific")
def test_final_cleanup_catches_a_process_registered_during_the_last_pass(
    tmp_path, actor_host
) -> None:
    first = _sleep_process()
    second = _sleep_process()
    cleanup_started = threading.Event()
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=lambda pid: (
            cleanup_started.set() or process_birth_identity(pid)
        ),
        actor_host=actor_host,
    )
    first_marker = process_birth_identity(first.pid)
    assert first_marker is not None
    authority.observe_start(
        "pi:first-worker", _PidProcess(first), pid=first.pid, marker=first_marker
    )
    result: list[bool] = []

    def register_late_process() -> None:
        assert cleanup_started.wait(5.0)
        marker = process_birth_identity(second.pid)
        assert marker is not None
        authority.observe_start(
            "pi:late-worker", _PidProcess(second), pid=second.pid, marker=marker
        )

    registrar = threading.Thread(target=register_late_process)
    registrar.start()
    worker = threading.Thread(target=lambda: result.append(authority.final_cleanup(5.0)))
    worker.start()
    try:
        worker.join(timeout=10.0)
        registrar.join(timeout=10.0)
        assert result == [True]
        assert first.poll() is not None
        assert second.poll() is not None
    finally:
        for child in (first, second):
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.skipif(os.name == "nt", reason="the process-group fence is POSIX-specific")
def test_final_cleanup_kills_a_process_that_ignores_sigterm(tmp_path, actor_host) -> None:
    child = _sleep_process(ignore_term=True)
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    try:
        marker = process_birth_identity(child.pid)
        assert marker is not None
        authority.observe_start(
            "pi:worker", _PidProcess(child), pid=child.pid, marker=marker
        )
        assert authority.final_cleanup(5.0)
        assert child.wait(timeout=5.0) is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.parametrize(
    ("reaped", "exited_before_close", "scoped"),
    [
        pytest.param(True, False, False, id="reaped-during-close"),
        pytest.param(False, False, False, id="unreaped-during-close"),
        pytest.param(True, True, True, id="reaped-before-close"),
        pytest.param(False, True, False, id="unreaped-before-close-plain"),
        pytest.param(False, True, True, id="unreaped-before-close-scoped"),
    ],
)
def test_final_cleanup_stops_a_child_that_outlives_its_member(
    tmp_path, actor_host, reaped, exited_before_close, scoped
) -> None:
    """The group stays addressable after the leader exits if its identity is established."""

    if exited_before_close and not sys.platform.startswith("linux"):
        pytest.skip("requires Linux unreaped process identity")

    stubborn = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('up', flush=True); time.sleep(30)"
    )
    member = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time; "
            f"c = subprocess.Popen([sys.executable, '-c', {stubborn!r}], stdout=subprocess.PIPE); "
            "c.stdout.readline(); print(c.pid, flush=True); sys.stdin.readline()",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    assert member.stdout is not None and member.stdin is not None
    child_pid = int(member.stdout.readline())
    child_marker = process_birth_identity(child_pid)
    assert child_marker is not None
    identity_reader = scoped_process_birth_marker if scoped else process_birth_identity
    cleanup_events = []
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=identity_reader,
        actor_host=actor_host,
        logger=lambda *_args, **fields: cleanup_events.append(fields),
    )
    try:
        marker = identity_reader(member.pid)
        assert marker is not None
        orphan_id = authority.observe_start("pi:worker", _PidOnlyProcess(member), pid=member.pid, marker=marker)
        if exited_before_close:
            member.stdin.close()
            if reaped:
                assert member.wait(timeout=5.0) == 0
            else:
                assert member.stdout.read() == b""
                assert os.waitid(os.P_PID, member.pid, os.WEXITED | os.WNOWAIT) is not None
        elif reaped:
            threading.Thread(target=member.wait, daemon=True).start()

        if reaped and exited_before_close:
            assert not authority.final_cleanup(1.0)
            entry = authority._registry.current_entry(orphan_id)
            assert entry is not None and entry.state == "cleanup-skipped"
            assert any("identity unavailable" in fields.get("detail", "") for fields in cleanup_events)
            assert not _gone(child_pid, child_marker)
        else:
            assert authority.final_cleanup(1.0)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not _gone(child_pid, child_marker):
                time.sleep(0.01)
            assert _gone(child_pid, child_marker)
    finally:
        if not _gone(child_pid, child_marker):
            os.kill(child_pid, signal.SIGKILL)
        member.kill()
        member.wait(timeout=5.0)
        member.stdin.close()
        member.stdout.close()
        assert authority.close(5.0)


def _gone(pid: int, marker: str) -> bool:
    return process_birth_identity(pid) != marker or process_exited_unreaped(pid, marker)


def test_final_cleanup_stops_a_replacement_whose_marker_was_unreadable(
    tmp_path, actor_host
) -> None:
    """A new pid must not keep the old child's marker, or it looks like a reused pid."""

    child = _sleep_process()
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    process = _PidProcess(child)
    try:
        authority.observe_start("pi:worker", process, pid=os.getpid(), marker="birth:1")
        authority.refresh_active_pid("pi:worker", process, pid=child.pid, marker=None)
        assert authority.final_cleanup(5.0)
        assert child.wait(timeout=5.0) is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.skipif(os.name == "nt", reason="the process-group fence is POSIX-specific")
def test_final_cleanup_falls_back_to_pid_for_a_shared_process_group(tmp_path, actor_host) -> None:
    child = _sleep_process(own_group=False)
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    process = _PidOnlyProcess(child)
    try:
        marker = process_birth_identity(child.pid)
        assert marker is not None
        authority.observe_start("pi:worker", process, pid=child.pid, marker=marker)
        assert authority.final_cleanup(1.0)
        assert child.wait(timeout=5.0) is not None
    finally:
        try:
            os.kill(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.skipif(os.name == "nt", reason="the process-group fence is POSIX-specific")
def test_final_cleanup_handles_thirty_sigterm_resistant_members_in_one_budget(
    tmp_path, actor_host
) -> None:
    children = [_sleep_process(ignore_term=True) for _ in range(30)]
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    processes = [_PidOnlyProcess(child) for child in children]
    try:
        for index, (child, process) in enumerate(zip(children, processes, strict=True)):
            marker = process_birth_identity(child.pid)
            assert marker is not None
            authority.observe_start(f"pi:worker-{index}", process, pid=child.pid, marker=marker)
        started = time.monotonic()
        assert authority.final_cleanup(1.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.2
        for child in children:
            assert child.wait(timeout=5.0) is not None
    finally:
        for child in children:
            try:
                os.kill(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=5.0)
        assert authority.close(5.0)


@pytest.mark.skipif(os.name == "nt", reason="unreaped process state is Linux-specific")
def test_final_cleanup_retires_an_unreaped_exited_child_without_poll(tmp_path, actor_host) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.exit(0)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=process_birth_identity,
        actor_host=actor_host,
    )
    process = _PidOnlyProcess(child)
    try:
        marker = process_birth_identity(child.pid)
        assert marker is not None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not process_exited_unreaped(child.pid, marker):
            time.sleep(0.01)
        assert process_exited_unreaped(child.pid, marker)
        authority.observe_start("pi:worker", process, pid=child.pid, marker=marker)
        assert authority.final_cleanup(1.0)
        assert child.wait(timeout=5.0) == 0
    finally:
        child.wait(timeout=5.0)
        assert authority.close(5.0)


def test_final_cleanup_leaves_a_reused_pid_untouched_and_logs_it(
    tmp_path, actor_host
) -> None:
    child = _sleep_process()
    events: list[tuple[tuple[object, ...], dict[str, object]]] = []
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json",
        identity_reader=lambda _pid: "other-birth",
        logger=lambda *args, **kwargs: events.append((args, kwargs)),
        actor_host=actor_host,
    )
    try:
        authority.observe_start(
            "pi:worker", _PidProcess(child), pid=child.pid, marker="birth:1"
        )
        assert not authority.final_cleanup(5.0)
        assert child.poll() is None
        assert any("identity" in str(event) for event in events)
    finally:
        child.kill()
        child.wait(timeout=5.0)
        assert authority.close(5.0)


def test_final_cleanup_takes_no_new_process(tmp_path, actor_host) -> None:
    authority = OrphanProcessAuthority(
        tmp_path / "orphans.json", identity_reader=lambda _pid: None, actor_host=actor_host
    )
    authority.final_cleanup(0.5)

    with pytest.raises(RuntimeError, match="takes no new process") as refused:
        authority.observe_start("pi:worker", _Process(), pid=None, marker=None)

    assert not isinstance(refused.value, TimeoutError)
    assert authority.status() == ()
    assert authority.close(2)
