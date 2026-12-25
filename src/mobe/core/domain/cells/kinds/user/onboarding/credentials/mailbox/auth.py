"""Credential-layer access-token acquisition, bound-issuer verification, and generation/uid checks.

Decisions recorded here instead of inline:

* Mirrors ``mint_org_join_proof``: ``IdentityTransactionLock`` is acquired only
  during the short refresh flight and never held across polling waits or
  mailbox HTTP requests.
* Valid ``mobe`` access tokens are reused solely inside the credential layer's
  private in-memory cache keyed by
  ``(home, normalized_issuer, uid, generation)`` with an expiry skew; resident
  code never caches or observes any token.
* During active use the first caller in the last half of the cache lifetime
  (at most one 60-second poll interval plus the exchange budget) starts the
  same shared exchange without waiting. The original expiry remains a hard
  stop, even if the exchange fails or stalls.
* Every authenticated user-plane request verifies bound deployment/home
  ``(issuer, uid)`` and ``identityGeneration`` both BEFORE sending and AFTER
  receiving the HTTP response; any logout or relogin mid-flight fails closed.
* A login that ended for good is remembered per login generation (#2671): the
  service refused it, or an earlier refresh of it was sent and its outcome
  never stored.  After the usual session check later callers get the same
  refusal from memory, without a request, a refresh or a thread, until a new
  sign-in brings a new generation.  ``login_expired`` compares this memory with
  the non-secret login generation and never reads the intent file, which also
  exists while a normal refresh runs.  So it answers False
  until the first refresh after a start, and on a device that needs no
  access token.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
import http.client
from pathlib import Path
import threading
import time
from typing import Any
from weakref import WeakValueDictionary

from ...home_binding import normalize_issuer, read_home_binding
from ...identity_record import read_identity_snapshot
from ....interface import (
    MailboxError,
    MailboxNotLoggedIn,
    MailboxPrincipal,
    MailboxPrincipalMismatch,
    MailboxUnavailable,
    MailboxWireContract,
)
from ...ports import AuthProfile, HttpTransport, IdentityError, IdentityRecordError
from ..credential_store import (
    read_login_credential,
    read_login_generation,
    write_login_credential,
)
from ..oidc import OidcClient
from ..refresh import RefreshBusy, TokenSet, refresh_intent_pending, refresh_locked, stored_login_spent
from .errors import map_refresh_error

MAILBOX_CLIENT_AUDIENCE = "mobe"
_DEFAULT_CACHE_TTL_S = 60.0
_MAX_CACHE_TTL_S = 300.0
_EXPIRY_SKEW_S = 15.0
_REFRESH_BUDGET_S = 30.0
_REFRESH_LEAD_S = 60.0 + _REFRESH_BUDGET_S


@dataclass(frozen=True, slots=True)
class BoundSession:
    """Verified local identity coordinates for one mailbox operation."""

    issuer: str
    uid: str
    owner: str
    generation: int


@dataclass(frozen=True, slots=True)
class _CachedAccessToken:
    token: str = field(repr=False)
    expires_at: float
    refresh_at: float


def _canonical_uid(value: str) -> str:
    stripped = value.strip()
    return stripped[2:] if stripped.startswith("u.") else stripped


def verify_bound_home_session(
    home: Path,
    principal: MailboxPrincipal,
    *,
    require_generation: bool = True,
) -> BoundSession:
    """Verify deployment/resolved principal agrees with ``settings.json`` and ``homeAccount``."""

    try:
        expected_issuer = normalize_issuer(principal.issuer)
    except ValueError:
        raise MailboxPrincipalMismatch("issuer-invalid") from None
    expected_uid = _canonical_uid(principal.uid)
    if not expected_uid:
        raise MailboxPrincipalMismatch("uid-invalid")

    generation = read_login_generation(home)
    if require_generation and generation is None:
        raise MailboxNotLoggedIn("no-login")
    if principal.generation is not None and generation != principal.generation:
        if generation is None:
            raise MailboxNotLoggedIn("no-login")
        raise MailboxPrincipalMismatch("identity-changed")

    try:
        snapshot = read_identity_snapshot(home)
    except IdentityRecordError:
        raise MailboxNotLoggedIn("identity-record-unusable") from None
    if not (snapshot.is_oidc and snapshot.owner and snapshot.user_id and snapshot.issuer):
        raise MailboxNotLoggedIn("identity-incomplete")

    try:
        snapshot_issuer = normalize_issuer(snapshot.issuer)
        pinned = read_home_binding(home, pinned_only=True)
    except (IdentityRecordError, ValueError):
        raise MailboxPrincipalMismatch("home-binding-unusable") from None
    if pinned is None:
        raise MailboxPrincipalMismatch("home-binding-missing")
    if (pinned.owner, pinned.user_id) != (snapshot.owner, snapshot.user_id):
        raise MailboxPrincipalMismatch("home-binding-differs")
    if snapshot_issuer != pinned.issuer:
        raise MailboxPrincipalMismatch("issuer-differs")
    if expected_issuer != pinned.issuer:
        raise MailboxPrincipalMismatch("issuer-differs")
    if _canonical_uid(pinned.user_id) != expected_uid:
        raise MailboxPrincipalMismatch("home-binding-differs")
    if principal.owner != pinned.owner:
        raise MailboxPrincipalMismatch("owner-differs")

    return BoundSession(
        issuer=expected_issuer,
        uid=pinned.user_id,
        owner=pinned.owner,
        generation=generation if generation is not None else 0,
    )


def recheck_bound_session(home: Path, expected: BoundSession) -> None:
    """Re-verify login generation, owner, uid, and issuer before or after a wire call."""

    current_gen = read_login_generation(home)
    if current_gen is None:
        raise MailboxNotLoggedIn("relogin-required")
    if current_gen != expected.generation:
        raise MailboxPrincipalMismatch("identity-changed")
    refreshed = verify_bound_home_session(
        home,
        MailboxPrincipal(
            issuer=expected.issuer,
            uid=expected.uid,
            owner=expected.owner,
            generation=expected.generation,
        ),
        require_generation=True,
    )
    if refreshed.generation != expected.generation:
        raise MailboxPrincipalMismatch("identity-changed")


@dataclass(slots=True)
class _Refresh:
    future: Future[str] = field(default_factory=Future, repr=False)
    step: str | None = None
    ended: bool = False


class _SessionTokens:
    """Shared by the built-in mailbox and registry clients while a home is in use."""

    def __init__(self) -> None:
        self.guard = threading.Lock()
        self.cache: dict[BoundSession, _CachedAccessToken] = {}
        self.refreshing: dict[BoundSession, _Refresh] = {}
        self.ended: dict[BoundSession, str] = {}


_homes: WeakValueDictionary[Path, _SessionTokens] = WeakValueDictionary()
_homes_guard = threading.Lock()


def _home_tokens(home: Path) -> _SessionTokens:
    with _homes_guard:
        return _homes.setdefault(home.absolute(), _SessionTokens())


def login_expired(home: Path) -> bool:
    """Whether this process learned that the present login can never be refreshed again."""

    with _homes_guard:
        shared = _homes.get(Path(home).absolute())
    if shared is None:
        return False
    with shared.guard:
        generations = {session.generation for session in shared.ended}
    return bool(generations) and read_login_generation(home) in generations


class MailboxAccessTokenProvider:
    """Credential-layer token manager with in-memory reuse and single-flight refresh."""

    def __init__(
        self,
        home: Path,
        *,
        transport: HttpTransport,
        acquire_lock: Callable[[float | None], AbstractContextManager[Any]],
        busy: type[BaseException],
        wire_contract: MailboxWireContract,
        share_session: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._home = Path(home)
        self._transport = transport
        self._acquire_lock = acquire_lock
        self._busy = busy
        self._wire_contract = wire_contract
        self._clock = clock
        self._tokens = _home_tokens(self._home) if share_session else _SessionTokens()

    def invalidate(self, session: BoundSession, rejected: str) -> None:
        with self._tokens.guard:
            cached = self._tokens.cache.get(session)
            if cached is not None and cached.token == rejected:
                self._tokens.cache.pop(session)

    def access_token_for(
        self,
        session: BoundSession,
        *,
        remaining: Callable[[], float],
    ) -> str:
        """Wait only for this caller's budget. The exchange owns its own deadline."""

        shared = self._tokens
        with shared.guard:
            if remaining() <= 0:
                raise MailboxUnavailable("timeout")
            if session in shared.ended:
                raise MailboxNotLoggedIn(shared.ended[session]).at("token")
            now = self._clock()
            cached = shared.cache.get(session)
            if cached is not None and now < cached.refresh_at:
                return cached.token
            if cached is not None and now >= cached.expires_at:
                shared.cache.pop(session)
                cached = None
            flight = shared.refreshing.get(session)
            if flight is None:
                flight = _Refresh()
                shared.refreshing[session] = flight
                if cached is not None:
                    shared.cache[session] = _CachedAccessToken(
                        cached.token, cached.expires_at, cached.expires_at
                    )
                try:
                    threading.Thread(
                        target=self._finish_refresh, args=(session, flight),
                        name="mobe-credential-refresh", daemon=False,
                    ).start()
                except RuntimeError:
                    shared.refreshing.pop(session)
                    if cached is None:
                        raise MailboxUnavailable("refresh-incomplete") from None
            if cached is not None:
                return cached.token
        try:
            return flight.future.result(timeout=remaining())
        except TimeoutError:
            raise MailboxUnavailable("timeout").at(flight.step) from None

    def _finish_refresh(self, session: BoundSession, flight: _Refresh) -> None:
        try:
            flight.future.set_result(self._exchange(session, flight))
        except Exception as error:
            if isinstance(error, (MailboxNotLoggedIn, MailboxPrincipalMismatch)):
                with self._tokens.guard:
                    self._tokens.cache.pop(session, None)
                    if flight.ended and isinstance(error, MailboxNotLoggedIn):
                        ended = self._tokens.ended
                        for old in [known for known in ended if known.generation < session.generation]:
                            del ended[old]
                        ended[session] = error.detail
            flight.future.set_exception(error)
        finally:
            with self._tokens.guard:
                self._tokens.refreshing.pop(session)

    def _renew_later(self, session: BoundSession, wait: float) -> None:
        """Let the token still in use be renewed after a busy service's wait."""

        with self._tokens.guard:
            cached = self._tokens.cache.get(session)
            if cached is not None:
                self._tokens.cache[session] = _CachedAccessToken(
                    cached.token, cached.expires_at, min(cached.expires_at, self._clock() + wait)
                )

    def _exchange(self, session: BoundSession, flight: _Refresh) -> str:
        deadline = self._clock() + _REFRESH_BUDGET_S

        def remaining() -> float:
            return max(0.0, deadline - self._clock())

        tokens = self._refresh_under_lock(session, flight, remaining=remaining)
        try:
            self._wire_contract.verify_access_token_claims(
                tokens.access_token,
                expected_issuer=session.issuer,
                expected_uid=session.uid,
                expected_owner=session.owner,
            )
        except MailboxError:
            raise
        except Exception:
            raise MailboxPrincipalMismatch("token-claims-invalid") from None

        recheck_bound_session(self._home, session)
        ttl = _compute_cache_ttl(tokens.expires_in)
        with self._tokens.guard:
            if ttl > 0:
                expires = self._clock() + ttl
                self._tokens.cache[session] = _CachedAccessToken(
                    token=tokens.access_token,
                    expires_at=expires,
                    refresh_at=expires - min(ttl / 2, _REFRESH_LEAD_S),
                )
            else:
                self._tokens.cache.pop(session, None)
        return tokens.access_token

    def _refresh_under_lock(
        self,
        session: BoundSession,
        flight: _Refresh,
        *,
        remaining: Callable[[], float],
    ) -> TokenSet:
        tokens: TokenSet | None = None
        error: MailboxError = MailboxUnavailable("refresh-incomplete")
        intent_kept = False
        wait_budget = remaining()
        if wait_budget <= 0:
            raise MailboxUnavailable("timeout")
        try:
            with self._acquire_lock(wait_budget):
                credential = read_login_credential(mobe_home=self._home)
                if credential.identity_generation is None:
                    raise MailboxNotLoggedIn("relogin-required")
                if credential.identity_generation != session.generation:
                    raise MailboxPrincipalMismatch("identity-changed")
                try:
                    cred_issuer = normalize_issuer(credential.issuer)
                except ValueError:
                    raise MailboxPrincipalMismatch("credential-issuer-differs") from None
                if cred_issuer != session.issuer:
                    raise MailboxPrincipalMismatch("credential-issuer-differs")
                client = OidcClient(self._transport)
                profile = AuthProfile(
                    issuer=session.issuer, client_id=MAILBOX_CLIENT_AUDIENCE
                )

                def fetch_endpoints(wait: float | None):
                    flight.step = "discovery"
                    return client.fetch_endpoints(profile, timeout=wait)

                def post_token(url: str, data: Any, wait: float | None):
                    flight.step = "token"
                    return client.post_refresh(url, data, wait)

                try:
                    tokens = refresh_locked(
                        self._home,
                        issuer=session.issuer,
                        client_id=MAILBOX_CLIENT_AUDIENCE,
                        fetch_endpoints=fetch_endpoints,
                        post_token=post_token,
                        write_credential=write_login_credential,
                        now=lambda: datetime.now(UTC),
                        remaining=remaining,
                    )
                except Exception:
                    intent_kept = refresh_intent_pending(self._home)
                    flight.ended = intent_kept and stored_login_spent(self._home)
                    raise
        except self._busy:
            error = MailboxUnavailable("identity-busy")
        except MailboxError as failure:
            error = failure
        except IdentityError as failure:
            if isinstance(failure, RefreshBusy):
                flight.step = "token"
                self._renew_later(session, failure.wait)
            error = map_refresh_error(failure, intent_kept=intent_kept)
            if error.detail == "refresh-refused" and failure.data.get("error") == "invalid_grant":
                flight.ended = True
        except TimeoutError:
            error = (
                MailboxNotLoggedIn("relogin-required")
                if intent_kept
                else MailboxUnavailable("timeout")
            )
        except OSError:
            error = (
                MailboxNotLoggedIn("relogin-required")
                if intent_kept
                else MailboxUnavailable("credential-io")
            )
        except http.client.HTTPException:
            error = (
                MailboxNotLoggedIn("relogin-required")
                if intent_kept
                else MailboxUnavailable("issuer-answer-malformed")
            )
        if tokens is None:
            raise error.at(flight.step) from None
        return tokens


def _compute_cache_ttl(expires_in: int | None) -> float:
    if expires_in is None:
        return _DEFAULT_CACHE_TTL_S
    capped = min(float(expires_in), _MAX_CACHE_TTL_S)
    return max(0.0, capped - _EXPIRY_SKEW_S)


__all__ = [
    "BoundSession",
    "MAILBOX_CLIENT_AUDIENCE",
    "MailboxAccessTokenProvider",
    "login_expired",
    "recheck_bound_session",
    "verify_bound_home_session",
]
