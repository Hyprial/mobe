"""Owner-only organization display-name updates and request handling."""

from __future__ import annotations

import unicodedata
import uuid
from typing import Any

from mobe.identity import directory_owner_principal
from mobe.kernel import DaemonRequestError, ipc_errors


def validate_name(value: object) -> str:
    """Return a trimmed, nonempty display name without Unicode control characters."""

    if not isinstance(value, str):
        raise ValueError("name must be a string")
    name = value.strip()
    if not name:
        raise ValueError("name must not be empty")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise ValueError("name must not contain control characters")
    return name


def _target(org: str, space_id: str) -> None:
    try:
        parsed = uuid.UUID(space_id)
    except (AttributeError, ValueError) as error:
        raise ValueError("spaceId must be a canonical UUID4") from error
    if parsed.version != 4 or str(parsed) != space_id or org != f"group-{space_id}":
        raise ValueError(
            "org and spaceId must be the same canonical group-UUID4 identity"
        )


def _failure(code: str, message: str, details: dict[str, Any] | None = None) -> Exception:
    from ..service import OrgNetworkError

    return OrgNetworkError(code, message, details)


def _denied() -> Exception:
    return _failure(
        "ORG_ACTION_NOT_AUTHORIZED",
        "only the current owner of an active, bound organization may rename it",
    )


def _required(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, f"{label} must be a non-empty string"
        )
    return value


def rename_org(service: Any, org: str, space_id: str, name: str) -> dict[str, str]:
    """Rename the directory metadata after checking its exact stable identity."""

    committed_name = validate_name(name)
    _target(org, space_id)
    matches = [
        space
        for space in service._fs.spaces()
        if space.name == org and space.space_id == space_id
    ]
    if len(matches) != 1:
        raise _failure(
            "unknown-space",
            "organization directory is not joined",
            {"org": org, "spaceId": space_id},
        )
    space = matches[0]
    if (
        directory_owner_principal(service._owner) != directory_owner_principal(space.owner)
        or service._org_state(org) != "active"
    ):
        raise _denied()
    bound = service._org_cell_bound(org, space_id)
    if bound is None:
        raise _failure(
            "unavailable",
            "organization cell binding is unavailable",
            {"spaceId": space_id},
        )
    if bound is not True:
        raise _denied()
    service._fs.update_space_meta(space_id, {"orgName": committed_name})
    readback = service._fs.space_meta(space_id).get("orgName")
    if readback != committed_name:
        raise _failure(
            "unavailable",
            "organization name readback did not match",
            {"spaceId": space_id},
        )
    return {"spaceId": space_id, "name": committed_name}


def ipc_org_rename(app: Any, params: dict[str, Any]) -> dict[str, str]:
    """Dispatch one owner rename through the organization actor."""

    if params.keys() - {"spaceId", "name"}:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "org.rename accepts only spaceId and name",
        )
    space_id = _required(params.get("spaceId"), "spaceId")
    name = _required(params.get("name"), "name")
    org = f"group-{space_id}"
    try:
        validate_name(name)
        _target(org, space_id)
    except ValueError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
    from ..ipc import _org_actors, _translate

    actors = _org_actors(app)
    try:
        with actors.use_org(org) as actor:
            return actor.org_rename(space_id, name)
    except DaemonRequestError:
        raise
    except Exception as error:
        if getattr(error, "code", None) == "ORG_ACTION_NOT_AUTHORIZED":
            raise DaemonRequestError(
                "ORG_ACTION_NOT_AUTHORIZED", str(error)
            ) from error
        raise _translate(error) from error
    finally:
        actors.prune_if_unowned(org)


__all__ = ["ipc_org_rename", "rename_org", "validate_name"]
