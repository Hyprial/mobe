# Decision record (N3 uv child environment & KP-433 timeout, 2026-12-12):
# - Honor MOBE_PROXY and both NO_PROXY/no_proxy spellings only when
#   MOBE_AUTOUPDATE_IN_PROCESS_CHILD=1 marks a daemon-initiated upgrade job;
#   unmarked manual upgrades retain ambient proxy behavior.
# - Project marked jobs through daemon_proxy.policy.resolve and
#   ProxySnapshot.child_environment(..., opt_in=True) so direct mode scrubs all
#   ambient proxy aliases, HTTP proxy mode sets both cases of HTTP(S)_PROXY,
#   loopback bypasses are always enforced, and unavailable policies fail closed.
# - Set child-local UV_HTTP_TIMEOUT to 90s by default (KP-433), strictly
#   bounded below UV_INSTALL_TIMEOUT while honoring a valid explicit shorter
#   timeout, without mutating the parent environment.
# - Format uv install failures with fixed exit/timeout/launch categories only;
#   never echo raw uv stderr, stdout, HTTP errors, proxy URLs, or credentials.
"""Installed-mobe discovery, the wheel update channel, the installer receipt and uv guards."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping

from .channel import (  # noqa: F401
    CHANNEL_BASE_ENV,
    DECISION_CURRENT,
    DECISION_DOWNGRADE,
    DECISION_UPGRADE,
    DEFAULT_CHANNEL_BASE,
    ChannelWheel,
    channel_base,
    channel_decision,
    download_wheel,
    managed_child_proxy_snapshot,
    fetch_manifest,
    platform_pattern,
    resolve_channel_wheel,
    select_wheel,
    track_url,
    wheel_version,
)
from .environment import clear_update_environment as clear_update_environment
from .installation import (  # noqa: F401
    AUTOUPGRADE_DISABLED_REASON,
    AUTOUPGRADE_KEY_ALIASES,
    AUTOUPGRADE_SETTINGS_KEY,
    DEVELOPER_UPGRADE_HINTS,
    INSTALL_KIND_INDEX,
    INSTALL_KIND_LOCAL,
    INSTALL_KIND_SCRIPT,
    INSTALL_KIND_VCS,
    Installation,
    Json,
    UV_INSTALL_TIMEOUT,
    UV_TOOL_DIR_PROBE_TIMEOUT,
    UpdateProbeError,
    auto_upgrade_enabled,
    current_install_kind,
    explicit_auto_upgrade,
    installation_kind,
    installation_origin,
    locate_uv,
    read_installation,
    resolve_uv_tool_dir,
    spawn_pending_restart,
    uv_tool_dir_guard,
    write_auto_upgrade,
)
from . import pending as pending
from .receipt import (  # noqa: F401
    InstallReceipt,
    TRACKS,
    read_install_receipt,
    receipt_path,
    write_install_receipt,
    write_receipt_track,
)

UV_HTTP_TIMEOUT_DEFAULT = 90
_UV_HTTP_TIMEOUT_ENV = "UV_HTTP_TIMEOUT"


def uv_http_timeout(
    environ: Mapping[str, str] | None = None,
    *,
    install_timeout: float | None = None,
) -> int:
    """Return the child-local ``UV_HTTP_TIMEOUT`` bounded strictly below ``UV_INSTALL_TIMEOUT``."""

    source = os.environ if environ is None else environ
    limit = UV_INSTALL_TIMEOUT if install_timeout is None else install_timeout
    ceiling = max(1, math.ceil(limit) - 1)
    default_timeout = min(UV_HTTP_TIMEOUT_DEFAULT, ceiling)
    raw = source.get(_UV_HTTP_TIMEOUT_ENV)
    if not isinstance(raw, str):
        return default_timeout
    trimmed = raw.strip()
    if (
        not trimmed
        or not trimmed.isascii()
        or not trimmed.isdigit()
        or trimmed.startswith("0")
    ):
        return default_timeout
    if len(trimmed) > len(str(ceiling)):
        return ceiling
    return min(int(trimmed), ceiling)


def uv_install_environment(
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a subprocess-only environment for ``uv tool install`` without mutating ``environ``."""

    source = os.environ if environ is None else environ
    timeout = str(uv_http_timeout(source))
    snapshot = managed_child_proxy_snapshot(source)
    if snapshot is None:
        child = dict(source)
    else:
        from mobe.core.app.configuration.daemon_proxy import ProxyUnavailableError

        try:
            child = snapshot.child_environment(source, opt_in=True)
        except ProxyUnavailableError:
            raise UpdateProbeError("daemon proxy policy is unavailable") from None
    child[_UV_HTTP_TIMEOUT_ENV] = timeout
    return child


def uv_install_failure_detail(
    *,
    returncode: int | None = None,
    timeout: float | None = None,
    launch_error: BaseException | None = None,
) -> str:
    """Return a redacted failure summary for ``uv tool install`` without raw child output."""

    if timeout is not None:
        return f"uv tool install timed out after {timeout:g}s"
    if launch_error is not None:
        return f"cannot run uv ({type(launch_error).__name__})"
    if returncode is not None:
        return f"uv tool install failed (exit {returncode})"
    return "uv tool install failed"
