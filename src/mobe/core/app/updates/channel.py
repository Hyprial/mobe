# Decisions (owner 2026-12-10):
# - Upgrades read the same manifest the installers read:
#   <base>/wheel/<track>/SHA256SUMS on macOS/Linux, and
#   <base>/wheel/<track>/SHA256SUMS.v2 on Windows (falling back to SHA256SUMS
#   only on HTTP 404; a frozen older line is declined as a downgrade). Base is
#   https://dl.hyprial.com, overridable by MOBE_DL_BASE exactly as install.sh /
#   install.ps1 allow (set means set, even to an empty string). The git-tag path
#   is gone; GitHub tags are not read.
# - Selection repeats install.sh's rules and nothing more: two fields, a
#   64-hex digest, an optional leading '*', a safe mobe wheel name with the full
#   platform suffix, exactly one match.  The parity test runs both on one fixture.
# - A wheel is installed only after its SHA-256 matches the manifest.
# - A matching digest or full installed version needs no reinstall. Different
#   local builds of the same public version remain upgrade candidates.
"""The wheel update channel: manifest, platform selection, download and version decision."""

from __future__ import annotations

import hashlib
import http.client
import io
import os
import platform
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from packaging.version import InvalidVersion, Version

from .environment import AUTOUPDATE_CHILD_ENV
from .installation import Installation, UpdateProbeError
from .receipt import InstallReceipt

if TYPE_CHECKING:
    from mobe.core.app.configuration.daemon_proxy import ProxySnapshot

DEFAULT_CHANNEL_BASE = "https://dl.hyprial.com"


CHANNEL_BASE_ENV = "MOBE_DL_BASE"


MANIFEST_NAME = "SHA256SUMS"


WINDOWS_MANIFEST_NAME = "SHA256SUMS.v2"


WINDOWS_WHEEL_PATTERN = "win_amd64"


MANIFEST_TIMEOUT = 120.0


WHEEL_TIMEOUT = 30.0


DECISION_CURRENT = "current"


DECISION_UPGRADE = "upgrade"


DECISION_DOWNGRADE = "downgrade"


_DIGEST = re.compile(r"[0-9a-fA-F]{64}")


_MANAGED_PROXY_ENV = "MOBE_PROXY"


_REDIRECT_ERROR_MESSAGES = frozenset(
    {
        "invalid channel redirect origin",
        "cross-origin channel redirect refused",
    }
)


Opener = Callable[[str, float], Any]


@dataclass(frozen=True, slots=True)
class ChannelWheel:
    """The one wheel a track's manifest offers this platform."""

    track: str
    url: str
    name: str
    sha256: str
    version: str


def channel_base(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    if CHANNEL_BASE_ENV in env:
        return env[CHANNEL_BASE_ENV]
    return DEFAULT_CHANNEL_BASE


def track_url(track: str, environ: Mapping[str, str] | None = None) -> str:
    return f"{channel_base(environ).rstrip('/')}/wheel/{track}"


def platform_pattern(system: str | None = None, machine: str | None = None) -> str:
    """The wheel platform suffix the installers accept for this machine."""

    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    if system == "Darwin" and machine in ("arm64", "x86_64"):
        return f"macosx_[0-9]+_[0-9]+_{machine}"
    if system == "Linux" and machine in ("x86_64", "aarch64"):
        return f"manylinux_[0-9]+_[0-9]+_{machine}([.]manylinux[0-9]+_{machine})?"
    if system == "Windows" and machine.upper() == "AMD64":
        return WINDOWS_WHEEL_PATTERN
    raise UpdateProbeError(f"unsupported platform: {system}/{machine}")


def wheel_version(name: str) -> str:
    """The version part of a wheel name, as install.sh cuts it."""

    return name.removeprefix("mobe-").split("-", 1)[0]


def select_wheel(manifest: str, pattern: str) -> list[tuple[str, str]]:
    """Every (sha256, name) line of the manifest the installers would accept."""

    accepted = re.compile(
        r"mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-" + pattern + r"\.whl"
    )
    matches: list[tuple[str, str]] = []
    for raw in manifest.split("\n"):
        line = raw.removesuffix("\r")
        fields = line.split()
        if len(fields) != 2 or not _DIGEST.fullmatch(fields[0]):
            continue
        name = fields[1].removeprefix("*")
        if accepted.fullmatch(name):
            matches.append((fields[0].lower(), name))
    return matches


def _http_origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise ValueError("invalid channel redirect origin")
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            if _http_origin(req.full_url) != _http_origin(newurl):
                raise ValueError("cross-origin channel redirect refused")
        except ValueError:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener(url: str, timeout: float) -> Any:
    return urllib.request.build_opener(_SameOriginRedirects()).open(url, timeout=timeout)


def managed_child_proxy_snapshot(
    environ: Mapping[str, str] | None = None,
) -> ProxySnapshot | None:
    """Parse the scheduler-projected proxy snapshot inside a managed upgrade job."""

    env = os.environ if environ is None else environ
    if env.get(AUTOUPDATE_CHILD_ENV) != "1":
        return None

    from mobe.core.app.configuration.daemon_proxy.policy import (
        ProxySnapshot,
        normalize as normalize_proxy,
        resolve as resolve_proxy,
    )

    raw_proxy = env.get(_MANAGED_PROXY_ENV)
    if not isinstance(raw_proxy, str) or not raw_proxy:
        return ProxySnapshot(source="unavailable", value=None, no_proxy=())
    bypass_env: dict[str, str] = {}
    for key in ("NO_PROXY", "no_proxy"):
        if key in env:
            bypass_env[key] = env[key]
    if raw_proxy == "direct":
        return resolve_proxy("auto", None, (), environ=bypass_env, system=lambda: {})
    try:
        _, endpoint, _ = normalize_proxy("custom", raw_proxy, ())
    except ValueError:
        return ProxySnapshot(source="unavailable", value=None, no_proxy=())
    assert endpoint is not None
    return resolve_proxy(
        "auto",
        None,
        (),
        environ={"HTTPS_PROXY": endpoint, **bypass_env},
        system=lambda: {},
    )


def _channel_opener(
    environ: Mapping[str, str] | None, opener: Opener | None,
) -> tuple[Opener, bool]:
    if opener is not None:
        return opener, False
    snapshot = managed_child_proxy_snapshot(environ)
    if snapshot is None:
        return _default_opener, False

    from mobe.core.app.configuration.daemon_proxy import handler_for_snapshot

    handler = handler_for_snapshot(snapshot)

    def _open(url: str, timeout: float) -> Any:
        return urllib.request.build_opener(_SameOriginRedirects(), handler).open(
            url, timeout=timeout
        )

    return _open, True


def _download_error_detail(error: Exception, *, managed: bool) -> str:
    if not managed:
        return str(error)

    from mobe.core.app.configuration.daemon_proxy import DaemonProxyTransportError

    if isinstance(error, DaemonProxyTransportError):
        return str(error.reason)
    if isinstance(error, ValueError) and str(error) in _REDIRECT_ERROR_MESSAGES:
        return str(error)
    return "download transport failed"


_MAX_CHECK_MANIFEST_BYTES = 1024 * 1024


def manifest_opener(home: Path, deadline: float) -> Opener:
    """Pin one daemon proxy policy and one budget across the platform manifests."""
    from mobe.core.app.configuration.daemon_proxy import DaemonProxy

    opener = urllib.request.build_opener(_SameOriginRedirects(), DaemonProxy.for_home(home).handler())

    def read(url: str, timeout: float) -> io.BytesIO:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Update check expired.")
        with opener.open(url, timeout=min(remaining, timeout)) as response:
            headers = response.headers
            media_type = headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if response.status == 206 or "Content-Range" in headers or media_type == "multipart/byteranges":
                raise UpdateProbeError("Partial update manifest.")
            declared = headers.get("Content-Length")
            body = response.read(_MAX_CHECK_MANIFEST_BYTES + 1)
        if len(body) > _MAX_CHECK_MANIFEST_BYTES:
            raise UpdateProbeError("Update manifest is too large.")
        if declared is not None and len(body) != int(declared):
            raise UpdateProbeError("Update manifest length mismatch.")
        return io.BytesIO(body)

    return read


def manifest_names(pattern: str) -> tuple[str, ...]:
    """The manifests to try, in order, for one ``platform_pattern`` result."""

    if pattern == WINDOWS_WHEEL_PATTERN:
        return (WINDOWS_MANIFEST_NAME, MANIFEST_NAME)
    return (MANIFEST_NAME,)


def fetch_manifest(
    track: str,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    names: tuple[str, ...] = (MANIFEST_NAME,),
) -> str:
    base = track_url(track, environ)
    open_url, managed = _channel_opener(environ, opener)
    failure = ""
    for index, manifest_name in enumerate(names):
        url = f"{base}/{manifest_name}"
        try:
            with open_url(url, MANIFEST_TIMEOUT) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if code == 404 and index + 1 < len(names):
                continue
            reason = "missing" if code == 404 else "download failed"
            failure = f"{manifest_name} {reason} for track {track} (HTTP {code})"
            break
        except (OSError, ValueError, http.client.HTTPException) as error:
            detail = _download_error_detail(error, managed=managed)
            failure = f"{manifest_name} download failed for track {track}: {detail}"
            break
        else:
            return body.decode("utf-8", errors="replace")
    raise UpdateProbeError(failure)


def resolve_channel_wheel(
    track: str,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> ChannelWheel:
    pattern = platform_pattern(system, machine)
    manifest = fetch_manifest(track, environ=environ, opener=opener, names=manifest_names(pattern))
    matches = select_wheel(manifest, pattern)
    if len(matches) != 1:
        raise UpdateProbeError(
            f"expected exactly one wheel for this platform in track {track}; "
            f"found {len(matches)}"
        )
    digest, name = matches[0]
    return ChannelWheel(
        track=track,
        url=f"{track_url(track, environ)}/{quote(name, safe='')}",
        name=name,
        sha256=digest,
        version=wheel_version(name),
    )


def download_wheel(
    wheel: ChannelWheel,
    directory: Path,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> Path:
    """Download the wheel into ``directory`` and verify it; nothing else is trusted."""

    target = Path(directory) / wheel.name
    open_url, managed = _channel_opener(environ, opener)
    digest = hashlib.sha256()
    writing = False
    try:
        with open_url(wheel.url, WHEEL_TIMEOUT) as response, target.open("wb") as stream:
            writing = True
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                stream.write(chunk)
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        failure = f"wheel download failed: {wheel.name} (HTTP {code})"
    except (OSError, ValueError, http.client.HTTPException) as error:
        detail = _download_error_detail(error, managed=managed)
        failure = f"wheel download failed: {wheel.name}: {detail}"
    else:
        if digest.hexdigest() == wheel.sha256:
            return target
        failure = f"SHA-256 mismatch: {wheel.name} (nothing installed)"
    if writing:
        target.unlink(missing_ok=True)
    raise UpdateProbeError(failure)


def _public_version(value: str | None) -> Version | None:
    if value is None:
        return None
    try:
        return Version(Version(value).public)
    except InvalidVersion:
        return None


def channel_decision(
    installation: Installation,
    receipt: InstallReceipt | None,
    wheel: ChannelWheel,
) -> str:
    """Is the track's wheel the installed one, newer, or older?"""

    if receipt is not None and (
        receipt.wheel_sha256 == wheel.sha256 or installation.version == wheel.version
    ):
        return DECISION_CURRENT
    installed = _public_version(installation.version)
    offered = _public_version(wheel.version)
    if installed is not None and offered is not None and offered < installed:
        return DECISION_DOWNGRADE
    return DECISION_UPGRADE
