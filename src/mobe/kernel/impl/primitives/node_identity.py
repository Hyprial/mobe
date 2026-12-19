"""Canonical local node-id resolution and shared device-id validation rule.

The node id lives in one file in the MOBE home, minted once when the home
is created (owner decision, 2026-11-20).  The host name is never read for
identity; an existing install writes its old value into the file once (see
the migration guide named in :class:`NodeIdNotConfigured`).

Decision (service device-id rule, 2026-12-11): the device-id character pattern
(``DEVICE_ID_PATTERN``) and maximum length (``DEVICE_ID_MAX_LENGTH``) live here
beside ``mint_node_id`` and are exported through ``mobe.kernel`` so the request
catalog, service-connect, forwarding wire codecs, and desired-state cache all
enforce one definition that accepts minted ``d.<32 hex>`` ids.

Decision (core boundary slice 1, 2026-12-19, #1332): ``identity_slug`` moved
here from ``core/app/identity/impl/identity_slug.py`` and is exported through
``mobe.kernel``.  It is pure string normalization shared across cells,
user-key stores, and the legacy identity facade without pulling in any
``core/domain/cells`` package initialization on network or messaging paths.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.kernel.impl.configuration.home import configured_mobe_home

_LOG = logging.getLogger(__name__)

NODE_ID_FILE = "node-id"
MIGRATION_GUIDE = "docs/guides/migration-im-push-by-agent-binding.md"
DEVICE_ID_MAX_LENGTH = 200
DEVICE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
_DEVICE_ID_RE = re.compile(
    r"\A" + DEVICE_ID_PATTERN.removeprefix("^").removesuffix("$") + r"\Z"
)


def is_valid_device_id(value: object) -> bool:
    """Whether *value* satisfies the shared device-id rule (length 1..200)."""

    return (
        isinstance(value, str)
        and 1 <= len(value) <= DEVICE_ID_MAX_LENGTH
        and _DEVICE_ID_RE.fullmatch(value) is not None
    )


def identity_slug(value: str) -> str:
    """A host-side lookup-key slug for an identity segment (owner/machine).

    ``owner_key``/``machine_key`` are not credentials: they are dict keys for
    the binding store and components of the squire session reference
    (``squire:<owner_key>:<machine_key>``), so a deterministic normalization
    of the identity they label is a sound default for them.
    """

    slug = re.sub(r"[^a-z0-9._-]+", "-", value.strip().lower()).strip("-")
    if not slug:
        raise ValueError(f"cannot derive a lookup key from {value!r}")
    return slug


class NodeIdNotConfigured(ValueError):
    """The home has no usable node-id file and ``MOBE_NODE_ID`` is unset."""

    code = "NODE_ID_NOT_CONFIGURED"

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.data: dict[str, Any] = {"path": str(path), "guide": MIGRATION_GUIDE}
        super().__init__(
            f"node id file {reason}: {path}; see {MIGRATION_GUIDE} "
            "(section: node id file)"
        )


def node_id_path(home: Path) -> Path:
    """Where *home* keeps its node id."""

    return Path(home) / NODE_ID_FILE


def mint_node_id(home: Path) -> str:
    """Write a fresh ``d.<32 hex>`` node id into *home* and return it.

    Exclusive create: an existing file is never replaced.
    """

    value = f"d.{secrets.token_hex(16)}"
    with node_id_path(home).open("x", encoding="utf-8") as stream:
        stream.write(value + "\n")
    return value


def read_node_id(home: Path) -> str:
    """The stripped content of *home*'s node-id file; refuse missing or empty."""

    path = node_id_path(home)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise NodeIdNotConfigured(path, "is missing") from None
    if not value:
        raise NodeIdNotConfigured(path, "is empty")
    return value


def resolve_node_id(
    environ: Mapping[str, str] | None = None,
    *,
    warn: Callable[[str], object] | None = None,
) -> str:
    """Return ``MOBE_NODE_ID`` or the value in the home's node-id file.

    An explicitly configured but empty value is ignored with one warning.
    No caller may receive an empty node id.
    """

    source = os.environ if environ is None else environ
    if "MOBE_NODE_ID" in source:
        configured = source["MOBE_NODE_ID"].strip()
        if configured:
            return configured
        message = (
            "MOBE_NODE_ID is empty after trimming; ignoring it and reading "
            "the home's node-id file"
        )
        (warn or _LOG.warning)(message)
    return read_node_id(configured_mobe_home(source)[0])
