"""Reproducible directory UUIDs for cross-process organization fixtures."""

from hashlib import sha256
from uuid import UUID


def org_key(tag: str) -> str:
    raw = sha256(tag.encode()).digest()[:16]
    return f"group-{UUID(bytes=raw, version=4)}"


def create_params(key: str, parent: str | None = None) -> dict[str, str]:
    values = {"name": "Test organization", "spaceId": key.removeprefix("group-")}
    if parent is not None:
        values["parent"] = parent
    return values
