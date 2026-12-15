"""Organization identity keys and replicated display-name projection."""

from __future__ import annotations

from typing import Any

from mobe.identity import is_canonical_uuid4, org_space_name


def org_key_for_space_id(space_id: str) -> str:
    if not is_canonical_uuid4(space_id):
        raise ValueError("spaceId must be a canonical lowercase UUID4")
    return org_space_name(f"group-{space_id}")


def read_org_name(fs: Any, space_id: str) -> str | None:
    try:
        value = fs.space_meta(space_id).get("orgName")
    except (OSError, ValueError, KeyError):
        return None
    return value if isinstance(value, str) else None


__all__ = ["org_key_for_space_id", "read_org_name"]
