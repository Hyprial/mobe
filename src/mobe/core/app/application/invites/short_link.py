"""The ``org.invite`` short link, asked of the identity port inside the daemon.

Decisions recorded here instead of inline (step 5 L1, plan
``step5-shortlink-plan.md``; t1rd rulings 2026-12-08):

* (B) and B1: the daemon itself refreshes the login and posts the long invite
  link to the short-link service; ``org.invite`` carries the result as
  ``short`` and ``shortLinkReason``.  This module only asks
  ``identity_factory().mint_invite_short_link`` and never sees a token.
* Shape follows ``logout_issuer_revocation``: the issuer is the home's
  identity snapshot issuer and the client id is ``profile_resolver(home)``'s
  (Q3).  A missing dependency or an empty issuer answers
  ``SHORT_LINK_NOT_LOGGED_IN`` and asks nothing; the function never raises,
  an unexpected failure is ``SHORT_LINK_FAILED`` and a reason outside the
  fixed codes is coerced to it, so the long invite never depends on the short
  one.
* Q6: the endpoint is ``SHORT_LINK_ENDPOINT`` from
  ``mobe.core.app.invites.shortlink`` (kept at that path because the rename
  allowlist only shrinks, t257 2026-12-08); ``MOBE_SHORTLINK_ENDPOINT``
  overrides it.  Both assembly points (serving
  and promoted) build one ``InviteShortLinks`` with the onboarding gateway's
  dependencies (A7) and attach it as ``application._invite_short_links``.
* The display budget stays three seconds, as in the former CLI contract.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.core.app.invites.shortlink import SHORT_LINK_ENDPOINT
from mobe.identity import (
    AuthProfile,
    HttpTransport,
    IdentityCredentialPort,
    read_identity_snapshot,
)

SHORT_LINK_DISPLAY_SECONDS = 3.0
SHORT_LINK_REASONS = frozenset(
    {
        "SHORT_LINK_NOT_LOGGED_IN",
        "SHORT_LINK_RELOGIN_REQUIRED",
        "SHORT_LINK_TIMEOUT",
        "SHORT_LINK_TOO_LARGE",
        "SHORT_LINK_TARGET_MISMATCH",
        "SHORT_LINK_REDIRECT_REFUSED",
        "SHORT_LINK_FAILED",
        "SHORT_LINK_REFUSED",
        "SHORT_LINK_UNREACHABLE",
        "SHORT_LINK_INVALID_ANSWER",
        "SHORT_LINK_IDENTITY_BUSY",
        "SHORT_LINK_ISSUER_UNAVAILABLE",
        "SHORT_LINK_ISSUER_MISMATCH",
        "SHORT_LINK_IDENTITY_CHANGED",
    }
)


def short_link_endpoint(environ: Mapping[str, str]) -> str:
    """The short-link endpoint this daemon posts to."""

    return environ.get("MOBE_SHORTLINK_ENDPOINT") or SHORT_LINK_ENDPOINT


def _answer(short: str | None, reason: str | None) -> dict[str, Any]:
    return {"short": short, "shortLinkReason": reason}


def _from_outcome(outcome: Any) -> dict[str, Any]:
    short = getattr(outcome, "short", None)
    reason = getattr(outcome, "reason", None)
    if reason is None and isinstance(short, str) and short.startswith("https://"):
        return _answer(short, None)
    if reason in SHORT_LINK_REASONS:
        return _answer(None, reason)
    return _answer(None, "SHORT_LINK_FAILED")


def invite_short_link(
    home: Path,
    link: str,
    *,
    identity_factory: Callable[[], IdentityCredentialPort] | None = None,
    profile_resolver: Callable[[Path], AuthProfile] | None = None,
    transport: HttpTransport | None = None,
    endpoint: str | None = None,
    display_timeout: float = SHORT_LINK_DISPLAY_SECONDS,
) -> dict[str, Any]:
    """Answer ``{"short", "shortLinkReason"}`` for one invite link; never raises."""

    not_logged_in = _answer(None, "SHORT_LINK_NOT_LOGGED_IN")
    if identity_factory is None or profile_resolver is None or transport is None:
        return not_logged_in
    if not endpoint:
        return not_logged_in
    try:
        issuer = read_identity_snapshot(Path(home)).issuer
    except Exception:
        return not_logged_in
    if not issuer:
        return not_logged_in
    try:
        identity = identity_factory()
    except Exception:
        return _answer(None, "SHORT_LINK_FAILED")
    try:
        client_id = profile_resolver(Path(home)).client_id
        outcome = identity.mint_invite_short_link(
            Path(home),
            link,
            issuer=issuer,
            client_id=client_id,
            transport=transport,
            endpoint=endpoint,
            display_timeout=display_timeout,
        )
        return _from_outcome(outcome)
    except Exception:
        return _answer(None, "SHORT_LINK_FAILED")
    finally:
        try:
            identity.close()
        except Exception:
            pass


@dataclass(frozen=True, slots=True, kw_only=True)
class InviteShortLinks:
    """The short-link dependencies one assembly point chose (A7)."""

    identity_factory: Callable[[], IdentityCredentialPort]
    profile_resolver: Callable[[Path], AuthProfile]
    transport: HttpTransport
    endpoint: str

    def shorten(self, home: Path, link: str) -> dict[str, Any]:
        """Answer ``{"short", "shortLinkReason"}`` for ``link``; never raises."""

        return invite_short_link(
            home,
            link,
            identity_factory=self.identity_factory,
            profile_resolver=self.profile_resolver,
            transport=self.transport,
            endpoint=self.endpoint,
        )


__all__ = [
    "SHORT_LINK_ENDPOINT",
    "SHORT_LINK_REASONS",
    "InviteShortLinks",
    "invite_short_link",
    "short_link_endpoint",
]
