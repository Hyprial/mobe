"""Observe Codex versions without using them as launch admission gates."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

from mobe.kernel import Logger


_CODEX_USER_AGENT_VERSION = re.compile(
    r"^[^/\s]+/(?P<version>\d+\.\d+\.\d+)(?:[-+][^\s]+)?(?:\s|$)"
)


def warn_if_unrecorded_codex_version(
    initialize: object,
    logger: Logger | None,
    *,
    recorded_versions: Collection[str] = (),
) -> str | None:
    """Warn once for this initialize receipt when its Codex version is new."""

    if logger is None or not isinstance(initialize, Mapping):
        return None
    user_agent = initialize.get("userAgent")
    if not isinstance(user_agent, str):
        return None
    matched = _CODEX_USER_AGENT_VERSION.match(user_agent)
    if matched is None:
        return None
    version = matched.group("version")
    if version not in recorded_versions:
        logger.warn("codex.version.unrecorded", version=version)
    return version
