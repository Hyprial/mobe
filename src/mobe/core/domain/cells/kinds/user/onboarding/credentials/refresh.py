"""The single refresh-grant flight of one home (KP-270 / KP-271).

Decisions recorded here instead of inline:

* Moved unchanged from ``mobe.core.app.login.flow`` (step 2 of the org-join
  mint, approved by t1rd 2026-12-07) so the CLI refresh and the member-side
  org-join mint share one implementation.  The CLI keeps a thin wrapper that
  takes the lock and converts errors; the mint reaches this module through
  ``IdentityCredentialService``.
* Precondition: the caller holds the home's ``IdentityTransactionLock``.
  Under it: re-read the credential, check the intent, discovery, persist the
  intent, token request, clear the intent on an OAuth 4xx refusal and keep it
  otherwise, compare-and-swap the rotated refresh token, clear the intent.
* Network and the credential write are injected (``fetch_endpoints``,
  ``post_token``, ``write_credential``).  Whatever they raise propagates
  unchanged and leaves the intent in place, except for a token request that
  never left this device: the connection was refused or the name was not found.
  That proves the token was not spent, so the intent is cleared (t1rd ruling
  2026-12-25).  A timeout or a lost connection proves nothing and keeps it.
  The daemon's transport hides the system error and raises ``HttpTransportError``
  with ``not_connected`` instead.  No redirect can lead here: ``OidcClient``
  never follows one, so a 3xx is an answer and keeps the intent.
* ``RefreshError`` is an ``IdentityError`` whose codes and messages equal the
  former ``LoginError`` ones; ``status`` and ``oauth_refused`` tell an OAuth
  4xx refusal from an unproven answer, both of which are ``REFRESH_FAILED``.
* The sign-in service's own busy answer (``LoginServiceBusy``) is the one
  non-OAuth answer that proves the token was not spent (#2504; t1rd ruling
  2026-12-24, which leaves the KP-271 rule for unknown outcomes as it is).
  The intent is cleared, ``RefreshBusy`` is raised, and this home sends no
  refresh before the wait is over.  The wait is kept here, in memory per home,
  because every refresh passes here under the identity lock, so all callers
  share it.  A usable hint from the service is followed up to a limit;
  otherwise the wait doubles up to the same limit.  A random part keeps
  devices from returning together, and an accepted refresh forgets the wait.
  The wait belongs to the login that was turned away: its identity generation
  survives a rotation, while every sign-in reserves a new one, so a new login
  is not held by the wait of the one it replaced (t3bc 2026-12-24).
* A process that ends must not lose the answer to a refresh it already sent
  (#2557).  ``settle_login_refresh`` belongs to such a stop: from its first
  call on this home sends no refresh, and each call waits, within the
  caller's limit, until the running one has stored its result.  A refresh that has not
  been sent is refused before its intent is written, so the login stays
  usable.  When the service does not answer in time the process leaves and
  the intent stays, as KP-271 requires.  Nothing reopens the gate because the
  process is about to end; a close that keeps the process does not call this.
* ``TokenSet`` returns the access token and the answer's ``id_token``; neither
  is persisted nor shown in ``repr``.

Logout revocation (plan ``step3-logout-revocation-plan.md``; t1rd and t257
rulings 2026-12-08) lives here too, not in a new module: the ``credentials``
directory is at its seven-file budget, and revocation shares the intent
functions with the refresh flight.

* Constraint: a refresh token the issuer already revoked must never be used
  again.  BetterAuth revokes the whole token family (every device of the
  account under this client) when a revoked refresh is sent to the token
  endpoint or revoked a second time, so a revocation that reached the issuer
  while the local delete never happened would log out every device on the
  next refresh, mint or second revocation.
* Why the intent file is reused: before the POST, ``revoke_locked`` writes the
  current refresh token's SHA-256 into ``refresh-intent.json`` with the same
  ``_record_intent`` the refresh flight uses.  The refresh flight (CLI refresh
  and org-join mint alike) already refuses with ``REFRESH_INTERRUPTED`` when
  the intent names the current token, and a later revocation answers
  ``skipped``, so one durable marker closes the crash window for all three
  without a second file.  The intent is never cleared after a revocation;
  logout deletes the login next, the intent turns stale, and the next login's
  first refresh clears it.  The intent is written only after discovery
  succeeded, so an offline logout does not spend the marker.
* The result is one of five values, the rule fixed by t1rd 2026-12-08:
  ``revoked`` = the issuer confirmed (HTTP 200); ``refused`` = the issuer
  answered 4xx; ``unreachable`` = we tried to reach the issuer but got no
  confirmation (discovery failed, timeout, 3xx, or the POST was sent and the
  answer was 5xx or unknown), so the login on the server may still be valid;
  ``skipped`` = we deliberately sent nothing (no credential, no revocation
  endpoint, or withheld for safety: a pending refresh intent, the identity
  lock busy, or the ``lock_held`` check failing); ``not-attempted`` stays
  for a logout that never asked.  ``revoke_locked`` returns the first four.
* Revocation never raises for an issuer outcome and never reports the token:
  the return value is a fixed word and nothing is logged.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import random
import socket
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mobe.core.runtime.ports import HttpTransportError
from mobe.kernel import ipc_errors, write_private_file_atomic

from ..ports import AuthProfile, HttpTransport, IdentityError
from .credential_store import (
    CREDENTIAL_VERSION,
    IdentityCredential,
    credential_path,
    read_login_credential,
)
from .oidc import LoginServiceBusy, OidcClient, _token_error

REFRESH_GRANT_TYPE = "refresh_token"
REFRESH_INTENT_FILENAME = "refresh-intent.json"
_BUSY_FIRST_WAIT_S = 15.0
_BUSY_LONGEST_WAIT_S = 300.0
_BUSY_SPREAD_S = 10.0
_clock = time.monotonic
_busy_homes: dict[Path, _BusyWait] = {}
_traffic = threading.Condition()
_sending: set[Path] = set()
_stopping: set[Path] = set()


class RefreshError(IdentityError):
    """A refused refresh; ``status`` is the token endpoint's HTTP status, if any."""

    def __init__(
        self,
        code: str,
        message: str,
        data: Mapping[str, Any] | None = None,
        *,
        status: int | None = None,
        oauth_refused: bool = False,
    ) -> None:
        super().__init__(code, message, data)
        self.status = status
        self.oauth_refused = oauth_refused


class RefreshBusy(RefreshError):
    """The sign-in service is busy; the login is intact and ``wait`` seconds remain."""

    def __init__(self, wait: float) -> None:
        super().__init__(
            ipc_errors.RATE_LIMITED,
            "the sign-in service is busy; the login is kept, try again later",
            data={"retryAfterMs": math.ceil(wait * 1000)},
        )
        self.wait = wait


@dataclass(frozen=True, slots=True)
class _BusyWait:
    generation: int | None
    until: float
    times: int


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str = field(repr=False)
    id_token: str | None = field(repr=False, default=None)
    expires_in: int | None = None


def _never_sent(error: IdentityError) -> bool:
    """Whether no connection was made for this request, so its body cannot have left the device."""

    cause = error.__cause__
    if isinstance(cause, HttpTransportError):
        return cause.not_connected
    return isinstance(cause, urllib.error.URLError) and isinstance(
        cause.reason, (ConnectionRefusedError, socket.gaierror)
    )


def refresh_locked(
    home: Path,
    *,
    issuer: str,
    client_id: str,
    fetch_endpoints: Callable[[float | None], Any],
    post_token: Callable[[str, Mapping[str, str], float | None], tuple[int, Any]],
    write_credential: Callable[[IdentityCredential, Path], None],
    now: Callable[[], datetime],
    remaining: Callable[[], float | None],
) -> TokenSet:
    """Spend the stored refresh token once; the caller holds the identity lock."""

    path = credential_path(mobe_home=home)
    credential = read_login_credential(mobe_home=home)
    require_issuer(credential, issuer)
    intent = path.parent / REFRESH_INTENT_FILENAME
    pending = _pending_intent(intent)
    if pending is not None:
        if pending in ("", _token_digest(credential.refresh_token)):
            raise RefreshError(
                "REFRESH_INTERRUPTED",
                "an earlier refresh of this login reached the issuer but its "
                "answer was never saved; the stored refresh token may already "
                "be rotated and is not replayed -- re-run mobe login",
                data={"identityGeneration": credential.identity_generation},
            )
        _clear_intent(intent)
    _require_not_busy(home, credential.identity_generation)
    _require_not_stopping(home)
    endpoints = fetch_endpoints(remaining())
    with _sending_refresh(home):
        _record_intent(intent, credential, now)
        try:
            status, payload = post_token(
                endpoints.token_endpoint,
                {
                    "grant_type": REFRESH_GRANT_TYPE,
                    "client_id": client_id,
                    "refresh_token": credential.refresh_token,
                },
                remaining(),
            )
        except LoginServiceBusy as busy:
            _clear_intent(intent)
            raise RefreshBusy(_begin_wait(home, credential.identity_generation, busy.wait)) from None
        except IdentityError as error:
            if _never_sent(error):
                _clear_intent(intent)
            raise
        error = _token_error(status, payload, where="refresh token")
        if error is not None:
            refused = 400 <= status < 500 and isinstance(payload, dict) and isinstance(
                payload.get("error"), str
            )
            if refused:
                _clear_intent(intent)
            raise RefreshError(
                "REFRESH_FAILED",
                f"refreshing the access token failed ({error}); re-run mobe login",
                data=error.data,
                status=status,
                oauth_refused=refused,
            )
        if not isinstance(payload, dict):
            raise RefreshError("REFRESH_FAILED", "refresh response invalid", status=status)
        _busy_homes.pop(home.resolve(), None)
        rotated = payload.get("refresh_token")
        if isinstance(rotated, str) and rotated and rotated != credential.refresh_token:
            _write_rotated_credential(
                home,
                credential,
                IdentityCredential(
                    version=CREDENTIAL_VERSION,
                    issuer=issuer,
                    refresh_token=rotated,
                    obtained_at=now().isoformat(),
                    identity_generation=credential.identity_generation,
                ),
                intent,
                write_credential,
            )
        _clear_intent(intent)
        access = payload.get("access_token")
        if not isinstance(access, str) or not access:
            raise RefreshError(
                "REFRESH_FAILED",
                "refresh response has no usable access_token; re-run mobe login",
                status=status,
            )
        id_token = payload.get("id_token")
        raw_expires = payload.get("expires_in")
        expires_in = raw_expires if type(raw_expires) is int and raw_expires > 0 else None
        return TokenSet(
            access_token=access,
            id_token=id_token if isinstance(id_token, str) and id_token else None,
            expires_in=expires_in,
        )


def _require_not_stopping(home: Path) -> None:
    with _traffic:
        if home.resolve() in _stopping:
            raise RefreshError("REFRESH_STOPPED", "the daemon is stopping; the login is kept")


@contextmanager
def _sending_refresh(home: Path) -> Iterator[None]:
    key = home.resolve()
    with _traffic:
        _require_not_stopping(home)
        _sending.add(key)
    try:
        yield
    finally:
        with _traffic:
            _sending.discard(key)
            _traffic.notify_all()


def settle_login_refresh(home: Path, timeout: float) -> None:
    """Send no further refresh for this home and wait for the running one, at most ``timeout`` seconds."""

    key = Path(home).resolve()
    with _traffic:
        _stopping.add(key)
        _traffic.wait_for(lambda: key not in _sending, timeout)


def _busy_wait(home: Path, generation: int | None) -> _BusyWait | None:
    state = _busy_homes.get(home.resolve())
    return state if state is not None and state.generation == generation else None


def _require_not_busy(home: Path, generation: int | None) -> None:
    state = _busy_wait(home, generation)
    left = 0.0 if state is None else state.until - _clock()
    if left > 0:
        raise RefreshBusy(left)


def _begin_wait(home: Path, generation: int | None, hint: int | None) -> float:
    """Start this login's next wait and return its length; the caller holds the identity lock."""

    previous = _busy_wait(home, generation)
    times = 0 if previous is None else previous.times + 1
    wait = min(_BUSY_LONGEST_WAIT_S, _BUSY_FIRST_WAIT_S * 2 ** min(times, 10) if hint is None else float(hint))
    wait += random.random() * max(_BUSY_SPREAD_S, wait / 2)
    _busy_homes[home.resolve()] = _BusyWait(generation, _clock() + wait, times)
    return wait


def revoke_locked(
    home: Path,
    *,
    issuer: str,
    fetch_endpoints: Callable[[float | None], Any],
    post_revoke: Callable[[str, str, float | None], int],
    now: Callable[[], datetime],
    remaining: Callable[[], float | None],
) -> str:
    """Revoke the stored refresh token once; the caller holds the identity lock."""

    try:
        path = credential_path(mobe_home=home)
        credential = read_login_credential(mobe_home=home)
    except (IdentityError, OSError):
        return "skipped"
    if credential.issuer != issuer:
        return "skipped"
    intent = path.parent / REFRESH_INTENT_FILENAME
    if _pending_intent(intent) in ("", _token_digest(credential.refresh_token)):
        return "skipped"
    try:
        endpoints = fetch_endpoints(remaining())
    except (IdentityError, OSError, http.client.HTTPException):
        return "unreachable"
    url = getattr(endpoints, "revocation_endpoint", None)
    if not isinstance(url, str) or not url:
        return "skipped"
    try:
        _record_intent(intent, credential, now)
    except OSError:
        return "skipped"
    try:
        status = post_revoke(url, credential.refresh_token, remaining())
    except (IdentityError, OSError, http.client.HTTPException):
        return "unreachable"
    if status == 200:
        return "revoked"
    if 400 <= status < 500:
        return "refused"
    return "unreachable"


def revoke_refresh_token(
    home: Path,
    *,
    issuer: str,
    client_id: str,
    transport: HttpTransport,
    now: Callable[[], datetime],
    remaining: Callable[[], float | None],
) -> str:
    """``revoke_locked`` over this package's ``OidcClient``; the caller holds the lock."""

    client = OidcClient(transport)
    profile = AuthProfile(issuer=issuer, client_id=client_id)
    return revoke_locked(
        home,
        issuer=issuer,
        fetch_endpoints=lambda timeout: client.fetch_endpoints(profile, timeout=timeout),
        post_revoke=lambda url, token, timeout: client.revoke_refresh_token(
            url, token=token, client_id=client_id, timeout=timeout
        ),
        now=now,
        remaining=remaining,
    )


def refresh_intent_pending(home: Path) -> bool:
    """Whether the next refresh would be ``REFRESH_INTERRUPTED``; the caller holds the lock.

    Same test as ``refresh_locked``: the intent is unreadable or names the
    stored refresh token.  An intent for another token does not count.
    """

    intent = credential_path(mobe_home=home).parent / REFRESH_INTENT_FILENAME
    pending = _pending_intent(intent)
    if pending is None or pending == "":
        return pending == ""
    try:
        credential = read_login_credential(mobe_home=home)
    except (IdentityError, OSError, ValueError):
        return True
    return pending == _token_digest(credential.refresh_token)


def stored_login_spent(home: Path) -> bool:
    """Whether a readable intent names the stored refresh token; the caller holds the lock.

    Unlike ``refresh_intent_pending`` a file that cannot be read answers False:
    it stops one refresh, but it is no proof that the login has ended.
    """

    try:
        credential = read_login_credential(mobe_home=home)
    except (IdentityError, OSError, ValueError):
        return False
    intent = credential_path(mobe_home=home).parent / REFRESH_INTENT_FILENAME
    return _pending_intent(intent) == _token_digest(credential.refresh_token)


def require_issuer(credential: IdentityCredential, issuer: str) -> None:
    """Refuse a credential that belongs to another issuer."""

    if credential.issuer != issuer:
        raise RefreshError(
            "CREDENTIAL_ISSUER_MISMATCH",
            f"the stored credential belongs to issuer {credential.issuer!r} "
            f"but this profile's issuer is {issuer!r}; re-run "
            "mobe login for this profile",
            data={"credentialIssuer": credential.issuer, "issuer": issuer},
        )


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _pending_intent(path: Path) -> str | None:
    """The recorded digest; ``""`` when an intent exists but cannot be read."""

    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""
    digest = record.get("refreshTokenSha256") if isinstance(record, dict) else None
    return digest if isinstance(digest, str) and digest else ""


def _record_intent(
    path: Path, credential: IdentityCredential, now: Callable[[], datetime]
) -> None:
    record = {
        "version": 1,
        "refreshTokenSha256": _token_digest(credential.refresh_token),
        "identityGeneration": credential.identity_generation,
        "startedAt": now().isoformat(),
    }
    write_private_file_atomic(
        path, json.dumps(record, sort_keys=True).encode("utf-8")
    )


def _clear_intent(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        return


def _write_rotated_credential(
    home: Path,
    read: IdentityCredential,
    rotated: IdentityCredential,
    intent: Path,
    write_credential: Callable[[IdentityCredential, Path], None],
) -> None:
    """Compare-and-swap the rotated refresh token; the caller holds the lock.

    Every locked identity writer is excluded for the whole refresh, so the
    compare only catches a writer that bypassed the lock.  When it fires the
    newer identity wins and the conflict is raised rather than swallowed.
    The intent is dropped only when the stored token differs from the one
    spent; a writer that changed only the generation or removed the file
    leaves the intent, so the spent token is never replayed.
    """

    try:
        current = read_login_credential(mobe_home=home)
    except IdentityError:
        current = None
    if (
        current is None
        or current.refresh_token != read.refresh_token
        or current.identity_generation != read.identity_generation
    ):
        if current is not None and current.refresh_token != read.refresh_token:
            _clear_intent(intent)
        raise RefreshError(
            "CREDENTIAL_WRITE_CONFLICT",
            "secrets/login.json changed while the access token was being "
            "refreshed (a login or logout committed); the rotated refresh "
            "token was discarded -- retry against the current identity",
            data={
                "identityGeneration": read.identity_generation,
                "currentIdentityGeneration": (
                    None if current is None else current.identity_generation
                ),
            },
        )
    write_credential(rotated, credential_path(mobe_home=home))


__all__ = [
    "REFRESH_GRANT_TYPE",
    "REFRESH_INTENT_FILENAME",
    "RefreshBusy",
    "RefreshError",
    "TokenSet",
    "refresh_intent_pending",
    "stored_login_spent",
    "refresh_locked",
    "require_issuer",
    "revoke_locked",
    "revoke_refresh_token",
    "settle_login_refresh",
]
