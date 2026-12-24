"""Validate authority-local organization seat versions for bound device grants.

A seat's account comes from its completed bound redemption. A seat admitted by
an unbound invitation has none, so the first device issued under the same
verified username records its account in the seat issuance; later devices must
carry that account (docs/design/member-device-auto-join-2026-12-24.md).
"""

import json
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    MailboxStoreError,
    existing_seat_issuances,
    read_issuance_state,
)
from mobe.kernel import canonical_user_uri, ipc_errors

from ..org_admission import (
    _AdmitFailure,
    _inspect_target_membership,
    _local_authority_uri,
    _local_legacy_bindings_strict,
    _subject_aliases,
    _valid_field,
    _validated_cell_org_members,
    _verify_scope_and_parent_chain,
    admission_facade,
    read_redemption_record,
    redemption_key,
)


def _redeemed_subject(home, version, owner) -> tuple[bool, str | None]:
    """Return whether a bound redemption covers this seat generation, and its proven subject."""
    expected = version.get("sub")
    recorded = False
    proven = None
    for path in (home / "state" / "org" / "member-admit" / "invites").glob("*.json"):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
        if (
            raw.get("version") != 2 or raw.get("state") != "completed"
            or raw.get("uid") != version["principal"]
            or any(raw.get(key) != version[key] for key in ("spaceId", "aclSpaceId", "dirAddedAt", "aclAddedAt"))
        ):
            continue
        invite = raw["inviteId"]
        if path.stem != redemption_key(version["spaceId"], invite):
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
        record = read_redemption_record(path, space_id=version["spaceId"], invite_id=invite, decision=True)
        subject = record["boundSubject"]
        if not subject:
            continue
        recorded = True
        if expected is not None and subject != expected:
            return True, None
        expected = subject
        saved = read_issuance_state(home, version["spaceId"], record["generation"])
        if (
            saved and saved.get("inviteStored") is True and saved.get("storedInviteId") == invite
            and saved.get("sub") == subject and saved.get("preferredUsername") == owner
            and saved.get("devicePublicKey") == record["peer"] and saved.get("tailnetId") == record["tailnetId"]
            and saved.get("seatVersion") is None
        ):
            proven = subject
    return recorded, proven


def _issued_subject(home, version, owner) -> str | None:
    """Return the account recorded by device grants issued for this seat generation."""
    keys = ("aclSpaceId", "principal", "dirAddedAt", "aclAddedAt")
    try:
        subjects = {
            row["seatVersion"]["sub"]
            for row in existing_seat_issuances(home, version["spaceId"], None, owner)
            if all(row["seatVersion"].get(key) == version[key] for key in keys)
        }
    except MailboxStoreError as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    if len(subjects) > 1:
        raise _AdmitFailure("MEMBER_CONFLICT")
    return next(iter(subjects), None)


def issued_seat_subject(home, version, owner) -> str | None:
    """Return the account of a seat that no bound redemption covers."""
    recorded, _ = _redeemed_subject(home, version, owner)
    return None if recorded else _issued_subject(home, version, owner)


def pinned_seat_subject(home, version, owner) -> str | None:
    """Return one verified subject for this exact directory and ACL seat generation."""
    recorded, proven = _redeemed_subject(home, version, owner)
    return proven if recorded else _issued_subject(home, version, owner)


def _inspect_existing_seat(app, home, target, acl_space, cell, owner, subject, state):
    if not subject:
        return None
    uid_ref = _subject_aliases(subject)[-1]
    entries = _validated_cell_org_members(cell)
    for ref, entry in entries.items():
        same_subject = ref.removeprefix("user:") == uid_ref
        same_name = entry.get("username") == owner
        if same_name != same_subject:
            return None

    principal = canonical_user_uri(owner)
    authority = _local_authority_uri(app)
    dir_row, acl_row, dir_owner, acl_owner, _, _, roles_active, _ = state
    version: dict[str, Any] = {
        "spaceId": target.space_id,
        "aclSpaceId": acl_space.space_id,
        "principal": principal,
        "sub": subject,
        "authority": target.owner,
        "dirAddedAt": None,
        "aclAddedAt": None,
    }
    if dir_owner and acl_owner and target.owner == principal:
        entry = entries.get(uid_ref, {})
        if (
            authority == canonical_user_uri(uid_ref)
            and _local_legacy_bindings_strict(app, home).get(owner) == uid_ref
            and subject == app.user_id
            and entry.get("username") == owner
            and any(str(member.ref) == uid_ref and member.role == "owner" for member in cell.members)
        ):
            return version
    if (
        not dir_owner and not acl_owner and roles_active and dir_row and acl_row
        and not dir_row.removed_at and not acl_row.removed_at
        and dir_row.mode == "rw" and acl_row.mode in ("ro", "rw")
        and dir_row.added_by == target.owner and acl_row.added_by == acl_space.owner
    ):
        version.update(dirAddedAt=dir_row.added_at, aclAddedAt=acl_row.added_at)
        recorded, proven = _redeemed_subject(home, version, owner)
        account = proven if recorded else _issued_subject(home, version, owner) or subject
        if account == subject:
            return version
    return None


def verified_seat_version(app, *, space_id, tailnet_id, owner, verified_sub):
    """Return the exact proven seat or None for an ordinary new-seat grant."""
    space_id, tailnet_id = _valid_field(space_id), _valid_field(tailnet_id)
    try:
        principal = canonical_user_uri(owner)
    except ValueError as error:
        raise _AdmitFailure(ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED) from error
    _valid_field(owner)
    home_raw = getattr(app, "mobe_home", None)
    if not home_raw:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    home, fs = Path(home_raw), admission_facade(app)
    target, acl_space, cell = _verify_scope_and_parent_chain(
        app, fs, home, tailnet_id=tailnet_id, space_id=space_id, bare_uid=owner,
    )
    state = _inspect_target_membership(
        app, fs, home, space_id=space_id, acl_space_id=acl_space.space_id,
        target=target, target_cell=cell, bare_uid=owner, principal=principal,
        extra_aliases=_subject_aliases(verified_sub) if verified_sub is not None else (),
    )
    if not any(state[4:]):
        return None
    version = _inspect_existing_seat(app, home, target, acl_space, cell, owner, verified_sub, state)
    if version is None:
        raise _AdmitFailure("MEMBER_CONFLICT")
    return version
