# Decision record (test_process_and_host_primitives, W2B-1 2026-11-21):
# - Covers the 7 W2B-1 cross-platform primitives added to mobe.kernel.manysys
#   with real host subprocess/filesystem execution and deterministic Linux,
#   Darwin, and Windows mock branches (including Windows parent-PID reuse
#   rejection and handle-fenced TerminateProcess without calling os.kill).
"""Unit and host tests for W2B-1 ``manysys`` process and host primitives."""

from __future__ import annotations

from ctypes import wintypes
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from mobe.kernel import (
    ProcessLivenessState,
    executable_filename,
    file_modes_are_significant,
    manysys,
    native_app_uses_applications_folder,
    open_descriptor_count,
    posix_runtime_bus_dir,
    process_birth_identity,
    probe_process_group_or_pid,
    process_cpu_sample,
    process_parent_pid,
    process_start_ms,
    scoped_process_birth_marker,
    terminal_agents_supported,
    terminate_fenced_process,
)
import mobe.kernel.impl.manysys.fs.account as account_module
import mobe.kernel.impl.manysys.process.owned_process as owned_process_module
import mobe.kernel.impl.manysys.process.windows_process as windows_process
from mobe.kernel.impl.manysys.fs import (
    MachineIdentifier,
    MachineIdentityStatus,
    account,
    host_machine_identifier,
    reset_host_machine_identifier_cache,
)


@pytest.fixture(autouse=True)
def _reset_machine_identity_cache():
    reset_host_machine_identifier_cache()
    yield
    reset_host_machine_identifier_cache()


def _fill_filetime(target: wintypes.FILETIME, ticks: int) -> None:
    target.dwHighDateTime = (ticks >> 32) & 0xFFFFFFFF
    target.dwLowDateTime = ticks & 0xFFFFFFFF


class _FakeWinFunc:
    def __init__(self, fn: object) -> None:
        self._fn = fn
        self.argtypes: object = None
        self.restype: object = None

    def __call__(self, *args: object) -> object:
        return self._fn(*args)  # type: ignore[operator]


class _FakeWindowsKernel32:
    def __init__(
        self,
        processes: dict[int, dict[str, int]],
        *,
        snapshot_rows: list[tuple[int, int]] | None = None,
    ) -> None:
        self._processes = processes
        self._snapshot_rows = snapshot_rows or []
        self._handles: dict[int, int] = {}
        self._next_handle = 100
        self._snap_index = 0
        self.terminated: list[tuple[int, int]] = []
        self.closed_handles: list[int] = []
        self.OpenProcess = _FakeWinFunc(self._open_process)
        self.WaitForSingleObject = _FakeWinFunc(self._wait_for_single_object)
        self.GetProcessTimes = _FakeWinFunc(self._get_process_times)
        self.TerminateProcess = _FakeWinFunc(self._terminate_process)
        self.CloseHandle = _FakeWinFunc(self._close_handle)
        self.CreateToolhelp32Snapshot = _FakeWinFunc(self._create_snapshot)
        self.Process32FirstW = _FakeWinFunc(self._write_snapshot_row)
        self.Process32NextW = _FakeWinFunc(self._write_snapshot_row)

    def _open_process(self, _access: int, _inherit: bool, pid: int) -> int:
        if pid not in self._processes:
            return 0
        handle = self._next_handle
        self._next_handle += 1
        self._handles[handle] = pid
        return handle

    def _wait_for_single_object(self, handle: int, _timeout: int) -> int:
        pid = self._handles[handle]
        return self._processes[pid].get("wait_state", 258)

    def _get_process_times(
        self,
        handle: int,
        created_ptr: object,
        exited_ptr: object,
        kernel_ptr: object,
        user_ptr: object,
    ) -> int:
        pid = self._handles[handle]
        row = self._processes[pid]
        _fill_filetime(created_ptr._obj, row["created"])  # type: ignore[attr-defined]
        _fill_filetime(exited_ptr._obj, 0)  # type: ignore[attr-defined]
        _fill_filetime(kernel_ptr._obj, row.get("kernel", 0))  # type: ignore[attr-defined]
        _fill_filetime(user_ptr._obj, row.get("user", 0))  # type: ignore[attr-defined]
        return 1

    def _terminate_process(self, handle: int, exit_code: int) -> int:
        pid = self._handles[handle]
        self.terminated.append((pid, exit_code))
        self._processes[pid]["wait_state"] = 0
        return 1

    def _close_handle(self, handle: int) -> int:
        self.closed_handles.append(handle)
        self._handles.pop(handle, None)
        return 1

    def _create_snapshot(self, _flags: int, _pid: int) -> int:
        self._snap_index = 0
        return 999

    def _write_snapshot_row(self, _snapshot: int, entry_ptr: object) -> int:
        if self._snap_index >= len(self._snapshot_rows):
            return 0
        pid, ppid = self._snapshot_rows[self._snap_index]
        self._snap_index += 1
        entry_ptr._obj.th32ProcessID = pid  # type: ignore[attr-defined]
        entry_ptr._obj.th32ParentProcessID = ppid  # type: ignore[attr-defined]
        return 1


def test_real_host_parent_pid_cpu_sample_and_scoped_marker() -> None:
    assert process_parent_pid(0) is None
    assert process_parent_pid(-5) is None
    assert process_parent_pid(True) is None  # type: ignore[arg-type]
    assert process_parent_pid(os.getpid()) == os.getppid()

    sample = process_cpu_sample(os.getpid())
    assert sample is not None
    birth, cpu_seconds = sample
    assert birth
    assert cpu_seconds >= 0.0
    assert process_cpu_sample(0) is None

    scoped = scoped_process_birth_marker(os.getpid())
    assert scoped is not None
    if sys.platform.startswith("linux"):
        assert scoped.startswith("proc-starttime:")

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert process_parent_pid(child.pid) == os.getpid()
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_a_process_start_is_read_as_wall_clock_time() -> None:
    before = time.time() * 1000
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        began = process_start_ms(child.pid)
        assert began is not None and before - 2000 <= began <= time.time() * 1000 + 2000
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize(("marker", "expected"), [
    ("darwin-starttime:1700000000:250000;darwin-startsec:1700000000", 1_700_000_000_250),
    ("win32:133444736000000000", 1_700_000_000_000),
    ("ps-lstart:Tue Nov 14 22:13:20 2023", None),
    (None, None),
])
def test_each_birth_marker_gives_the_same_clock(monkeypatch: pytest.MonkeyPatch, marker, expected) -> None:
    monkeypatch.setattr(owned_process_module, "scoped_process_birth_marker", lambda _pid: marker)
    assert process_start_ms(1) == expected


def test_process_table_samples_a_live_child_and_its_parent() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        table = manysys.sample_process_table()
        while (child.pid not in table or table[child.pid][2] == 0) and time.monotonic() < deadline:
            time.sleep(0.02)
            table = manysys.sample_process_table()
        parent = os.getpid()
        assert parent in table
        assert child.pid in table
        ppid, cpu_percent, rss_kb, cpu_seconds, elapsed_seconds = table[child.pid]
        assert ppid == parent
        assert cpu_percent >= 0.0
        assert rss_kb > 0
        assert cpu_seconds >= 0.0
        assert elapsed_seconds >= 0.0
    finally:
        child.terminate()
        child.wait(timeout=5)
    assert child.pid not in manysys.sample_process_table()


def test_posix_process_table_parses_ps_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = (
        "11 1 2-03:04:05 0.5 1024 0:02.65\n"
        "12 11 07:35:34 2.0 256 00:01\n"
        "13 11 not-a-time 1.0 128 00:01\n"
        "malformed\n"
    )

    def run(args, *, check, capture_output, text, timeout):
        assert args == ["ps", "-eo", "pid=,ppid=,etime=,%cpu=,rss=,time="]
        assert not check
        assert capture_output and text and timeout == 5.0
        return subprocess.CompletedProcess(args, 0, stdout)

    monkeypatch.setattr(owned_process_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(owned_process_module, "subprocess", SimpleNamespace(
        run=run, TimeoutExpired=subprocess.TimeoutExpired,
    ))
    assert manysys.sample_process_table() == {
        11: (1, 0.5, 1024, 2.65, 183845.0),
        12: (11, 2.0, 256, 1.0, 27334.0),
    }


def test_windows_process_table_samples_metrics_and_ignores_unavailable_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epoch = 116_444_736_000_000_000
    fake = _FakeWindowsKernel32({
        10: {"created": epoch + 100_000_000, "kernel": 10_000_000, "user": 30_000_000},
        11: {"created": epoch + 150_000_000, "kernel": 20_000_000},
        12: {"created": epoch + 50_000_000},
        13: {"created": epoch, "wait_state": 0},
        14: {"created": epoch},
    })
    parents = {10: 1, 11: 10, 12: 10, 13: 10, 14: 10}
    enumeration_calls = []

    class WindowsError(Exception):
        pass

    def enum_processes():
        enumeration_calls.append(True)
        return [0, 10, 11, 12, 13, 14, 15]

    def memory_info(handle):
        pid = fake._handles[handle]
        if pid == 14:
            raise WindowsError("access denied")
        return {"WorkingSetSize": pid * 1024, "PeakWorkingSetSize": pid * 2048}

    monkeypatch.setattr(owned_process_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(windows_process, "time", SimpleNamespace(time_ns=lambda: 20_000_000_000), raising=False)
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake)
    monkeypatch.setattr(windows_process, "_ntquery_parent_pid", lambda handle: parents[fake._handles[handle]])
    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=WindowsError))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        EnumProcesses=enum_processes, GetProcessMemoryInfo=memory_info,
    ))

    assert manysys.sample_process_table() == {
        10: (0, 40.0, 10, 4.0, 10.0),
        11: (10, 40.0, 11, 2.0, 5.0),
        12: (0, 0.0, 12, 0.0, 15.0),
    }
    assert enumeration_calls == [True]
    assert len(fake.closed_handles) == 5
    assert fake._handles == {}


def test_windows_process_table_is_empty_when_enumeration_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class WindowsError(Exception):
        pass

    def enum_processes():
        raise WindowsError("unavailable")

    monkeypatch.setattr(owned_process_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: _FakeWindowsKernel32({}))
    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=WindowsError))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(EnumProcesses=enum_processes))
    assert manysys.sample_process_table() == {}


def test_scoped_birth_marker_supports_custom_proc_root_and_ps_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "name", "posix")
    proc_dir = tmp_path / "4242"
    proc_dir.mkdir()
    fields = ["S", "1", "4242", "4242"] + ["0"] * 15 + ["987654321", "0"]
    (proc_dir / "stat").write_text(
        "4242 (worker) " + " ".join(fields) + "\n",
        encoding="utf-8",
    )
    assert (
        scoped_process_birth_marker(4242, proc_root=tmp_path)
        == "proc-starttime:987654321"
    )
    assert (
        scoped_process_birth_marker(
            9999,
            proc_root=tmp_path,
            ps_reader=lambda pid: f"ps-lstart:synthetic-{pid}",
        )
        == "ps-lstart:synthetic-9999"
    )


def test_posix_probe_and_terminate_fenced_process_on_real_child() -> None:
    if os.name == "nt":
        pytest.skip("POSIX process-group test")
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        liveness = probe_process_group_or_pid(child.pid)
        assert liveness.state is ProcessLivenessState.ALIVE
        real_marker = scoped_process_birth_marker(child.pid)
        assert real_marker is not None
        wrong_marker = "proc-starttime:1"
        assert (
            terminate_fenced_process(
                child.pid, birth_marker=wrong_marker, process_group=True
            )
            is False
        )
        assert child.poll() is None

        plain_marker = process_birth_identity(child.pid)
        assert plain_marker is not None
        assert (
            terminate_fenced_process(
                child.pid, birth_marker=plain_marker, process_group=True
            )
            is True
        )
        child.wait(timeout=5)
        dead = probe_process_group_or_pid(child.pid)
        assert dead.state is ProcessLivenessState.DEAD
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_windows_parent_pid_verifies_parent_creation_time_against_pid_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "name", "nt")

    fake_valid = _FakeWindowsKernel32(
        {
            200: {"created": 5_000, "wait_state": 258},
            100: {"created": 4_000, "wait_state": 258},
        }
    )
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake_valid)
    monkeypatch.setattr(windows_process, "_ntquery_parent_pid", lambda _handle: 100)
    assert process_parent_pid(200) == 100

    fake_reused = _FakeWindowsKernel32(
        {
            200: {"created": 5_000, "wait_state": 258},
            100: {"created": 5_001, "wait_state": 258},
        }
    )
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake_reused)
    assert process_parent_pid(200) is None

    fake_exited_parent = _FakeWindowsKernel32(
        {
            200: {"created": 5_000, "wait_state": 258},
            100: {"created": 4_000, "wait_state": 0},
        }
    )
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake_exited_parent)
    assert process_parent_pid(200) is None

    fake_toolhelp = _FakeWindowsKernel32(
        {
            200: {"created": 5_000, "wait_state": 258},
            150: {"created": 3_000, "wait_state": 258},
        },
        snapshot_rows=[(10, 4), (200, 150)],
    )
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake_toolhelp)
    monkeypatch.setattr(windows_process, "_ntquery_parent_pid", lambda _handle: None)
    assert process_parent_pid(200) == 150


def test_windows_cpu_sample_and_handle_fenced_termination_never_call_os_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(
        os,
        "kill",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unfenced os.kill")),
    )

    fake = _FakeWindowsKernel32(
        {
            300: {
                "created": 123_456_789,
                "kernel": 15_000_000,
                "user": 25_000_000,
                "wait_state": 258,
            }
        }
    )
    monkeypatch.setattr(windows_process, "_bind_kernel32", lambda: fake)

    sample = process_cpu_sample(300)
    assert sample == ("win-filetime:123456789", 4.0)
    assert scoped_process_birth_marker(300) == "win-filetime:123456789"

    assert terminate_fenced_process(300, birth_marker=None) is False
    assert (
        terminate_fenced_process(300, birth_marker="win-filetime:999999999")
        is False
    )
    assert (
        terminate_fenced_process(300, birth_marker="win32:999999999")
        is False
    )
    assert (
        terminate_fenced_process(
            300, birth_marker="win32:123456789;win-filetime:999999999"
        )
        is False
    )
    assert fake.terminated == []

    assert (
        terminate_fenced_process(
            300,
            birth_marker="ps-lstart:legacy;win-filetime:123456789",
            process_group=True,
        )
        is True
    )
    assert fake.terminated == [(300, 1)]

    fake._processes[300]["wait_state"] = 258
    assert (
        terminate_fenced_process(
            300,
            birth_marker="win32:123456789",
            process_group=True,
        )
        is True
    )
    assert fake.terminated == [(300, 1), (300, 1)]


def test_windows_fencing_ignores_unknown_marker_schemes() -> None:
    assert windows_process._windows_marker_matches(
        "unknown-scheme:abc;win-filetime:123", 123
    ) is True
    assert windows_process._windows_marker_matches(
        "win-filetime:123;unknown-scheme:abc", 123
    ) is True
    assert windows_process._windows_marker_matches(
        "win-filetime:123;unknown-scheme:", 123
    ) is False
    assert windows_process._windows_marker_matches(
        "win-filetime:", 123
    ) is False
    assert windows_process._windows_marker_matches(
        "win-filetime:123;malformed", 123
    ) is False
    assert windows_process._windows_marker_matches(
        "win-filetime:123;win32:456", 123
    ) is False


def test_scoped_birth_marker_darwin_confirmation_and_legacy_scheme_fencing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify exact 2c706e2850 Darwin/Linux marker emission and legacy scheme fencing."""

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(
        owned_process_module,
        "darwin_process_start_time",
        lambda _pid: (1755490000, 123),
    )
    assert (
        scoped_process_birth_marker(
            4242, ps_reader=lambda _pid: "ps-lstart:Mon Aug 18 04:06:40 2025"
        )
        == "darwin-starttime:1755490000:123;darwin-startsec:1755490000;ps-lstart:Mon Aug 18 04:06:40 2025"
    )
    assert (
        scoped_process_birth_marker(4242, ps_reader=lambda _pid: None)
        == "darwin-starttime:1755490000:123;darwin-startsec:1755490000"
    )

    unstable_reads = iter([(1755490000, 1), (1755490000, 2), (1755490000, 3), (1755490000, 4)])
    monkeypatch.setattr(
        owned_process_module,
        "darwin_process_start_time",
        lambda _pid: next(unstable_reads),
    )
    assert (
        scoped_process_birth_marker(
            4242, ps_reader=lambda _pid: "ps-lstart:Mon Aug 18 04:06:40 2025"
        )
        is None
    )

    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, int(sig))))
    monkeypatch.setattr(owned_process_module, "process_birth_identity", lambda _pid: None)
    monkeypatch.setattr(
        owned_process_module,
        "darwin_process_start_time",
        lambda _pid: (1755490000, 123),
    )
    monkeypatch.setattr(
        owned_process_module,
        "_ps_utc_process_identity",
        lambda _pid: "ps-lstart:Mon Aug 18 04:06:40 2025",
    )
    assert terminate_fenced_process(4242, birth_marker="darwin:1755490000:123") is True
    assert terminate_fenced_process(4242, birth_marker="darwin:1755490000") is True
    assert terminate_fenced_process(4242, birth_marker="darwin:1755490000:999") is False
    assert len(killed) == 2

    monkeypatch.setattr(sys, "platform", "linux")
    proc_dir = tmp_path / "5151"
    proc_dir.mkdir()
    fields = ["S", "1", "5151", "5151"] + ["0"] * 15 + ["7654321", "0"]
    (proc_dir / "stat").write_text(
        "5151 (worker) " + " ".join(fields) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        owned_process_module,
        "scoped_process_birth_marker",
        lambda pid: scoped_process_birth_marker(pid, proc_root=tmp_path),
    )
    assert terminate_fenced_process(5151, birth_marker="linux:7654321") is True
    assert terminate_fenced_process(5151, birth_marker="proc:7654321") is True
    assert terminate_fenced_process(5151, birth_marker="linux:1111111") is False
    assert len(killed) == 4


def test_executable_filename_fd_count_bus_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform != "win32":
        fd_count = open_descriptor_count()
        assert fd_count is None or fd_count > 0
        assert posix_runtime_bus_dir(1000) == Path("/run/user/1000")
        assert file_modes_are_significant() is True

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "name", "nt")
    assert executable_filename("mobe-tailcat") == "mobe-tailcat.exe"
    assert open_descriptor_count() is None
    assert posix_runtime_bus_dir(1000) is None
    assert file_modes_are_significant() is False

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "name", "posix")
    assert executable_filename("mobe-tailcat") == "mobe-tailcat"
    assert owned_process_module._parse_ps_cputime("2-01:02:03.5") == 176523.5


def test_host_machine_identifier_across_linux_darwin_windows_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading = host_machine_identifier()
    assert reading.status in {"known", "absent"}
    assert reading.source in {
        "linux-machine-id",
        "darwin-platform-uuid",
        "windows-machine-guid",
        "fallback-host-node",
    }
    assert reading.value

    class _FakeRegKey:
        def __enter__(self) -> _FakeRegKey:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    fake_winreg = SimpleNamespace(
        HKEY_LOCAL_MACHINE=1,
        OpenKey=lambda *_a: _FakeRegKey(),
        QueryValueEx=lambda _key, _name: ("WIN-GUID-42", 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    reset_host_machine_identifier_cache()
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    reading = host_machine_identifier()
    assert reading.status == "known"
    assert reading.source == "windows-machine-guid"
    assert reading.value == "WIN-GUID-42"

    reset_host_machine_identifier_cache()
    monkeypatch.setattr(platform, "system", lambda: "Plan9")
    reading = host_machine_identifier()
    assert reading.status == "absent"
    assert reading.source == "fallback-host-node"
    assert reading.value is not None and "\0" in reading.value


def test_host_machine_identifier_caches_only_known_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def run(argv, *, capture_output, check, timeout, text):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(
            argv,
            0,
            '  "IOPlatformUUID" = "12345678-1234-4234-8234-123456789abc"\n',
            "",
        )

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(account_module.subprocess, "run", run)
    assert host_machine_identifier().status == "known"
    assert host_machine_identifier().status == "known"
    assert calls == 1

    reset_host_machine_identifier_cache()
    unreadable_calls = 0

    def unreadable_run(*_args, **_kwargs):
        nonlocal unreadable_calls
        unreadable_calls += 1
        return subprocess.CompletedProcess([], 1, "", "")

    monkeypatch.setattr(account_module.subprocess, "run", unreadable_run)
    assert host_machine_identifier().status == "unreadable"
    assert host_machine_identifier().status == "unreadable"
    assert calls == 1
    assert unreadable_calls == 2


def test_darwin_machine_identifier_uses_system_ioreg_with_limited_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(argv, *, capture_output, check, timeout, text):
        if argv[0] != "/usr/sbin/ioreg":
            raise FileNotFoundError(argv[0])
        assert argv[1:] == ["-rd1", "-c", "IOPlatformExpertDevice"]
        assert capture_output and text and not check and timeout == 3
        return subprocess.CompletedProcess(argv, 0, '  "IOPlatformUUID" = "12345678-1234-4234-8234-123456789abc"\n', "")

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(account_module.subprocess, "run", run)
    reading = host_machine_identifier()
    assert reading.status == "known"
    assert reading.source == "darwin-platform-uuid"
    assert reading.value == "12345678-1234-4234-8234-123456789abc"


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("ioreg", 3)])
def test_darwin_machine_identifier_is_unreadable_when_ioreg_fails(
    monkeypatch: pytest.MonkeyPatch, failure: Exception,
) -> None:
    def run(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(account_module.subprocess, "run", run)
    assert host_machine_identifier().status == "unreadable"


def test_darwin_machine_identifier_reports_unreadable_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        account_module.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 1, "", "ioreg failed"
        ),
    )

    reading = host_machine_identifier()

    assert reading.status == "unreadable"
    assert reading.value is None


def test_linux_machine_identifier_reports_absent_for_empty_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def read_text(path, encoding=None):
        del encoding
        if path.as_posix() in {"/etc/machine-id", "/var/lib/dbus/machine-id"}:
            return "\n"
        raise AssertionError(path)

    monkeypatch.setattr(Path, "read_text", read_text)
    reading = host_machine_identifier()

    assert reading.status == "absent"
    assert reading.source == "fallback-host-node"
    assert reading.value is not None


def test_linux_uninitialized_machine_identifier_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def read_text(path, encoding=None):
        del encoding
        if path.as_posix() == "/etc/machine-id":
            return "uninitialized\n"
        raise AssertionError(path)

    monkeypatch.setattr(Path, "read_text", read_text)
    reading = host_machine_identifier()

    assert reading.status == "unreadable"
    assert reading.source == "linux-machine-id"
    assert reading.value is None


def test_linux_machine_identifier_stops_on_unreadable_primary_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def read_text(path, encoding=None):
        del encoding
        if path.as_posix() == "/etc/machine-id":
            raise PermissionError(path)
        raise AssertionError(path)

    monkeypatch.setattr(Path, "read_text", read_text)
    reading = host_machine_identifier()

    assert reading.status == "unreadable"
    assert reading.value is None


def test_linux_empty_primary_and_unreadable_secondary_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def read_text(path, encoding=None):
        del encoding
        if path.as_posix() == "/etc/machine-id":
            return "\n"
        if path.as_posix() == "/var/lib/dbus/machine-id":
            raise PermissionError(path)
        raise AssertionError(path)

    monkeypatch.setattr(Path, "read_text", read_text)
    reading = host_machine_identifier()

    assert reading.status == "unreadable"
    assert reading.value is None


def test_windows_machine_identifier_distinguishes_missing_from_registry_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    class Missing:
        HKEY_LOCAL_MACHINE = 1

        @staticmethod
        def OpenKey(*_args):
            raise FileNotFoundError("MachineGuid")

    monkeypatch.setitem(sys.modules, "winreg", Missing)
    assert host_machine_identifier().status == "absent"

    class Broken(Missing):
        @staticmethod
        def OpenKey(*_args):
            raise OSError("registry unavailable")

    monkeypatch.setitem(sys.modules, "winreg", Broken)
    reading = host_machine_identifier()
    assert reading.status == "unreadable"
    assert reading.value is None


@pytest.mark.parametrize("separator", ["=", "  =\t", " =\n  "])
def test_darwin_machine_identifier_accepts_any_spacing(monkeypatch, separator) -> None:
    value = "12345678-1234-4234-8234-123456789ABC"
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        account.subprocess,
        "run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(
            argv, 0, f'"model" = "x"\n"IOPlatformUUID"{separator}"{value}"\n', ""
        ),
    )
    reset_host_machine_identifier_cache()
    try:
        assert host_machine_identifier() == MachineIdentifier(
            MachineIdentityStatus.KNOWN, "darwin-platform-uuid", value
        )
    finally:
        reset_host_machine_identifier_cache()


@pytest.mark.parametrize("stdout", ["", '"IOPlatformUUID" = ""', '"IOPlatformUUID" = "not-a-uuid"', "no uuid"])
def test_darwin_machine_identifier_reports_malformed_output_as_unreadable(
    monkeypatch: pytest.MonkeyPatch, stdout: str,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        account_module.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout, ""),
    )

    reading = host_machine_identifier()

    assert reading.status == "unreadable"
    assert reading.value is None


@pytest.mark.parametrize(("host", "expected"), [("darwin", True), ("linux", False), ("win32", False)])
def test_native_app_uses_applications_folder_only_on_macos(
    monkeypatch: pytest.MonkeyPatch, host: str, expected: bool
) -> None:
    monkeypatch.setattr(sys, "platform", host)
    assert native_app_uses_applications_folder() is expected


@pytest.mark.parametrize(("host", "expected"), [("darwin", True), ("linux", True), ("win32", False)])
def test_terminal_agents_are_unsupported_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, host: str, expected: bool
) -> None:
    monkeypatch.setattr(sys, "platform", host)
    assert terminal_agents_supported() is expected


@pytest.mark.parametrize(
    ("status", "source", "value", "expected"),
    [
        pytest.param(
            MachineIdentityStatus.KNOWN,
            "linux-machine-id",
            "0" * 32,
            "bb5c70eb48cf51e7cdae7cc4df9f0ba6936aa1559546314add9e256ac8b2989b",
            id="platform-identifier",
        ),
        pytest.param(
            MachineIdentityStatus.ABSENT,
            "fallback-host-node",
            "host-a\x000123456789ab\x00posix",
            "eb5ca4ada04b314649a92005d89fd56a60aa9bc33f3f89e66922ad8430486b48",
            id="fallback",
        ),
    ],
)
def test_fingerprint_bytes_match_every_released_record(
    monkeypatch, status, source, value, expected
) -> None:  # type: ignore[no-untyped-def]
    """A changed digest would make every existing home look like a copied one."""

    monkeypatch.setattr(
        account,
        "host_machine_identifier",
        lambda: MachineIdentifier(status, source, value),
    )
    monkeypatch.setattr(
        account, "fallback_host_machine_identifier", lambda: "host-a\x000123456789ab\x00posix"
    )
    assert account.machine_identity().fingerprint == expected
    assert account.machine_fallback_fingerprint() == (
        "eb5ca4ada04b314649a92005d89fd56a60aa9bc33f3f89e66922ad8430486b48"
    )
