"""IPC-only identity introspection: ``identity.whoami``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import IdentityPort

from .specs import WHOAMI


def whoami(
    app: IdentityPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.identity_whoami(dict(params))


BINDINGS = ((WHOAMI, whoami),)
