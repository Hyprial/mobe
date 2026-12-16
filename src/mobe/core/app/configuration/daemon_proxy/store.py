# Decision record (N1 daemon proxy store, 2026-12-12):
# - Store one private versioned daemon-proxy.json per MOBE_HOME using kernel
#   configured_mobe_home, secure_private_directory, ProcessFileLock,
#   inspect_private_file, read_private_file, and write_private_file_atomic
#   without duplicating platform path, file, or lock implementations.
# - Enforce strict JSON decoding (no duplicate keys, BOM, constants, extra
#   keys, or newer versions) and canonical persisted values verified against
#   the injected normalize callback without echoing raw input in any error.
# - Missing files report Auto at revision 0; unchanged normalized values are
#   no-ops; resets write Auto with an empty exclusion list at revision + 1;
#   uncertain atomic commit I/O raises OutcomeUnknown for fresh-read recovery.
"""Private per-home persistence for daemon proxy configuration."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
from typing import Any

from mobe.kernel import (
    FileLockBusy,
    PrivateAccessUnsupported,
    ProcessFileLock,
    configured_mobe_home,
    inspect_private_file,
    is_directory_link,
    read_private_file,
    secure_private_directory,
    write_private_file_atomic,
)

VERSION = 1
FILENAME = "daemon-proxy.json"
LOCK_FILENAME = ".daemon-proxy.lock"
MAX_BYTES = 65536
MAX_REVISION = 2**53
DEFAULT_LOCK_TIMEOUT = 15.0

_VALID_MODES = frozenset({"auto", "off", "custom"})
_BASE_KEYS = frozenset({"version", "revision", "mode", "noProxy"})
_CUSTOM_KEYS = frozenset({"version", "revision", "mode", "endpoint", "noProxy"})

NormalizeCallback = Callable[[object, object, object], tuple[str, str | None, list[str]]]


class RevisionConflict(RuntimeError):
    """Raised when expected_revision does not match the current persisted revision."""

    def __init__(self, current_revision: int) -> None:
        self.current_revision = current_revision
        super().__init__("daemon proxy revision conflict")


class StoreUnavailable(RuntimeError):
    """Raised when the home, lock, or persisted daemon proxy file is unsafe or unreadable."""

    def __init__(self, message: str = "daemon proxy store is unavailable") -> None:
        super().__init__(message)


class OutcomeUnknown(RuntimeError):
    """Raised when an atomic commit fails with an uncertain persisted outcome."""

    def __init__(self, message: str = "daemon proxy commit outcome is unknown") -> None:
        super().__init__(message)


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StoreUnavailable("daemon proxy state contains duplicate keys")
        result[key] = value
    return result


def _reject_constant(_token: str) -> Any:
    raise StoreUnavailable("daemon proxy state contains invalid constants")


def _build_record(
    revision: int,
    mode: str,
    endpoint: str | None,
    no_proxy: list[str],
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "version": VERSION,
        "revision": revision,
        "mode": mode,
        "noProxy": list(no_proxy),
    }
    if mode == "custom":
        record["endpoint"] = endpoint
    return record


def _default_record() -> dict[str, Any]:
    return {"version": VERSION, "revision": 0, "mode": "auto", "noProxy": []}


class ProxyStore:
    """Locked, atomic, strictly validated store for ``$MOBE_HOME/daemon-proxy.json``."""

    def __init__(
        self,
        home: Path,
        *,
        normalize: NormalizeCallback,
        lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
    ) -> None:
        if not callable(normalize):
            raise TypeError("normalize callback must be callable")
        if (
            isinstance(lock_timeout, bool)
            or not isinstance(lock_timeout, (int, float))
            or not math.isfinite(lock_timeout)
            or lock_timeout < 0
        ):
            raise ValueError("invalid lock timeout")
        self._home = Path(home)
        self._normalize = normalize
        self._lock_timeout = float(lock_timeout)

    def read(self) -> dict[str, Any]:
        """Return the current persisted daemon proxy record or the revision-0 Auto default."""
        home = self._validate_home()
        record, _ = self._read_state(home)
        return record

    def set(
        self,
        *,
        expected_revision: int,
        mode: str,
        endpoint: str | None = None,
        no_proxy: Iterable[str],
    ) -> dict[str, Any]:
        """Validate, compare revision under lock, and atomically persist a replacement."""
        if (
            type(expected_revision) is not int
            or expected_revision < 0
            or expected_revision >= MAX_REVISION
        ):
            raise ValueError("invalid expected revision")
        norm_mode, norm_endpoint, norm_no_proxy = self._normalize_input(
            mode, endpoint, no_proxy
        )
        home = self._validate_home()
        with self._locked(home):
            current, previous_meta = self._read_state(home)
            current_revision = current["revision"]
            if expected_revision != current_revision:
                raise RevisionConflict(current_revision)
            current_endpoint = (
                current.get("endpoint") if current["mode"] == "custom" else None
            )
            if (
                norm_mode == current["mode"]
                and norm_endpoint == current_endpoint
                and norm_no_proxy == current["noProxy"]
            ):
                return _build_record(
                    current_revision, norm_mode, norm_endpoint, norm_no_proxy
                )
            next_revision = current_revision + 1
            if next_revision >= MAX_REVISION:
                raise StoreUnavailable("daemon proxy revision limit reached")
            next_record = _build_record(
                next_revision, norm_mode, norm_endpoint, norm_no_proxy
            )
            payload = (
                json.dumps(next_record, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            if len(payload) > MAX_BYTES:
                raise ValueError("daemon proxy settings exceed size limit")
            self._atomic_commit(home / FILENAME, payload, previous_meta)
            return _build_record(
                next_revision, norm_mode, norm_endpoint, norm_no_proxy
            )

    def _normalize_input(
        self,
        mode: object,
        endpoint: object,
        no_proxy: object,
    ) -> tuple[str, str | None, list[str]]:
        try:
            result = self._normalize(mode, endpoint, no_proxy)
        except ValueError:
            raise
        except Exception:
            raise ValueError("invalid daemon proxy settings") from None
        return self._validate_normalized(result)

    def _validate_normalized(
        self,
        result: object,
    ) -> tuple[str, str | None, list[str]]:
        if not isinstance(result, tuple) or len(result) != 3:
            raise ValueError("invalid daemon proxy settings")
        norm_mode, norm_endpoint, norm_no_proxy = result
        if type(norm_mode) is not str or norm_mode not in _VALID_MODES:
            raise ValueError("invalid daemon proxy settings")
        if norm_mode == "custom":
            if type(norm_endpoint) is not str or not norm_endpoint:
                raise ValueError("invalid daemon proxy settings")
        elif norm_endpoint is not None:
            raise ValueError("invalid daemon proxy settings")
        if not isinstance(norm_no_proxy, list) or any(
            type(item) is not str for item in norm_no_proxy
        ):
            raise ValueError("invalid daemon proxy settings")
        return norm_mode, norm_endpoint, list(norm_no_proxy)

    def _validate_home(self) -> Path:
        try:
            lexical = os.path.abspath(os.fspath(self._home))
            resolved, _ = configured_mobe_home({"MOBE_HOME": lexical})
            if is_directory_link(resolved) or resolved != resolved.resolve():
                raise PrivateAccessUnsupported("unsafe-directory")
            return secure_private_directory(resolved, create=False, mode=0o700)
        except (OSError, PrivateAccessUnsupported, RuntimeError, ValueError):
            raise StoreUnavailable("daemon proxy home is unavailable") from None

    @contextmanager
    def _locked(self, home: Path) -> Iterator[None]:
        lock_path = home / LOCK_FILENAME
        try:
            try:
                before = inspect_private_file(lock_path, mode=0o600)
            except FileNotFoundError:
                try:
                    lock_path.touch(mode=0o600, exist_ok=False)
                except FileExistsError:
                    pass
                before = inspect_private_file(lock_path, mode=0o600)
            lock = ProcessFileLock(lock_path, mode=0o600)
            lock.acquire(timeout=self._lock_timeout)
        except (FileLockBusy, OSError, PrivateAccessUnsupported, RuntimeError):
            raise StoreUnavailable("daemon proxy lock is unavailable") from None
        try:
            try:
                after = inspect_private_file(lock_path, mode=0o600)
                if not os.path.samestat(before, after):
                    raise StoreUnavailable("daemon proxy lock is unavailable")
            except (OSError, PrivateAccessUnsupported):
                raise StoreUnavailable("daemon proxy lock is unavailable") from None
            yield
        finally:
            lock.release()

    def _read_state(
        self, home: Path
    ) -> tuple[dict[str, Any], os.stat_result | None]:
        path = home / FILENAME
        try:
            raw, metadata = read_private_file(path, mode=0o600, max_bytes=MAX_BYTES)
        except FileNotFoundError:
            return _default_record(), None
        except (OSError, PrivateAccessUnsupported):
            raise StoreUnavailable("daemon proxy state is unreadable") from None
        if raw.startswith(b"\xef\xbb\xbf"):
            raise StoreUnavailable("daemon proxy state is noncanonical")
        try:
            parsed = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except StoreUnavailable:
            raise
        except (ValueError, TypeError, RecursionError):
            raise StoreUnavailable("daemon proxy state is corrupt") from None
        return self._decode_persisted(parsed), metadata

    def _decode_persisted(self, parsed: object) -> dict[str, Any]:
        if not isinstance(parsed, dict):
            raise StoreUnavailable("daemon proxy state is invalid")
        version = parsed.get("version")
        if type(version) is not int or version != VERSION:
            raise StoreUnavailable("daemon proxy state version is unsupported")
        revision = parsed.get("revision")
        if type(revision) is not int or revision < 1 or revision >= MAX_REVISION:
            raise StoreUnavailable("daemon proxy state revision is invalid")
        raw_mode = parsed.get("mode")
        if type(raw_mode) is not str or raw_mode not in _VALID_MODES:
            raise StoreUnavailable("daemon proxy state mode is invalid")
        expected_keys = _CUSTOM_KEYS if raw_mode == "custom" else _BASE_KEYS
        if set(parsed.keys()) != expected_keys:
            raise StoreUnavailable("daemon proxy state fields are invalid")
        raw_endpoint = parsed.get("endpoint") if raw_mode == "custom" else None
        if raw_mode == "custom" and (
            type(raw_endpoint) is not str or not raw_endpoint
        ):
            raise StoreUnavailable("daemon proxy state endpoint is invalid")
        raw_no_proxy = parsed.get("noProxy")
        if not isinstance(raw_no_proxy, list) or any(
            type(item) is not str for item in raw_no_proxy
        ):
            raise StoreUnavailable("daemon proxy state exclusions are invalid")
        try:
            normalized = self._validate_normalized(
                self._normalize(raw_mode, raw_endpoint, raw_no_proxy)
            )
        except Exception:
            raise StoreUnavailable("daemon proxy state is noncanonical") from None
        if normalized != (raw_mode, raw_endpoint, raw_no_proxy):
            raise StoreUnavailable("daemon proxy state is noncanonical")
        return _build_record(revision, normalized[0], normalized[1], normalized[2])

    def _atomic_commit(
        self,
        path: Path,
        payload: bytes,
        previous_meta: os.stat_result | None,
    ) -> None:
        def before_publish(_staged: os.stat_result) -> None:
            try:
                current_meta = inspect_private_file(path, mode=0o600)
            except FileNotFoundError:
                if previous_meta is not None:
                    raise StoreUnavailable(
                        "daemon proxy state changed outside lock"
                    ) from None
                return
            except (OSError, PrivateAccessUnsupported):
                raise StoreUnavailable("daemon proxy state is unsafe") from None
            if previous_meta is None or (current_meta.st_dev, current_meta.st_ino) != (
                previous_meta.st_dev,
                previous_meta.st_ino,
            ):
                raise StoreUnavailable("daemon proxy state changed outside lock")

        try:
            write_private_file_atomic(
                path,
                payload,
                mode=0o600,
                before_publish=before_publish,
            )
        except StoreUnavailable:
            raise
        except PrivateAccessUnsupported:
            raise StoreUnavailable("daemon proxy store is unavailable") from None
        except OSError:
            raise OutcomeUnknown("daemon proxy commit outcome is unknown") from None
