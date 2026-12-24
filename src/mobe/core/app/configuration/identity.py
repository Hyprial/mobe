"""Daemon owner settings and target identity policy.

Decision: the owner/mode/issuer record authority moved to
``mobe.core.domain.cells.kinds.user.onboarding.identity_record`` and is consumed here
through the identity public face.  This module keeps the daemon's existing
public names as thin aliases so format, validation, and partial-commit
semantics stay identical.  Target classification remains a daemon authority.
"""

from __future__ import annotations

import os
from pathlib import Path

from mobe.identity import (
    IdentityRecordError,
    normalize_issuer,
    read_home_binding,
    read_identity_snapshot,
    read_settings_identity as read_settings_identity,
    read_settings_identity_metadata as read_settings_identity_metadata,
    resolve_node_user_id,
    settings_path,
    write_settings_identity as write_settings_identity,
    write_settings_owner as write_settings_owner,
)
from mobe.kernel import resolve_node_owner as resolve_node_owner
from mobe.kernel import (
    DELIVERABLE_TARGET_KINDS as DELIVERABLE_TARGET_KINDS,
    classify_target_identity as classify_target_identity,
    is_user_id_segment,
    normalize_agent_recipient as normalize_agent_recipient,
    target_deliverable as target_deliverable,
)

_settings_path = settings_path


def bound_user_uid(home: Path, owner: str, user_id: str | None, issuer: str) -> str | None:
    """Return the subject only while the serving account, active login and home binding agree."""
    if not user_id or not issuer or not is_user_id_segment("u." + user_id):
        return None
    try:
        active = read_identity_snapshot(home)
        pinned = read_home_binding(home, pinned_only=True)
        if (
            pinned is None or not active.is_oidc
            or (active.owner, active.user_id) != (owner, user_id)
            or (pinned.owner, pinned.user_id) != (owner, user_id)
            or normalize_issuer(active.issuer or "") != pinned.issuer
            or normalize_issuer(issuer) != pinned.issuer
        ):
            return None
    except (IdentityRecordError, OSError, ValueError):
        return None
    return "u." + user_id


def resolve_user_identity(
    *,
    owner: str | None,
    user_id: str | None,
    mobe_home: Path,
    settings_issuer: str | None,
) -> tuple[str | None, str]:
    """The cell-authority uid of this serving generation and its issuer.

    Resolved once, beside the owner (contract OC0 §1.5): an explicit
    ``user_id`` wins; an explicit ``owner`` without one gives None, since
    the settings file may belong to another account; otherwise
    ``resolve_node_user_id``.  The issuer is the settings issuer only when
    the uid itself came from ``settings.userId``, else the empty string.
    An unusable uid source is None here, so the daemon still serves and only
    the cell runtime refuses (``authority-uid-missing``); ``resolve_node_user_id``
    called directly names the exact record error.
    """

    if user_id is not None:
        return user_id, ""
    if owner is not None:
        return None, ""
    try:
        resolved = resolve_node_user_id(mobe_home=mobe_home)
    except IdentityRecordError:
        return None, ""
    if resolved is None or os.environ.get("MOBE_USER_ID", "").strip():
        return resolved, ""
    return resolved, settings_issuer or ""
