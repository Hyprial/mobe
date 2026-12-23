# Decision record (roster signing keys, 2026-12-21, design sections 2 and 10):
# - The sidecar's installed callback and a completed login only mark the
#   hand-over as pending. The work runs in the existing org-maintenance pass:
#   a sidecar answer may take longer than the callback is allowed to block.
# - A pass with nothing pending compares two integers. It opens no file and
#   takes no lock.
# - A pending hand-over is tried at most once per cycle and makes at most one
#   bounded sidecar request, so other maintenance is delayed by no more.
# - A busy key file is retried without a limit. Any other error is retried six
#   times; then the next sidecar start or login begins again. An answer that a
#   retry cannot change ends the attempt at once. IDENTITY_SETTINGS_UNREADABLE
#   caused by an OSError is a file error: the identity reader wraps it. A
#   symlink (ELOOP) is reported with its own code and ends the attempt.
#   An UNREADABLE machine identity (#1937) is a file error too.
# - At least once, not exactly once: a sidecar restarted during a hand-over may
#   get the same key twice. The sidecar submits only a changed key.
# - A pass that outlives its account, device or daemon does nothing (#1849
#   review). The account, device record and stop event are read again inside
#   the key file lock before a first key is created (the store's ``current``,
#   as in #1854), and once more right before the sidecar request, together with
#   a check that no newer hand-over was marked. A stale pass ends without a
#   warning and never settles a newer request.
# - Accepted: a sign-out between that last check and the request can still
#   send one public key to the local sidecar, which is about to stop. No lock
#   is shared with sign-out, none is held during the request, and the identity
#   transaction lock is not taken here.
# - No login credential is read here (rule T11).
"""Hand this device's public signing key to its sidecar at least once after each start and login."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
import time
from typing import Any

from mobe.identity import IdentityRecordError, UserKey, read_onboarding_identity
from mobe.kernel import machine_identity

_CYCLE_SECONDS = 10.0
_RETRIES = 6
_LOCK_SECONDS = 0.25
_REQUEST_SECONDS = 1.0


def _account(app: Any) -> tuple[str, str] | None:
    """This home's subject and device uid, or ``None`` when signed out or stopping."""
    stopping = getattr(app, "stop_event", None)
    if stopping is not None and stopping.is_set():
        return None
    identity, _, subject = read_onboarding_identity(Path(app.mobe_home))
    if subject is None or identity.owner != app.owner:
        return None
    return subject.user_id, subject.device_uid


def hand_over(app: Any, *, superseded: Callable[[], bool] = lambda: False) -> tuple[str, str] | None:
    """Give the sidecar the current key, creating a missing one; ``None`` without a usable key."""
    found = _account(app)
    if found is None:
        return None
    reading = machine_identity()
    if reading.fingerprint is None:
        raise UserKey.StorageFault
    try:
        key = UserKey.Store(
            state_dir=app.state_dir, owner=app.owner, subject=found[0], device_uid=found[1],
            identity=reading, current=lambda: _account(app),
        ).ensure_absent_only(lock_timeout=_LOCK_SECONDS)
    except UserKey.AccountUnavailable:
        return None
    if key["state"] not in ("unbound", "bound") or superseded() or _account(app) != found:
        return None
    app._tailnet_service.set_signing_key(found[1], key["publicKey"], deadline=_REQUEST_SECONDS)
    return found[1], key["publicKey"]


def _unreadable(error: IdentityRecordError) -> bool:
    """A read of settings.json failed; a symlink or wrong content is a final answer."""
    return error.code == "IDENTITY_SETTINGS_UNREADABLE" and isinstance(error.__cause__, OSError)


class SigningKeyHandover:
    """Pending state of one daemon; only the org-maintenance pass calls ``run``."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._lock = threading.Lock()
        self._requested = self._settled = self._failures = 0
        self._due: float | None = None
        self.handed: tuple[str, str] | None = None

    def request(self) -> None:
        with self._lock:
            self._requested += 1
            self._failures, self._due = 0, None

    def run(self, *, now: float | None = None) -> None:
        if self._requested == self._settled:
            return
        now = time.monotonic() if now is None else now
        stopping = getattr(self._app, "stop_event", None)
        with self._lock:
            requested = self._requested
            if (self._due is not None and now < self._due) or (stopping is not None and stopping.is_set()):
                return
            self._due = now + _CYCLE_SECONDS
        error: Exception | None = None
        limited = final = False
        try:
            handed = hand_over(self._app, superseded=lambda: self._requested != requested)
            final = True
        except UserKey.Busy as busy:
            error = busy
        except Exception as failure:
            error = failure
            final = (
                (isinstance(failure, IdentityRecordError) and not _unreadable(failure))
                or (isinstance(failure, UserKey.Error) and not isinstance(failure, UserKey.StorageFault))
                or getattr(failure, "code", None) == "PEER_UPGRADE_REQUIRED"
            )
            limited = not final
        with self._lock:
            if error is None:
                self.handed = handed
            if requested != self._requested:
                return
            self._failures += limited
            if final or self._failures > _RETRIES:
                self._settled = requested
        if error is not None:
            self._app._log(
                "warn", "org", "org.signing_key_not_handed_over",
                errorType=type(error).__name__, code=getattr(error, "code", None),
                retrying=self._settled != requested,
            )


def handover_for(app: Any) -> SigningKeyHandover:
    """The daemon's one hand-over state; built only when missing, the first concurrent creation wins."""
    existing = app.__dict__.get("_signing_key_handover")
    return existing if existing is not None else app.__dict__.setdefault("_signing_key_handover", SigningKeyHandover(app))
