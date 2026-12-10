# Decisions (owner 2026-12-10):
# - Upgrades read the same manifest the installers read:
#   <base>/wheel/<track>/SHA256SUMS, base https://dl.hyprial.com, overridable by
#   MOBE_DL_BASE exactly as install.sh / install.ps1 allow (set means set, even
#   to an empty string).  The git-tag path is gone; GitHub tags are not read.
# - Selection repeats install.sh's rules and nothing more: two fields, a
#   64-hex digest, an optional leading '*', a safe mobe wheel name with the full
#   platform suffix, exactly one match.  The parity test runs both on one fixture.
# - A wheel is installed only after its SHA-256 matches the manifest.
# - Change detection follows the manifest: the receipt digest equal to the
#   manifest digest means current.  Otherwise the public version (X.Y.Z.N,
#   local "+g<sha>" ignored) decides: higher or equal-with-new-digest upgrades,
#   lower is a downgrade that only an explicit request installs.
"""The wheel update channel: manifest, platform selection, download and version decision."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from packaging.version import InvalidVersion, Version

from .installation import Installation, UpdateProbeError
from .receipt import InstallReceipt

DEFAULT_CHANNEL_BASE = "https://dl.hyprial.com"


CHANNEL_BASE_ENV = "MOBE_DL_BASE"


MANIFEST_NAME = "SHA256SUMS"


MANIFEST_TIMEOUT = 120.0


WHEEL_TIMEOUT = 300.0


DECISION_CURRENT = "current"


DECISION_UPGRADE = "upgrade"


DECISION_DOWNGRADE = "downgrade"


_DIGEST = re.compile(r"[0-9a-fA-F]{64}")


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
        return "win_amd64"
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


def fetch_manifest(
    track: str,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> str:
    url = f"{track_url(track, environ)}/{MANIFEST_NAME}"
    open_url = _default_opener if opener is None else opener
    try:
        with open_url(url, MANIFEST_TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise UpdateProbeError(
                f"{MANIFEST_NAME} missing for track {track} (HTTP 404)"
            ) from error
        raise UpdateProbeError(
            f"{MANIFEST_NAME} download failed for track {track} (HTTP {error.code})"
        ) from error
    except (OSError, ValueError) as error:
        raise UpdateProbeError(
            f"{MANIFEST_NAME} download failed for track {track}: {error}"
        ) from error
    return body.decode("utf-8", errors="replace")


def resolve_channel_wheel(
    track: str,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> ChannelWheel:
    pattern = platform_pattern(system, machine)
    manifest = fetch_manifest(track, environ=environ, opener=opener)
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
    opener: Opener | None = None,
) -> Path:
    """Download the wheel into ``directory`` and verify it; nothing else is trusted."""

    target = Path(directory) / wheel.name
    open_url = _default_opener if opener is None else opener
    digest = hashlib.sha256()
    try:
        with open_url(wheel.url, WHEEL_TIMEOUT) as response, target.open("wb") as stream:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                stream.write(chunk)
    except (OSError, ValueError) as error:
        raise UpdateProbeError(f"wheel download failed: {wheel.name}: {error}") from error
    if digest.hexdigest() != wheel.sha256:
        target.unlink(missing_ok=True)
        raise UpdateProbeError(
            f"SHA-256 mismatch: {wheel.name} (nothing installed)"
        )
    return target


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

    if receipt is not None and receipt.wheel_sha256 == wheel.sha256:
        return DECISION_CURRENT
    installed = _public_version(installation.version)
    offered = _public_version(wheel.version)
    if installed is not None and offered is not None and offered < installed:
        return DECISION_DOWNGRADE
    return DECISION_UPGRADE
