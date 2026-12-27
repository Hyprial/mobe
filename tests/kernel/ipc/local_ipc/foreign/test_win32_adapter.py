# Decision record (test_win32_adapter, 2026-12-24):
# - Runs every method of the real Win32 adapter against scoped stand-ins for
#   pywin32 and kernel32. It proves the calls, flags and error translation, not
#   the behaviour of Windows; that needs a Windows run.
"""The thin pywin32/kernel32 adapter behind ``Win32ForeignPipeApi``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import sys
import types
from typing import Any

import pytest

from mobe.kernel.impl.manysys.ipc.foreign import win32_api as foreign_win32_api
from mobe.kernel.impl.manysys.ipc.foreign.windows import (
    PipeClientIdentity,
    Win32CallError,
)
from tests.kernel.ipc.local_ipc.foreign.fake_pipe_api import (
    ADMINS_SID,
    CURRENT_SID,
    FILE_ALL_ACCESS,
    OTHER_USER_SID,
    PIPE,
    SYSTEM_SID,
)

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OVERLAPPED = 0x40000000
_INFINITE = 0xFFFFFFFF


class _PyWinError(Exception):
    def __init__(self, code: int) -> None:
        self.winerror = code
        super().__init__(code)


class _Closable:
    def __init__(self, label: str, closed: list[str], sid: str = "") -> None:
        self.label = label
        self.sid = sid
        self._closed = closed
        self.close_error: int | None = None

    def __int__(self) -> int:
        return 77

    def Close(self) -> None:
        self._closed.append(self.label)
        if self.close_error is not None:
            raise _PyWinError(self.close_error)


class _Windows:
    """Scoped pywin32 and kernel32 stand-ins with settable results."""

    def __init__(self) -> None:
        self.closed: list[str] = []
        self.calls: list[tuple[Any, ...]] = []
        self.failures: dict[str, list[int]] = {}
        self.server_pid_result = 1
        self.cancel_result = 1
        self.last_error = 0
        self.wait_state = 0
        self.owner: str | None = CURRENT_SID
        self.dacl: list[Any] | None = [
            ((0, 0), FILE_ALL_ACCESS, SYSTEM_SID),
            (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
        ]
        self.pipe = _Closable("pipe", self.closed)

    def note(self, name: str, *args: Any) -> None:
        self.calls.append((name, *args))
        if self.failures.get(name):
            raise _PyWinError(self.failures[name].pop(0))

    def named(self, name: str) -> list[tuple[Any, ...]]:
        return [call[1:] for call in self.calls if call[0] == name]

    def _returning(self, name: str, result: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            self.note(name, *args)
            return result(*args)

        return call

    def modules(self) -> dict[str, dict[str, Any]]:
        returning = self._returning
        token_values = {1: lambda token: (token.sid, 0), 4: lambda _t: ADMINS_SID, 20: lambda _t: 1}
        return {
            "pywintypes": {
                "error": _PyWinError,
                "OVERLAPPED": lambda: types.SimpleNamespace(hEvent=None),
            },
            "win32api": {
                "GetCurrentProcess": lambda: _Closable("self", self.closed, CURRENT_SID),
                "OpenProcess": returning(
                    "OpenProcess",
                    lambda _access, _inherit, _pid: _Closable("server", self.closed, OTHER_USER_SID),
                ),
            },
            "win32con": {
                "TOKEN_QUERY": 0x0008,
                "GENERIC_READ": _GENERIC_READ,
                "GENERIC_WRITE": _GENERIC_WRITE,
                "OPEN_EXISTING": 3,
            },
            "win32event": {
                "INFINITE": _INFINITE,
                "WAIT_OBJECT_0": 0,
                "WAIT_TIMEOUT": 258,
                "CreateEvent": returning(
                    "CreateEvent", lambda *_args: _Closable("event", self.closed)
                ),
                "WaitForSingleObject": returning(
                    "WaitForSingleObject", lambda _event, _ms: self.wait_state
                ),
            },
            "win32file": {
                "FILE_FLAG_OVERLAPPED": _OVERLAPPED,
                "CreateFile": returning("CreateFile", lambda *_args: self.pipe),
                "AllocateReadBuffer": returning("AllocateReadBuffer", bytearray),
                "ReadFile": returning("ReadFile", lambda _h, buffer, _o: (997, buffer)),
                "WriteFile": returning("WriteFile", lambda *_args: (997, 0)),
                "GetOverlappedResult": returning("GetOverlappedResult", lambda *_args: 2),
            },
            "win32pipe": {
                "PeekNamedPipe": returning("PeekNamedPipe", lambda *_args: (b"", 0, 0)),
            },
            "win32security": {
                "TokenUser": 1,
                "TokenOwner": 4,
                "TokenElevation": 20,
                "SE_KERNEL_OBJECT": 6,
                "OWNER_SECURITY_INFORMATION": 1,
                "DACL_SECURITY_INFORMATION": 4,
                "OpenProcessToken": returning(
                    "OpenProcessToken",
                    lambda process, _access: _Closable(
                        process.label + "-token", self.closed, process.sid
                    ),
                ),
                "GetTokenInformation": returning(
                    "GetTokenInformation", lambda token, kind: token_values[kind](token)
                ),
                "ConvertSidToStringSid": str,
                "GetSecurityInfo": returning("GetSecurityInfo", lambda *_args: self._descriptor()),
            },
        }

    def _descriptor(self) -> Any:
        dacl = self.dacl
        return types.SimpleNamespace(
            GetSecurityDescriptorOwner=lambda: self.owner,
            GetSecurityDescriptorDacl=lambda: None if dacl is None else types.SimpleNamespace(
                GetAceCount=lambda: len(dacl), GetAce=dacl.__getitem__
            ),
        )

    def kernel32(self) -> Any:
        def server_pid(handle: int, out_pid: Any) -> int:
            self.calls.append(("GetNamedPipeServerProcessId", handle))
            out_pid._obj.value = 4242
            return self.server_pid_result

        def cancel(handle: int, operation: Any) -> int:
            self.calls.append(("CancelIoEx", handle, operation))
            return self.cancel_result

        return types.SimpleNamespace(GetNamedPipeServerProcessId=server_pid, CancelIoEx=cancel)


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Windows]:
    fake = _Windows()
    with monkeypatch.context() as scoped:
        for name, attributes in fake.modules().items():
            module = types.ModuleType(name)
            module.__dict__.update(attributes)
            scoped.setitem(sys.modules, name, module)
        scoped.setattr(
            foreign_win32_api.ctypes, "get_last_error", lambda: fake.last_error, raising=False
        )
        yield fake


@pytest.fixture
def api(windows: _Windows) -> Any:
    return foreign_win32_api.load_win32_pipe_api(kernel32_loader=windows.kernel32)


def test_open_asks_for_anonymous_impersonation_and_overlapped_io(windows: _Windows, api: Any) -> None:
    assert api.open_pipe(PIPE) is windows.pipe
    assert windows.named("CreateFile") == [
        (PIPE, _GENERIC_READ | _GENERIC_WRITE, 0, None, 3, _OVERLAPPED | 0x00100000, None)
    ]
    api.close_handle(windows.pipe)
    assert windows.closed == ["pipe"]


def test_identity_server_user_and_security_come_from_the_open_handle(
    windows: _Windows, api: Any
) -> None:
    assert api.client_identity() == PipeClientIdentity(CURRENT_SID, ADMINS_SID, True)
    assert api.pipe_server_user_sid(windows.pipe) == OTHER_USER_SID
    assert windows.named("GetNamedPipeServerProcessId") == [(77,)]
    assert windows.named("OpenProcess") == [(0x1000, False, 4242)]
    assert windows.closed == ["self-token", "server-token", "server"]
    aces = ((0, 0, FILE_ALL_ACCESS, SYSTEM_SID), (0, 0, FILE_ALL_ACCESS, CURRENT_SID))
    assert api.pipe_security(windows.pipe) == (CURRENT_SID, aces)
    assert windows.named("GetSecurityInfo") == [(windows.pipe, 6, 5)]
    windows.owner = windows.dacl = None
    assert api.pipe_security(windows.pipe) == (None, None)


def test_a_refused_server_lookup_closes_what_it_opened(windows: _Windows, api: Any) -> None:
    windows.server_pid_result = 0
    windows.last_error = 6
    with pytest.raises(Win32CallError) as lookup:
        api.pipe_server_user_sid(windows.pipe)
    assert lookup.value.winerror == 6
    windows.server_pid_result = 1
    windows.failures["OpenProcessToken"] = [5]
    with pytest.raises(Win32CallError) as token:
        api.pipe_server_user_sid(windows.pipe)
    assert token.value.winerror == 5
    assert windows.closed == ["server"]


def test_read_and_write_keep_pending_apart_from_failure(windows: _Windows, api: Any) -> None:
    operation = api.create_overlapped()
    assert windows.named("CreateEvent") == [(None, True, False, None)]
    buffer = api.create_read_buffer(8)
    assert len(buffer) == 8
    api.start_read(windows.pipe, buffer, operation)
    assert windows.named("ReadFile")[0][1] is buffer
    api.start_write(windows.pipe, b"request", operation)
    assert windows.named("WriteFile") == [(windows.pipe, b"request", operation)]
    windows.failures["WriteFile"] = [997, 232]
    api.start_write(windows.pipe, b"request", operation)
    with pytest.raises(Win32CallError) as failure:
        api.start_write(windows.pipe, b"request", operation)
    assert failure.value.winerror == 232
    api.close_overlapped(operation)
    assert windows.closed == ["event"]


def test_wait_maps_time_limits_and_states(windows: _Windows, api: Any) -> None:
    operation = api.create_overlapped()
    assert api.wait_overlapped(operation, None) is True
    windows.wait_state = 258
    assert api.wait_overlapped(operation, 0.25) is False
    assert [call[1] for call in windows.named("WaitForSingleObject")] == [_INFINITE, 250]
    windows.wait_state = 0x80
    with pytest.raises(OSError):
        api.wait_overlapped(operation, 0.0)


@pytest.mark.parametrize(
    ("seconds", "milliseconds"), [(0.0, 0), (0.0004, 1), (0.0015, 2), (5.0, 5000)]
)
def test_a_wait_is_never_shorter_than_asked(
    windows: _Windows, api: Any, seconds: float, milliseconds: int
) -> None:
    api.wait_overlapped(api.create_overlapped(), seconds)
    assert [call[1] for call in windows.named("WaitForSingleObject")] == [milliseconds]


def test_result_is_read_without_waiting_and_with_a_limit(windows: _Windows, api: Any) -> None:
    operation = api.create_overlapped()
    windows.failures["GetOverlappedResult"] = [996, 996]
    assert api.finish_overlapped(windows.pipe, operation, 5.0) == 2
    assert windows.named("GetOverlappedResult") == [(windows.pipe, operation, False)] * 3
    windows.failures["GetOverlappedResult"] = [995]
    with pytest.raises(Win32CallError) as aborted:
        api.finish_overlapped(windows.pipe, operation, 5.0)
    assert aborted.value.winerror == 995
    windows.failures["GetOverlappedResult"] = [996] * 1000
    with pytest.raises(Win32CallError) as unfinished:
        api.finish_overlapped(windows.pipe, operation, 0.01)
    assert unfinished.value.winerror == 996
    assert windows.failures["GetOverlappedResult"]


@pytest.mark.parametrize(("last_error", "fails"), [(1168, False), (6, True), (5, True)])
def test_cancel_ignores_only_nothing_to_cancel(
    windows: _Windows, api: Any, last_error: int, fails: bool
) -> None:
    api.cancel_io(windows.pipe)
    assert windows.named("CancelIoEx") == [(77, None)]
    windows.cancel_result = 0
    windows.last_error = last_error
    if fails:
        with pytest.raises(Win32CallError) as failure:
            api.cancel_io(windows.pipe)
        assert failure.value.winerror == last_error
    else:
        api.cancel_io(windows.pipe)


def test_peek_reports_a_broken_pipe_as_disconnected(windows: _Windows, api: Any) -> None:
    assert api.peek_connected(windows.pipe) is True
    windows.failures["PeekNamedPipe"] = [109]
    assert api.peek_connected(windows.pipe) is False


@pytest.mark.parametrize(
    ("function", "call"),
    [
        ("CreateFile", lambda api, pipe: api.open_pipe(PIPE)),
        ("GetTokenInformation", lambda api, pipe: api.client_identity()),
        ("OpenProcess", lambda api, pipe: api.pipe_server_user_sid(pipe)),
        ("GetSecurityInfo", lambda api, pipe: api.pipe_security(pipe)),
        ("CreateEvent", lambda api, pipe: api.create_overlapped()),
        ("AllocateReadBuffer", lambda api, pipe: api.create_read_buffer(8)),
        ("ReadFile", lambda api, pipe: api.start_read(pipe, bytearray(8), None)),
        (
            "WaitForSingleObject",
            lambda api, pipe: api.wait_overlapped(types.SimpleNamespace(hEvent=None), 0.0),
        ),
    ],
)
def test_no_pywin32_error_crosses_the_seam(
    windows: _Windows, api: Any, function: str, call: Callable[[Any, Any], Any]
) -> None:
    windows.failures[function] = [5]
    with pytest.raises(Win32CallError) as failure:
        call(api, windows.pipe)
    assert failure.value.winerror == 5


@pytest.mark.parametrize("closing", ["pipe", "event", "server"])
def test_no_pywin32_error_crosses_the_seam_on_close(
    windows: _Windows, api: Any, monkeypatch: pytest.MonkeyPatch, closing: str
) -> None:
    broken = _Closable(closing, windows.closed, OTHER_USER_SID)
    broken.close_error = 6
    calls: dict[str, Callable[[], Any]] = {
        "pipe": lambda: api.close_handle(broken),
        "event": lambda: api.close_overlapped(types.SimpleNamespace(hEvent=broken)),
        "server": lambda: api.pipe_server_user_sid(windows.pipe),
    }
    monkeypatch.setattr(sys.modules["win32api"], "OpenProcess", lambda *_args: broken)
    with pytest.raises(Win32CallError) as failure:
        calls[closing]()
    assert failure.value.winerror == 6
    assert closing in windows.closed
