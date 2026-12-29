# Decision record (N3 uv child environment & KP-433 timeout, 2026-12-12):
# - Honor MOBE_PROXY and both NO_PROXY/no_proxy spellings only when
#   MOBE_AUTOUPDATE_IN_PROCESS_CHILD=1 marks a daemon-initiated upgrade job;
#   unmarked manual upgrades retain ambient proxy behavior.
# - Project marked jobs through daemon_proxy.policy.resolve and
#   ProxySnapshot.child_environment(..., opt_in=True) so direct mode scrubs all
#   ambient proxy aliases, HTTP proxy mode sets both cases of HTTP(S)_PROXY,
#   loopback bypasses are always enforced, and unavailable policies fail closed.
# - Set child-local UV_HTTP_TIMEOUT to 30s by default (KP-433), strictly
#   bounded below UV_INSTALL_TIMEOUT while honoring a valid explicit shorter
#   timeout, without mutating the parent environment.
# - Format uv install failures with fixed exit/timeout/launch categories only;
#   never echo raw uv stderr, stdout, HTTP errors, proxy URLs, or credentials.
"""Installed-mobe discovery, the wheel update channel, the installer receipt and uv guards."""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from pathlib import Path
from threading import Lock, Thread

from mobe.kernel import DaemonRequestError, ipc_errors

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
    manifest_opener,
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
    SERVICE_UV_PATH_ENV,
    UV_INSTALL_TIMEOUT,
    UV_TOOL_DIR_PROBE_TIMEOUT,
    UpdateProbeError,
    auto_upgrade_enabled,
    current_install_kind,
    explicit_auto_upgrade,
    find_uv,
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
from . import staging as staging
from .receipt import (  # noqa: F401
    InstallReceipt,
    installation_lock,
    TRACKS,
    read_install_receipt,
    receipt_path,
    require_idle_install,
    require_recovered_install,
    write_install_receipt,
    write_receipt_track,
)

CHECK_TIMEOUT_SECONDS = 10.0
UV_HTTP_TIMEOUT_DEFAULT = 30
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


class UpdateSettings:
    """Effective update policy for one home and the active installation."""

    def __init__(self, home: Path, *, on_disabled: Callable[[], None] | None = None) -> None:
        self.home = home
        self._lock = Lock()
        self._on_disabled = on_disabled
        self._checking = Lock()

    def read(self) -> Json:
        receipt = read_install_receipt()
        kind = installation_kind(read_installation(), receipt)
        script = kind == INSTALL_KIND_SCRIPT
        return {
            "installKind": kind,
            "track": receipt.track if script and receipt else None,
            "supportedTracks": list(TRACKS) if script else [],
            "autoUpgradeEnabled": auto_upgrade_enabled(self.home, install_kind=kind),
        }

    def check(self) -> Json:
        deadline = time.monotonic() + CHECK_TIMEOUT_SECONDS
        if not self._checking.acquire(blocking=False):
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "An update check is already running.")
        answer: Future[Json] = Future()

        def probe() -> None:
            try:
                result = self._check_manifest(deadline)
            except (OSError, ValueError, RuntimeError) as error:
                answer.set_exception(error)
            else:
                answer.set_result(result)
            finally:
                self._checking.release()

        try:
            Thread(target=probe, name="mobe-update-check", daemon=True).start()
        except RuntimeError:
            self._checking.release()
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Could not start an update check.") from None
        try:
            return answer.result(timeout=max(0, deadline - time.monotonic()))
        except DaemonRequestError:
            raise
        except (OSError, ValueError, RuntimeError):
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Could not check for updates.") from None

    def _check_manifest(self, deadline: float) -> Json:
        receipt = read_install_receipt()
        installed = read_installation()
        if receipt is None or installation_kind(installed, receipt) != INSTALL_KIND_SCRIPT:
            raise DaemonRequestError(ipc_errors.UNSUPPORTED_CAPABILITY, "A script installation is required.")
        wheel = resolve_channel_wheel(receipt.track, opener=manifest_opener(self.home, deadline))
        if time.monotonic() >= deadline or installed != read_installation() or receipt != read_install_receipt():
            raise UpdateProbeError("Update check expired or the installation changed.")
        return {
            "currentVersion": receipt.installed_version, "availableVersion": wheel.version,
            "track": receipt.track, "availableDecision": channel_decision(installed, receipt, wheel),
        }

    def configure(self, params: Mapping[str, object]) -> Json:
        if set(params) == {"track"} and isinstance(params["track"], str) and params["track"] in TRACKS:
            field, value = "track", params["track"]
        elif set(params) == {"enabled"} and isinstance(params["enabled"], bool):
            field, value = "autoUpgradeEnabled", params["enabled"]
        else:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Specify one supported track or boolean enabled.")
        with self._lock:
            retry = "Open the original mobe command to finish recovery, then retry selecting the track."
            if field == "track":
                try:
                    require_recovered_install()
                except OSError as error:
                    raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, retry) from error
            if self.read()["installKind"] != INSTALL_KIND_SCRIPT:
                raise DaemonRequestError(
                    ipc_errors.UNSUPPORTED_CAPABILITY,
                    "Update settings require a script installation. Upgrade developer installs manually.",
                )
            try:
                if isinstance(value, bool):
                    write_auto_upgrade(value, self.home)
                else:
                    write_receipt_track(value)
            except (OSError, ValueError, RecursionError) as error:
                raise DaemonRequestError(
                    ipc_errors.SERVICE_UNAVAILABLE, retry if field == "track" else "Could not save update settings."
                ) from error
            saved = self.read()
            if saved["installKind"] != INSTALL_KIND_SCRIPT or saved[field] != value:
                raise DaemonRequestError(
                    ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "Refresh update settings to verify the change."
                )
            if value is False and self._on_disabled is not None:
                try:
                    self._on_disabled()
                except (OSError, ValueError, RecursionError) as error:
                    raise DaemonRequestError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "Could not confirm automatic retry cancellation.") from error
            return saved
