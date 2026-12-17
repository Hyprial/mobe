"""Wiring tests: the wave runner attributes only its own access-violation child.

Decision (2026-12-16, tier 2 full suite).  The PID comes from the launch call
itself (CreateProcess on Windows, Popen elsewhere) and the window from the wall
clock taken just before it and just after the wait.  Attribution runs only for
0xC0000005 on Windows, inside what is left of the wave and job deadlines.  The
record is validated and returned in memory; the run entry carries it as
faultEvent next to the unchanged status and return code, and nothing is ever read
back from the per-attempt copy in the results directory, so a stale, malformed
or private file there cannot reach the manifest.  The ledger directory is never
written.  An error inside attribution, a record of the wrong shape, a stale copy
that cannot be removed and a copy that cannot be written all leave the exit code
and the run as they were.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci.windows import crash_event as crash_event_module
from scripts.ci.windows import run_waves as run_waves_module
from scripts.ci.windows.run_waves import run_waves
from tests.tooling.ci.windows.crash_event.events import event_xml, output

ACCESS_VIOLATION = 3221225477


def suite_args(tmp_path: Path, *, shard: int = 2) -> argparse.Namespace:
    return argparse.Namespace(
        tier="2", files=None, plan_manifest=tmp_path / "plan.json", shard=shard, acl_probe=False,
        workers=2, watchdog_seconds=300, idle_seconds=600, wave_minutes=20, deadline_minutes=25,
        step_minutes=30, job_minutes=45, basetemp_root=tmp_path / "bt",
        results=tmp_path / "results", ledger_root=tmp_path / "ledger",
        report=tmp_path / "results" / "run-manifest.json",
    )


def test_child_records_the_pid_it_launched(tmp_path: Path) -> None:
    before = time.time()
    child = run_waves_module._ManagedChild(
        command=[sys.executable, "-c", "import os; print(os.getpid(), os.getppid())"],
        output=tmp_path / "child.log",
        env=dict(os.environ),
        cwd=tmp_path,
    )
    deadline = time.monotonic() + 30
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    child.close()

    assert child.returncode == 0
    pid, parent = map(int, (tmp_path / "child.log").read_text(encoding="utf-8").split())
    if pid != child.pid:
        assert sys.platform == "win32"
        assert parent == child.pid
    observed = time.time()
    entry = {
        "event": "shutdown", "stage": "controller-start", "worker": "controller",
        "pid": pid, "parent_pid": parent, "wall": observed,
    }
    (tmp_path / "shutdown").mkdir()
    record = tmp_path / "shutdown" / "controller.jsonl"
    record.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    assert run_waves_module._controller_pid(child, tmp_path, observed) == pid
    assert before <= child.started_wall <= time.time()


def test_windows_child_takes_the_pid_create_process_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[float] = []

    class FakeWinapi:
        STARTF_USESTDHANDLES = 0x100
        WAIT_OBJECT_0 = 0

        def CreateProcess(self, *args: Any) -> tuple[int, int, int, int]:
            calls.append(time.time())
            return 101, 202, 4242, 303

        def CloseHandle(self, handle: int) -> None:
            return None

        def WaitForSingleObject(self, handle: int, timeout: int) -> int:
            return 0

        def GetExitCodeProcess(self, handle: int) -> int:
            return ACCESS_VIOLATION

    class FakeKernel32:
        def AssignProcessToJobObject(self, job: int, process: int) -> int:
            return 1

        def ResumeThread(self, thread: int) -> int:
            return 1

        def CloseHandle(self, handle: int) -> int:
            return 1

    modules = {
        "_winapi": FakeWinapi(),
        "msvcrt": SimpleNamespace(get_osfhandle=lambda fileno: fileno),
    }
    monkeypatch.setattr(run_waves_module, "importlib", SimpleNamespace(import_module=modules.__getitem__))
    monkeypatch.setattr(run_waves_module, "_create_job_object", lambda: (909, FakeKernel32()))
    monkeypatch.setattr(run_waves_module.os, "set_handle_inheritable", lambda handle, flag: None, raising=False)
    monkeypatch.setattr(
        run_waves_module.subprocess,
        "STARTUPINFO",
        lambda: SimpleNamespace(dwFlags=0),
        raising=False,
    )
    child = object.__new__(run_waves_module._ManagedChild)
    child.__dict__.update(
        _out_stream=(tmp_path / "child.log").open("wb"), _devnull_stream=None, _process=None,
        _job_handle=None, _kernel32=None, _win_process=None, _winapi=None, returncode=None,
        pid=None, started_wall=None,
    )

    child._launch_windows(["pytest"], env={}, cwd=tmp_path)
    child.close()

    assert child.pid == 4242
    assert child.started_wall is not None and child.started_wall <= calls[0]
    assert child.returncode == ACCESS_VIOLATION


class FakeChild:
    pid = 0x1B2C

    def __init__(self, *, command: list[str], output: Path, env: dict[str, str], cwd: Path) -> None:
        self.started_wall = time.time() - 5.0


def wire(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int,
    windows: bool = True,
    query: Any = None,
) -> list[tuple[str, float]]:
    seen: list[tuple[str, float]] = []

    def fake_query(xpath: str, timeout: float) -> bytes:
        seen.append((xpath, timeout))
        if query is not None:
            return query()
        now = time.time()
        return output(event_xml(created=now - 4.5, when=now - 0.5))

    monkeypatch.setattr(run_waves_module, "_ManagedChild", FakeChild)
    monkeypatch.setattr(run_waves_module, "_wait_with_watchdogs", lambda child, **kw: (returncode, None))
    monkeypatch.setattr(run_waves_module, "_query_windows_processes", lambda needles: [])
    monkeypatch.setattr(run_waves_module, "_on_windows", lambda: windows)
    monkeypatch.setattr(crash_event_module, "run_wevtutil", fake_query)
    return seen




def run_one(
    args: argparse.Namespace, tmp_path: Path, *, run_number: int = 1, wave_deadline: float | None = None
) -> Any:
    deadline = time.monotonic() + 600 if wave_deadline is None else wave_deadline
    return run_waves_module._run_one(
        files=["tests/a.py"], deselect=[], args=args, run_number=run_number, wave_number=5,
        wave_deadline=deadline, job_deadline=time.monotonic() + 900, root=tmp_path,
    )


def fault_record(args: argparse.Namespace, run_number: int) -> Path:
    return args.results / f"shard-2-wave-5-run-{run_number}.fault-event.json"


def test_access_violation_returns_the_record_and_keeps_code_and_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = wire(monkeypatch, returncode=ACCESS_VIOLATION)
    args = suite_args(tmp_path)

    returncode, _, ledger, forced, _, record = run_one(args, tmp_path)

    assert (returncode, forced) == (ACCESS_VIOLATION, None)
    assert len(seen) == 1 and 0 < seen[0][1] <= 10.0
    assert record is not None and record["status"] == "matched"
    assert json.loads(fault_record(args, 1).read_text(encoding="utf-8")) == record
    assert list(ledger.iterdir()) == []


def test_both_access_violation_attempts_keep_their_own_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, returncode=ACCESS_VIOLATION)
    args = suite_args(tmp_path)

    first = run_one(args, tmp_path, run_number=1)[5]
    monkeypatch.setattr(crash_event_module, "run_wevtutil", lambda xpath, timeout: b"")
    monkeypatch.setattr(run_waves_module, "FAULT_EVENT_BUDGET_SECONDS", 0.2)
    second = run_one(args, tmp_path, run_number=2)[5]

    assert first is not None and first["status"] == "matched"
    assert second == {"status": "unknown", "code": "0xc0000005", "reason": "no-matching-event"}
    assert json.loads(fault_record(args, 1).read_text(encoding="utf-8")) == first
    assert json.loads(fault_record(args, 2).read_text(encoding="utf-8")) == second


@pytest.mark.parametrize(
    ("returncode", "windows"),
    [(1, True), (3221226505, True), (3221225725, True), (3221225786, True), (ACCESS_VIOLATION, False)],
)
def test_other_exits_or_hosts_never_query_and_clear_a_stale_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, windows: bool
) -> None:
    seen = wire(monkeypatch, returncode=returncode, windows=windows)
    args = suite_args(tmp_path)
    args.results.mkdir(parents=True)
    fault_record(args, 1).write_text('{"status": "matched"}\n', encoding="utf-8")

    result = run_one(args, tmp_path)

    assert (result[0], result[5]) == (returncode, None)
    assert seen == []
    assert not fault_record(args, 1).exists()


def test_a_stale_record_that_cannot_be_removed_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, returncode=1)
    args = suite_args(tmp_path)
    args.results.mkdir(parents=True)
    stale = fault_record(args, 1)
    stale.write_text('{"status": "matched", "module": "C:\\\\SECRET-APP-PATH"}\n', encoding="utf-8")
    real_unlink = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == stale:
            raise PermissionError(13, "denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)

    result = run_one(args, tmp_path)

    assert (result[0], result[5]) == (1, None)
    assert stale.exists()


def test_an_unwritable_record_path_keeps_the_memory_record_and_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, returncode=ACCESS_VIOLATION)
    args = suite_args(tmp_path)
    blocker = fault_record(args, 1)
    blocker.mkdir(parents=True)
    (blocker / "keep").write_text("", encoding="utf-8")

    returncode, _, _, forced, _, record = run_one(args, tmp_path)

    assert (returncode, forced) == (ACCESS_VIOLATION, None)
    assert record is not None and record["status"] == "matched"
    assert blocker.is_dir()


def test_no_deadline_left_is_unknown_without_a_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = wire(monkeypatch, returncode=ACCESS_VIOLATION)
    args = suite_args(tmp_path)

    result = run_one(args, tmp_path, wave_deadline=time.monotonic() - 1.0)

    assert result[0] == ACCESS_VIOLATION
    assert seen == []
    assert result[5] == {"status": "unknown", "code": "0xc0000005", "reason": "no-time-budget"}


def test_an_error_inside_attribution_is_unknown_and_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> bytes:
        raise RuntimeError("C:\\SECRET-APP-PATH")

    wire(monkeypatch, returncode=ACCESS_VIOLATION, query=broken)
    args = suite_args(tmp_path)

    result = run_one(args, tmp_path)

    assert result[0] == ACCESS_VIOLATION
    assert result[5] == {"status": "unknown", "code": "0xc0000005", "reason": "internal-error"}
    assert "SECRET" not in fault_record(args, 1).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "returned",
    [
        {"status": "matched", "code": "0xc0000005", "module": "C:\\SECRET-APP-PATH\\x.dll",
         "moduleVersion": "1.0", "offset": "0x1"},
        {"status": "unknown", "code": "0xc0000005", "reason": "no-pid", "path": "SECRET-APP-PATH"},
        ["SECRET-APP-PATH"],
        None,
    ],
    ids=["private-module", "extra-key", "list", "none"],
)
def test_a_record_outside_the_allowed_shape_is_replaced_before_it_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returned: Any
) -> None:
    wire(monkeypatch, returncode=ACCESS_VIOLATION)
    monkeypatch.setattr(crash_event_module, "attribute_access_violation", lambda **kwargs: returned)
    args = suite_args(tmp_path)

    result = run_one(args, tmp_path)

    assert result[0] == ACCESS_VIOLATION
    assert result[5] == {"status": "unknown", "code": "0xc0000005", "reason": "internal-error"}
    assert "SECRET" not in fault_record(args, 1).read_text(encoding="utf-8")


def write_plan(tmp_path: Path) -> Path:
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "version": 1,
                "selection": "full",
                "suiteRequired": True,
                "requiredLegs": ["shard-0", "shard-1", "shard-2"],
                "shards": [["tests/y.py"], ["tests/z.py"], ["tests/a.py"]],
                "waves": [[["tests/y.py"]], [["tests/z.py"]], [["tests/a.py"]]],
            }
        ),
        encoding="utf-8",
    )
    return plan


def test_run_entries_carry_each_record_beside_the_unchanged_crash_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records: dict[int, dict[str, str]] = {
        1: {"status": "matched", "code": "0xc0000005", "module": "python312.dll",
            "moduleVersion": "3.12.10150.1013", "offset": "0x1a2b3"},
        2: {"status": "unknown", "code": "0xc0000005", "reason": "ambiguous-events"},
    }

    def fake_run_one(
        *, files: list[str], deselect: list[str], args: argparse.Namespace,
        run_number: int, wave_number: int, wave_deadline: float, job_deadline: float, root: Path,
    ) -> tuple[int, Path, Path, str | None, list[dict[str, Any]], dict[str, str] | None]:
        ledger = args.ledger_root / f"wave-{wave_number}-run-{run_number}"
        ledger.mkdir(parents=True, exist_ok=True)
        junit = args.results / f"shard-2-wave-{wave_number}-run-{run_number}.xml"
        return ACCESS_VIOLATION, junit, ledger, None, [], records.get(run_number)

    monkeypatch.setattr(run_waves_module, "_run_one", fake_run_one)
    monkeypatch.setattr(run_waves_module, "_self_check", lambda: {"passed": True})
    args = suite_args(tmp_path)
    args.plan_manifest = write_plan(tmp_path)

    manifest = run_waves(args, tmp_path)

    assert manifest["status"] == "native-worker-crash"
    runs = manifest["runs"]
    assert [run["status"] for run in runs] == ["native-worker-crash"] * 3
    assert [run["returncode"] for run in runs] == [ACCESS_VIOLATION] * 3
    assert [run["offsettable"] for run in runs] == [False] * 3
    assert runs[0]["faultEvent"] == records[1]
    assert runs[1]["faultEvent"] == records[2]
    assert "faultEvent" not in runs[2]


def test_a_record_file_on_disk_never_reaches_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run_one(
        *, files: list[str], deselect: list[str], args: argparse.Namespace,
        run_number: int, wave_number: int, wave_deadline: float, job_deadline: float, root: Path,
    ) -> tuple[int, Path, Path, str | None, list[dict[str, Any]], dict[str, str] | None]:
        ledger = args.ledger_root / f"wave-{wave_number}-run-{run_number}"
        ledger.mkdir(parents=True, exist_ok=True)
        path = args.results / f"shard-2-wave-{wave_number}-run-{run_number}.fault-event.json"
        path.write_text(
            '{"status": "matched", "module": "C:\\\\SECRET-APP-PATH\\\\x.dll", "cmd": "SECRET"}',
            encoding="utf-8",
        )
        if run_number == 2:
            path.write_text("{not json", encoding="utf-8")
        junit = args.results / f"shard-2-wave-{wave_number}-run-{run_number}.xml"
        return ACCESS_VIOLATION, junit, ledger, None, [], None

    monkeypatch.setattr(run_waves_module, "_run_one", fake_run_one)
    monkeypatch.setattr(run_waves_module, "_self_check", lambda: {"passed": True})
    args = suite_args(tmp_path)
    args.plan_manifest = write_plan(tmp_path)
    args.results.mkdir(parents=True)

    manifest = run_waves(args, tmp_path)

    assert manifest["status"] == "native-worker-crash"
    assert all("faultEvent" not in run for run in manifest["runs"])
    assert "SECRET" not in json.dumps(manifest)
    assert "SECRET" not in args.report.read_text(encoding="utf-8")


def test_the_suite_workflow_uploads_the_results_directory_that_holds_the_records() -> None:
    workflow = Path(__file__).resolve().parents[5] / ".github" / "workflows" / "windows-suite.yml"
    text = workflow.read_text(encoding="utf-8")

    assert text.count("${{ runner.temp }}/suite-results/") >= 4

@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, 122),
        ({"pid": 101, "parent_pid": 44}, 101),
        ({"parent_pid": 44}, None),
        ({"wall": 8}, None),
        ({"wall": 16}, None),
        ({"worker": "gw0"}, None),
        ({"stage": "worker-cleanup"}, None),
        ({"pid": True}, None),
    ],
)
def test_controller_identity_is_bound_to_launch_and_attempt(tmp_path, changes, expected):
    from types import SimpleNamespace

    child = SimpleNamespace(pid=101, started_wall=10.0)
    entry = {
        "event": "shutdown", "stage": "controller-start", "worker": "controller",
        "pid": 122, "parent_pid": 101, "wall": 11.0, **changes,
    }
    (tmp_path / "shutdown").mkdir()
    record = tmp_path / "shutdown" / "controller.jsonl"
    record.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    assert run_waves_module._controller_pid(child, tmp_path, 14.0) == expected
