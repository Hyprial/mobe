"""UsageReceipt log recovery: local failures are ReceiptLogUnavailable, torn rows never merge."""
from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.adapters.provider.provider_key_management import storage
from mobe.core.edge.adapters.provider.provider_key_management.storage import receipts
from mobe.identity import ProviderKeys
from mobe.kernel.impl.manysys.fs import private_access

KEY_ID = "pk.mfrggzdfmztwq2lknnwg23tpob"
MAX_SAFE = 2**53 - 1


def _row(**overrides: Any) -> dict[str, Any]:
    row = {
        "at": 1_700_000_000_000, "owner": "casdoor-sub-1", "keyId": KEY_ID, "provider": "openai",
        "agent": "0123abcd-4567-4890-abcd-ef0123456789", "agentId": "a.abcdefghijklmnopqrstuvwxyz",
        "deviceUid": "device-1", "dekVersion": 1, "grantDigest": "a" * 64, "outcome": "injected",
    }
    row.update(overrides)
    return row


def _log(state: Path) -> Path:
    return state / "provider-keys" / "receipts.jsonl"


def test_unavailable_is_a_fixed_message_os_error_not_a_store_code() -> None:
    error = receipts.ReceiptLogUnavailable()
    assert isinstance(error, OSError)
    assert not isinstance(error, ProviderKeys.Error)
    assert str(error) == "usage receipt log unavailable"
    assert storage.ReceiptLogUnavailable is receipts.ReceiptLogUnavailable


class _Overrides:
    def __init__(self, original: Any, **overrides: Any) -> None:
        self._original = original
        vars(self).update(overrides)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._original, name)


def _override_lstat(
    monkeypatch: pytest.MonkeyPatch, target: Path, override: Callable[[os.stat_result], Any],
) -> None:
    real_lstat = Path.lstat

    def lstat(path: Path) -> Any:
        info = real_lstat(path)
        return override(info) if path == target else info

    monkeypatch.setattr(Path, "lstat", lstat)


def _override_windows_owner(
    monkeypatch: pytest.MonkeyPatch, target: Path, active: Callable[[], bool],
) -> None:
    windows = private_access._windows_security()
    assert windows is not None
    security = windows.security
    real_get_descriptor = security.GetNamedSecurityInfo
    foreign_sid = security.CreateWellKnownSid(security.WinWorldSid, None)

    def get_descriptor(name: str, *args: Any) -> Any:
        descriptor = real_get_descriptor(name, *args)
        if Path(name) == target and active():
            return _Overrides(descriptor, GetSecurityDescriptorOwner=lambda: foreign_sid)
        return descriptor

    monkeypatch.setattr(security, "GetNamedSecurityInfo", get_descriptor)


def _forbid_log_write(monkeypatch: pytest.MonkeyPatch, log: Path) -> None:
    log_stat = log.stat()
    real_write = private_access.os.write

    def write(fd: int, data: Any) -> int:
        assert not os.path.samestat(os.fstat(fd), log_stat), "attempted to write an unsafe receipt log"
        return real_write(fd, data)

    monkeypatch.setattr(private_access, "os", _Overrides(private_access.os, write=write))


def test_foreign_owner_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_receipt(tmp_path, _row(at=10))
    log = _log(tmp_path)
    before = log.read_bytes()
    with monkeypatch.context() as patch:
        _forbid_log_write(patch, log)
        if private_access.posix_metadata_enforced():
            _override_lstat(patch, log.parent, lambda info: _Overrides(info, st_uid=info.st_uid + 1))
        else:
            _override_windows_owner(patch, log.parent, lambda: True)
        with pytest.raises(receipts.ReceiptLogUnavailable):
            receipts.append_receipt(tmp_path, _row(at=20))
        with pytest.raises(receipts.ReceiptLogUnavailable):
            receipts.last_used(tmp_path)
    assert log.read_bytes() == before
    assert receipts.last_used(tmp_path) == {KEY_ID: 10}


def test_foreign_owned_log_file_in_own_partition_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_receipt(tmp_path, _row(at=10))
    log = _log(tmp_path)
    before = log.read_bytes()
    log_stat = log.stat()
    posix = private_access.posix_metadata_enforced()
    seen = False

    def fstat(fd: int) -> Any:
        nonlocal seen
        info = os.fstat(fd)
        if not os.path.samestat(info, log_stat):
            return info
        seen = True
        return _Overrides(info, st_uid=info.st_uid + 1) if posix else info

    with monkeypatch.context() as patch:
        _forbid_log_write(patch, log)
        patch.setattr(private_access, "os", _Overrides(private_access.os, fstat=fstat))
        if not posix:
            _override_windows_owner(patch, log, lambda: seen)
        with pytest.raises(receipts.ReceiptLogUnavailable) as caught:
            receipts.append_receipt(tmp_path, _row(at=20))
        assert caught.value.__cause__ is None and caught.value.__suppress_context__
        assert seen
        seen = False
        with pytest.raises(receipts.ReceiptLogUnavailable):
            receipts.last_used(tmp_path)
        assert seen
    assert log.read_bytes() == before
    assert receipts.last_used(tmp_path) == {KEY_ID: 10}


def test_max_safe_integers_round_trip(tmp_path: Path) -> None:
    receipts.append_receipt(tmp_path, _row(at=MAX_SAFE, dekVersion=MAX_SAFE))
    assert receipts.last_used(tmp_path) == {KEY_ID: MAX_SAFE}


def test_unsafe_integers_in_the_log_are_ignored(tmp_path: Path) -> None:
    receipts.append_receipt(tmp_path, _row(at=7))
    with _log(tmp_path).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(_row(at=2**53)) + "\n")
    assert receipts.last_used(tmp_path) == {KEY_ID: 7}


def test_append_after_a_torn_trailing_line_starts_a_new_line(tmp_path: Path) -> None:
    receipts.append_receipt(tmp_path, _row(at=10))
    with _log(tmp_path).open("a", encoding="utf-8") as stream:
        stream.write('{"at":99,"owner":"casdoor-sub-1","keyId":"' + KEY_ID)
    receipts.append_receipt(tmp_path, _row(at=20))
    lines = _log(tmp_path).read_text(encoding="utf-8").split("\n")
    assert lines[-1] == ""
    assert json.loads(lines[-2]) == _row(at=20)
    assert receipts.last_used(tmp_path) == {KEY_ID: 20}


def test_failed_fsync_truncates_the_row_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_receipt(tmp_path, _row(at=10))
    log = _log(tmp_path)
    before = log.read_bytes()
    log_stat = log.stat()
    real_fsync = os.fsync
    injected = False

    def fail_receipt_fsync(fd: int) -> None:
        nonlocal injected
        if os.path.samestat(os.fstat(fd), log_stat):
            injected = True
            raise OSError(5, "synthetic fsync failure")
        real_fsync(fd)

    monkeypatch.setattr(private_access, "os", _Overrides(private_access.os, fsync=fail_receipt_fsync))
    with pytest.raises(receipts.ReceiptLogUnavailable) as caught:
        receipts.append_receipt(tmp_path, _row(at=20))
    assert injected
    assert "synthetic" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert log.read_bytes() == before
    with (tmp_path / "unrelated.jsonl").open("wb") as stream:
        stream.write(b"{}\n")
        stream.flush()
        private_access.os.fsync(stream.fileno())


def test_short_write_failure_truncates_the_partial_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_receipt(tmp_path, _row(at=10))
    before = _log(tmp_path).read_bytes()
    real_write = os.write
    attempts: list[int] = []

    def tearing_write(fd: int, data: Any) -> int:
        attempts.append(fd)
        if len(attempts) == 1:
            return real_write(fd, bytes(data)[:7])
        raise OSError(28, "synthetic disk full")

    monkeypatch.setattr(private_access.os, "write", tearing_write)
    with pytest.raises(receipts.ReceiptLogUnavailable):
        receipts.append_receipt(tmp_path, _row(at=20))
    monkeypatch.undo()
    assert len(attempts) == 2
    assert _log(tmp_path).read_bytes() == before
    receipts.append_receipt(tmp_path, _row(at=30))
    assert receipts.last_used(tmp_path) == {KEY_ID: 30}


def test_rollback_never_cuts_a_concurrent_committed_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_receipt(tmp_path, _row(at=1))
    log_stat = _log(tmp_path).stat()
    real_fsync = os.fsync
    failing_thread = threading.get_ident()
    outcome: list[BaseException | None] = []

    def concurrent_append() -> None:
        try:
            receipts.append_receipt(tmp_path, _row(at=2))
        except BaseException as error:  # pragma: no cover - surfaced by the assertion below
            outcome.append(error)
        else:
            outcome.append(None)

    other = threading.Thread(target=concurrent_append)

    def failing_fsync(fd: int) -> None:
        if threading.get_ident() != failing_thread or not os.path.samestat(os.fstat(fd), log_stat):
            real_fsync(fd)
            return
        other.start()
        other.join(timeout=0.5)
        raise OSError(28, "synthetic disk full")

    monkeypatch.setattr(private_access, "os", _Overrides(private_access.os, fsync=failing_fsync))
    with pytest.raises(receipts.ReceiptLogUnavailable):
        receipts.append_receipt(tmp_path, _row(at=3))
    other.join(timeout=5)
    monkeypatch.undo()
    assert not other.is_alive()
    assert outcome == [None]
    rows = [json.loads(line) for line in _log(tmp_path).read_text(encoding="utf-8").splitlines()]
    assert rows == [_row(at=1), _row(at=2)]


@pytest.fixture(params=("native", "metadata") if hasattr(os, "mkfifo") else ("metadata",))
def fifo_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[bool]:
    log = _log(tmp_path)
    receipts.append_receipt(tmp_path, _row())
    native = request.param == "native"
    if native:
        log.unlink()
        os.mkfifo(log, 0o600)
    before = None if native else log.read_bytes()
    with monkeypatch.context() as patch:
        _forbid_log_write(patch, log)
        if not native:
            log_stat = log.stat()

            def as_fifo(info: os.stat_result) -> Any:
                return _Overrides(info, st_mode=stat.S_IFIFO | stat.S_IMODE(info.st_mode))

            def fstat(fd: int) -> Any:
                info = os.fstat(fd)
                return as_fifo(info) if os.path.samestat(info, log_stat) else info

            _override_lstat(patch, log, as_fifo)
            patch.setattr(private_access, "os", _Overrides(private_access.os, fstat=fstat))
        yield native
    if before is not None:
        assert log.read_bytes() == before
        assert receipts.last_used(tmp_path) == {KEY_ID: _row()["at"]}


def test_a_fifo_at_the_log_path_refuses_the_read_without_blocking(tmp_path: Path, fifo_log: bool) -> None:
    outcome: list[object] = []

    def read() -> None:
        try:
            outcome.append(receipts.last_used(tmp_path))
        except BaseException as error:
            outcome.append(error)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout=5)
    if reader.is_alive():
        if fifo_log:
            os.close(os.open(_log(tmp_path), os.O_WRONLY | os.O_NONBLOCK))
            reader.join(timeout=5)
        pytest.fail("reading the receipt log blocked on a FIFO")
    assert len(outcome) == 1 and isinstance(outcome[0], receipts.ReceiptLogUnavailable)


@pytest.mark.usefixtures("fifo_log")
def test_a_fifo_at_the_log_path_refuses_the_append(tmp_path: Path) -> None:
    with pytest.raises(receipts.ReceiptLogUnavailable):
        receipts.append_receipt(tmp_path, _row())


def test_a_deeply_nested_row_is_skipped_like_any_unparseable_row(tmp_path: Path) -> None:
    receipts.append_receipt(tmp_path, _row(at=1_700_000_000_005))
    with _log(tmp_path).open("a", encoding="ascii") as handle:
        handle.write("[" * 100_000 + "\n")
    assert receipts.last_used(tmp_path) == {KEY_ID: 1_700_000_000_005}
