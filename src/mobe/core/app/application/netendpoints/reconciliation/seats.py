"""Validate authority-local organization seat versions for bound device grants.

A seat's account comes from its completed bound redemption. A seat admitted by
an unbound invitation has none, so the first device issued under the same
verified username records its account in the seat issuance; later devices must
carry that account (docs/design/member-device-auto-join-2026-12-24.md).

The device admitted without an account may prove it later. That account is kept
beside the redemption, in ``accounts/`` under the same name, and the redemption,
its issuance and the sidecar's invitation stay as they were: reconciliation
compares those three, and a crash between two of them would withdraw the seat.
An account record counts only while it names the same device and seat.
"""

import json
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    MailboxStoreError,
    existing_seat_issuances,
    read_issuance_state,
)
from mobe.kernel import atomic_json_write, canonical_user_uri, ipc_errors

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


UNREADABLE = (_AdmitFailure, RuntimeError, OSError, ValueError, KeyError, TypeError)


_BOUND, _UNBOUND = "bound", "unbound"
_PROVEN_FIELDS = ("tailnetId", "spaceId", "aclSpaceId", "inviteId", "peer", "deviceId", "uid", "dirAddedAt", "aclAddedAt")


def read_admission(home: Path, space_id: str, invite_id: str) -> tuple[Path, dict[str, Any] | None]:
    """Return the redemption record of one invitation in either format, and its path."""
    path = home / "state" / "org" / "member-admit" / "invites" / f"{redemption_key(space_id, invite_id)}.json"
    if not path.exists():
        return path, None
    raw = json.loads(path.read_text(encoding="utf-8"))
    decision = isinstance(raw, dict) and raw.get("version") != 1
    return path, read_redemption_record(path, space_id=space_id, invite_id=invite_id, decision=decision)


def _account_path(home: Path, admission: dict[str, Any]) -> Path:
    name = redemption_key(admission["spaceId"], admission["inviteId"])
    return home / "state" / "org" / "member-admit" / "accounts" / f"{name}.json"


def admitted_account(home: Path, admission: dict[str, Any]) -> str | None:
    """Return the account of one admission; every reader of an account goes through here.

    The redemption itself comes first. Only when it names no account does the
    account record beside it count, and only for this very admission; a record
    that disagrees with the redemption is ignored. Whether the admission still
    is the current seat is the caller's check, and an account ends with its seat.
    """
    if admission.get("boundSubject"):
        return admission["boundSubject"]
    path = _account_path(home, admission)
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(saved, dict) or set(saved) != {"version", "sub", *_PROVEN_FIELDS} or saved["version"] != 1
        or not isinstance(saved["sub"], str) or not saved["sub"]
    ):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    return saved["sub"] if all(saved[key] == admission[key] for key in _PROVEN_FIELDS) else None


def write_account_record(home: Path, admission: dict[str, Any], subject: str) -> None:
    path = _account_path(home, admission)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_json_write(path, {"version": 1, "sub": subject, **{key: admission[key] for key in _PROVEN_FIELDS}})


def _redeemed_subject(home, version, owner, *, unreadable=None) -> tuple[str | None, str | None]:
    """Return which kind of redemption covers this seat generation, and its proven subject.

    ``bound``: a record names an account, is unfinished or withdrawn; only a
    proven subject counts. ``unbound``: completed without an account. ``None``:
    no record of this seat.

    A record that cannot be read ends the search with its error.  With
    ``unreadable`` it is reported there by file name and the search goes on,
    unless the record names this very seat: then nothing proves the seat.
    """
    expected = version.get("sub")
    kind = proven = None
    for path in (home / "state" / "org" / "member-admit" / "invites").glob("*.json"):
        same_seat = False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise _AdmitFailure("AUTHORITY_UNREACHABLE")
            if (
                raw.get("version") not in (1, 2) or raw.get("uid") != version["principal"]
                or any(raw.get(key) != version[key] for key in ("spaceId", "aclSpaceId", "dirAddedAt", "aclAddedAt"))
            ):
                continue
            if raw.get("state") != "completed":
                kind = _BOUND
                continue
            same_seat = True
            invite = raw["inviteId"]
            if path.stem != redemption_key(version["spaceId"], invite):
                raise _AdmitFailure("AUTHORITY_UNREACHABLE")
            record = read_redemption_record(
                path, space_id=version["spaceId"], invite_id=invite, decision=raw["version"] == 2,
            )
            subject = record.get("boundSubject")
            account = admitted_account(home, record)
            if not account:
                kind = kind or _UNBOUND
                continue
            kind = _BOUND
            if expected is not None and account != expected:
                return _BOUND, None
            expected = account
            if not subject:
                proven = account
                continue
            saved = read_issuance_state(home, version["spaceId"], record["generation"])
        except UNREADABLE as error:
            if unreadable is None:
                raise
            unreadable(path.stem, error)
            if same_seat:
                return _BOUND, None
            continue
        if (
            saved and saved.get("inviteStored") is True and saved.get("storedInviteId") == invite
            and saved.get("sub") == subject and saved.get("preferredUsername") == owner
            and saved.get("devicePublicKey") == record["peer"] and saved.get("tailnetId") == record["tailnetId"]
            and saved.get("seatVersion") is None and not saved.get("seatWithdrawal")
        ):
            proven = subject
    return kind, proven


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


def seat_account(home: Path, admission: dict[str, Any], owner: str) -> str | None:
    """Return the seat's known account, or None when any device grant of this exact seat generation has ``seatWithdrawal``.

    The withdrawal check runs first, whatever the source of the account.
    Otherwise the account is ``admitted_account``, which returns ``boundSubject``
    first, and then the subject recorded by the seat's device grants.
    """
    version = {
        "spaceId": admission["spaceId"],
        "aclSpaceId": admission["aclSpaceId"],
        "principal": admission["uid"],
        "dirAddedAt": admission["dirAddedAt"],
        "aclAddedAt": admission["aclAddedAt"],
    }
    keys = ("aclSpaceId", "principal", "dirAddedAt", "aclAddedAt")
    for grant in existing_seat_issuances(home, admission["spaceId"], None, owner):
        if grant.get("seatWithdrawal") and all(
            grant["seatVersion"].get(key) == version[key] for key in keys
        ):
            return None
    return admitted_account(home, admission) or _issued_subject(home, version, owner)


def pinned_seat_subject(home, version, owner, *, unreadable=None) -> str | None:
    """Return one verified subject for this exact directory and ACL seat generation.

    A seat admitted without an account takes the one its device grants recorded.
    ``unreadable`` receives each unreadable record instead of an error; when the
    issuances themselves cannot be read, nothing proves the seat.
    """
    kind, proven = _redeemed_subject(home, version, owner, unreadable=unreadable)
    if kind != _UNBOUND:
        return proven
    try:
        return _issued_subject(home, version, owner)
    except UNREADABLE as error:
        if unreadable is None:
            raise
        unreadable("issuances", error)
        return None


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
        kind, proven = _redeemed_subject(home, version, owner)
        account = proven if kind == _BOUND else _issued_subject(home, version, owner) or subject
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
