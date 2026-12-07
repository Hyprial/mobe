"""Local principals of the org-join port.

Decisions recorded here instead of inline:

* Generation comes only from ``read_login_generation`` (the narrow entry that
  never exposes the refresh token); this module sits in the T11 resident scan
  scope and must not touch the credential readers or writers.
* ``None`` from ``read_login_generation`` means no login on this machine, so
  ``current_principal`` refuses with ``NotLoggedIn`` before anything else.
* ``read_identity_snapshot`` raises ``IdentityRecordError`` for a settings
  record without an owner or with a non-oidc mode; ``current_principal`` maps
  that to ``NotLoggedIn`` as the rule table says.
* ``serving_principal`` wraps ``bound_user_uid`` without re-deciding it, maps a
  corrupt record to ``PrincipalMismatch`` and returns ``generation=None`` when
  no login generation exists (the authority side does not compare generations).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.identity import (
    IdentityRecordError,
    normalize_issuer,
    read_home_binding,
    read_identity_snapshot,
    read_login_generation,
)

from .errors import NotLoggedIn, PrincipalMismatch


@dataclass(frozen=True, slots=True)
class VerifiedPrincipal:
    issuer: str
    uid: str
    generation: int | None


def current_principal(home: Path) -> VerifiedPrincipal:
    generation = read_login_generation(home)
    if generation is None:
        raise NotLoggedIn("no-login")
    try:
        snapshot = read_identity_snapshot(home)
    except IdentityRecordError:
        raise NotLoggedIn("identity-record-unusable") from None
    if not (snapshot.is_oidc and snapshot.owner and snapshot.user_id and snapshot.issuer):
        raise NotLoggedIn("identity-incomplete")
    try:
        pinned = read_home_binding(home, pinned_only=True)
        same_issuer = pinned is not None and normalize_issuer(snapshot.issuer) == pinned.issuer
    except (IdentityRecordError, ValueError):
        raise PrincipalMismatch("home-binding-unusable") from None
    if pinned is None:
        raise PrincipalMismatch("home-binding-missing")
    if (pinned.owner, pinned.user_id) != (snapshot.owner, snapshot.user_id):
        raise PrincipalMismatch("home-binding-differs")
    if not same_issuer:
        raise PrincipalMismatch("issuer-differs")
    return VerifiedPrincipal(snapshot.issuer, "u." + snapshot.user_id, generation)


def serving_principal(home: Path) -> VerifiedPrincipal:
    try:
        snapshot = read_identity_snapshot(home)
    except IdentityRecordError:
        raise PrincipalMismatch("identity-record-unusable") from None
    if not (snapshot.owner and snapshot.user_id and snapshot.issuer):
        raise PrincipalMismatch("identity-incomplete")
    uid = bound_user_uid(home, snapshot.owner, snapshot.user_id, snapshot.issuer)
    if uid is None:
        raise PrincipalMismatch("not-bound")
    return VerifiedPrincipal(snapshot.issuer, uid, read_login_generation(home))
