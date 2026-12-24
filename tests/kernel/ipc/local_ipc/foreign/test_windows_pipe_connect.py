# Decision record (test_windows_pipe_connect, 2026-12-24):
# - Endpoint validation, busy retry and the owner/server/DACL checks of the
#   Windows foreign-pipe connector, on any host, through FakeWin32ForeignPipeApi.
"""Connecting to a foreign Windows named pipe through the fake seam."""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from mobe.kernel import ForeignLocalIpcOwnerError, LocalIpcStream
from mobe.kernel.impl.manysys.ipc import foreign as foreign_pkg
from mobe.kernel.impl.manysys.ipc.foreign import windows as foreign_windows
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
    FakeClock,
    FakeHandle,
    FakeWin32ForeignPipeApi,
)

_EVERYONE_SID = "S-1-1-0"
_USERS_SID = "S-1-5-32-545"
_AUTH_USERS_SID = "S-1-5-11"
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_INHERIT_ONLY_ACE = 0x8


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "",
        r"C:\state\hc\core\hc.sock",
        "state/hc/core/hc.sock",
        r"\\remote-box\pipe\herdr-core-user-default.sock",
        r"\\.\pipe\\",
        "\\\\.\\pipe\\",
        r"\\.\pipe\.",
        r"\\.\pipe\..",
        r"\\.\pipe\nested\pipe.sock",
        "\\\\.\\pipe\\nul\x00byte",
        "\\\\.\\pipe\\" + ("a" * 248),
    ],
)
def test_windows_rejects_non_local_or_malformed_pipe_names_before_open(
    bad_endpoint: str,
) -> None:
    api = FakeWin32ForeignPipeApi()
    with pytest.raises(OSError) as exc_info:
        foreign_windows.connect_windows_foreign_pipe(
            bad_endpoint, 1.0, api=api
        )
    assert exc_info.value.errno == errno.EINVAL
    assert api.open_calls == []


def test_windows_dispatch_connects_and_round_trips_hc_plain_jsonrpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeWin32ForeignPipeApi()
    api.inbound.extend(
        b'{"jsonrpc":"2.0","id":1,"result":{"generation":1,"version":"0.1.22","framed":false}}\n'
    )
    monkeypatch.setattr(foreign_pkg.sys, "platform", "win32")
    pipe_path = Path(r"\\.\PIPE\herdr-core-acct-mobe-abcdef012345.sock")
    with foreign_pkg.connect_foreign_local_ipc(
        pipe_path, 2.5, win32_api=api
    ) as stream:
        assert isinstance(stream, LocalIpcStream)
        assert api.open_calls == [r"\\.\pipe\herdr-core-acct-mobe-abcdef012345.sock"]
        assert stream.peer_disconnected() is False
        assert stream.supports_tty_handoff() is False
        stream.sendall(
            b'{"jsonrpc":"2.0","id":1,"method":"hello","params":{"generation":1,"framed":false}}\n'
        )
        reply = json.loads(stream.recv(4096).decode("utf-8"))
        assert reply["result"]["version"] == "0.1.22"
        api.connected = False
        assert stream.recv(4096) == b""
        assert stream.peer_disconnected() is True
    assert bytes(api.outbound).startswith(b'{"jsonrpc":"2.0","id":1,"method":"hello"')
    assert len(api.handles) == 1 and api.handles[0].close_count == 1
    assert api.violations == []


@pytest.mark.parametrize(
    ("server_sid", "dacl_aces"),
    [
        pytest.param(
            OTHER_USER_SID,
            (
                (0, 0, FILE_ALL_ACCESS, SYSTEM_SID),
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
            ),
            id="squatter-other-user-forged-dacl",
        ),
        pytest.param(
            Win32CallError(5, "access denied"),
            (
                (0, 0, FILE_ALL_ACCESS, SYSTEM_SID),
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
            ),
            id="unreadable-server-process-token",
        ),
        pytest.param(CURRENT_SID, None, id="null-dacl"),
        pytest.param(CURRENT_SID, (), id="empty-dacl"),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (0, 0, FILE_ALL_ACCESS, _EVERYONE_SID),
            ),
            id="dacl-grants-everyone",
        ),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (0, 0, FILE_ALL_ACCESS, _USERS_SID),
            ),
            id="dacl-grants-builtin-users",
        ),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (0, 0, FILE_ALL_ACCESS, _AUTH_USERS_SID),
            ),
            id="dacl-grants-authenticated-users",
        ),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (0, 0, FILE_ALL_ACCESS, ADMINS_SID),
            ),
            id="dacl-grants-administrators-group",
        ),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (0, 0, FILE_ALL_ACCESS, OTHER_USER_SID),
            ),
            id="dacl-grants-another-user",
        ),
        pytest.param(
            CURRENT_SID,
            (
                (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
                (9, 0, FILE_ALL_ACCESS, CURRENT_SID),
            ),
            id="non-allow-ace-type",
        ),
        pytest.param(
            CURRENT_SID,
            ((0, _INHERIT_ONLY_ACE, FILE_ALL_ACCESS, CURRENT_SID),),
            id="inherit-only-ace",
        ),
        pytest.param(
            CURRENT_SID,
            ((0, 0, _GENERIC_READ, CURRENT_SID),),
            id="read-only-missing-write",
        ),
        pytest.param(
            CURRENT_SID,
            Win32CallError(5, "dacl unreadable"),
            id="dacl-query-error",
        ),
    ],
)
def test_windows_rejects_untrusted_server_or_unsafe_dacl_and_closes_handle(
    server_sid: str | BaseException,
    dacl_aces: tuple[tuple[int, int, int, str], ...] | None | BaseException,
) -> None:
    api = FakeWin32ForeignPipeApi()
    api.server_sid = server_sid
    api.dacl_aces = dacl_aces
    with pytest.raises(PermissionError) as refused:
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=api,
        )
    assert isinstance(refused.value, ForeignLocalIpcOwnerError) is (
        server_sid == OTHER_USER_SID
    )
    assert len(api.handles) == 1
    assert api.handles[0].closed is True
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_windows_failed_close_does_not_hide_why_a_server_was_refused() -> None:
    api = FakeWin32ForeignPipeApi()
    api.server_sid = OTHER_USER_SID
    api.close_error = 6
    with pytest.raises(ForeignLocalIpcOwnerError):
        foreign_windows.connect_windows_foreign_pipe(PIPE, 1.0, api=api)
    assert api.handles[0].close_count == 1


def test_windows_accepts_current_user_only_dacl_with_generic_rights() -> None:
    api = FakeWin32ForeignPipeApi()
    api.dacl_aces = ((0, 0, _GENERIC_READ | _GENERIC_WRITE, CURRENT_SID),)
    with foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        1.0,
        api=api,
    ) as stream:
        assert isinstance(stream, LocalIpcStream)
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_windows_pipe_busy_retries_until_available_and_honours_deadline() -> None:
    api = FakeWin32ForeignPipeApi()
    ready = FakeHandle()
    api.open_plan = [231, 231, ready]
    clock = FakeClock()
    with foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        0.05,
        clock=clock,
        api=api,
    ) as stream:
        assert len(api.open_calls) == 3
        assert clock.sleeps == [0.01, 0.01]
        assert stream._transport._timeout == pytest.approx(0.03)

    busy_api = FakeWin32ForeignPipeApi()
    busy_api.open_plan = [231, 231, 231, 231]
    busy_clock = FakeClock()
    with pytest.raises(TimeoutError, match="timed out"):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            0.025,
            clock=busy_clock,
            api=busy_api,
        )
    assert sum(busy_clock.sleeps) == pytest.approx(0.025)
    assert busy_api.handles == []

    missing_api = FakeWin32ForeignPipeApi()
    missing_api.open_plan = [2]
    with pytest.raises(FileNotFoundError):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=missing_api,
        )
    assert len(missing_api.open_calls) == 1

    denied_api = FakeWin32ForeignPipeApi()
    denied_api.open_plan = [5]
    with pytest.raises(PermissionError):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=denied_api,
        )
    assert len(denied_api.open_calls) == 1


@pytest.mark.parametrize(
    ("owner_sid", "token_owner", "elevated", "outcome"),
    [
        pytest.param(CURRENT_SID, CURRENT_SID, False, None, id="own-user"),
        pytest.param(CURRENT_SID, ADMINS_SID, True, None, id="own-user-seen-elevated"),
        pytest.param(ADMINS_SID, ADMINS_SID, True, None, id="administrators-elevated"),
        pytest.param(ADMINS_SID, CURRENT_SID, True, None, id="administrators-elevated-user-owner"),
        pytest.param(ADMINS_SID, CURRENT_SID, False, "unproven", id="administrators-unelevated"),
        pytest.param(ADMINS_SID, ADMINS_SID, False, "unproven", id="administrators-as-token-owner-unelevated"),
        pytest.param(None, CURRENT_SID, False, "unproven", id="no-owner"),
        pytest.param(OTHER_USER_SID, CURRENT_SID, False, "foreign", id="reused-server-process-number"),
        pytest.param(OTHER_USER_SID, ADMINS_SID, True, "foreign", id="other-user-seen-elevated"),
        pytest.param(SYSTEM_SID, CURRENT_SID, False, "foreign", id="system-owned"),
    ],
)
def test_windows_pipe_object_owner_must_be_this_account(
    owner_sid: str | None, token_owner: str, elevated: bool, outcome: str | None
) -> None:
    api = FakeWin32ForeignPipeApi()
    api.identity = PipeClientIdentity(CURRENT_SID, token_owner, elevated)
    api.owner_sid = owner_sid
    assert api.server_sid == CURRENT_SID
    if outcome is None:
        with foreign_windows.connect_windows_foreign_pipe(PIPE, 1.0, api=api):
            assert api.handles[0].closed is False
    else:
        with pytest.raises(PermissionError) as refused:
            foreign_windows.connect_windows_foreign_pipe(PIPE, 1.0, api=api)
        assert isinstance(refused.value, ForeignLocalIpcOwnerError) is (outcome == "foreign")
    assert api.handles[0].close_count == 1
    assert api.operations == []
    assert api.violations == []


def test_windows_foreign_owner_is_proven_even_when_its_process_is_unreadable() -> None:
    api = FakeWin32ForeignPipeApi()
    api.owner_sid = OTHER_USER_SID
    api.server_sid = Win32CallError(5, "access denied")
    with pytest.raises(ForeignLocalIpcOwnerError):
        foreign_windows.connect_windows_foreign_pipe(PIPE, 1.0, api=api)
    assert api.handles[0].close_count == 1
