"""Mirror a verified rolling client bundle into its immutable R2 version directory."""
from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from pathlib import PurePosixPath
import re

from desktop_mirror import CONTENT_TYPES
from desktop_release import _checksums, _json_bytes
from internal_publish import SHA, PublishError
from r2_upload import PUBLIC_BASE, Object, R2, publish_objects

CLIENT_MANIFEST = "clients-manifest.json"
CLIENT_SUMS = "clients-SHA256SUMS"
INSTALL_SUMS = "SHA256SUMS"
ASSET_TYPES = {**CONTENT_TYPES, ".apk": "application/vnd.android.package-archive"}
RELEASE_PLATFORMS = {
    "macos": ("arm64", {".dmg"}),
    "windows": ("x86_64", {".exe"}),
    "linux": ("x86_64", {".AppImage", ".deb"}),
    "android": ("arm64", {".apk"}),
}


def _expected_assets(clients: dict) -> tuple[dict[str, dict], set[str]]:
    if clients.get("platforms") != list(RELEASE_PLATFORMS):
        raise PublishError("rolling clients receipt must name all four client platforms")
    installers = {}
    manifests = set()
    platforms = set()
    for row in clients["files"]:
        platform, arch, name = row["platform"], row["arch"], row["filename"]
        if platform not in RELEASE_PLATFORMS:
            raise PublishError(f"unexpected rolling client platform: {platform!r}")
        expected_arch, extensions = RELEASE_PLATFORMS[platform]
        if (arch != expected_arch or not isinstance(name, str)
                or re.fullmatch(r"[A-Za-z0-9_.+-]+", name) is None
                or PurePosixPath(name).suffix not in extensions or name in installers):
            raise PublishError(f"invalid or repeated rolling client installer: {name!r}")
        installers[name] = row
        manifests.add(f"manifest-{platform}-{arch}.json")
        platforms.add(platform)
    if platforms != RELEASE_PLATFORMS.keys():
        raise PublishError("rolling clients receipt lacks an installer for a required platform")
    return installers, installers.keys() | manifests | {CLIENT_MANIFEST}


def _check_bundle_identity(document: dict, clients: dict, body: bytes) -> None:
    combined = _json_bytes(body, CLIENT_MANIFEST)
    expected = {
        "track": document["track"], "sourceCommit": document["sourceCommit"],
        "version": document["version"], "expectedVersion": document["version"],
        "runId": clients["runId"], "runAttempt": clients["runAttempt"],
        "requestedPlatforms": clients["platforms"], "builtPlatforms": clients["platforms"],
    }
    wrong = [key for key, value in expected.items() if combined.get(key) != value]
    if wrong:
        raise PublishError(f"{CLIENT_MANIFEST} identity mismatch: {', '.join(wrong)}")
    signing = combined.get("signing")
    if not isinstance(signing, dict) or signing.get("mode") != "formal":
        raise PublishError("the rolling client bundle must use formal signing")


def _mirror_objects(document: dict, bodies: dict[str, bytes]) -> tuple[str, list[Object]]:
    track, source, version = document["track"], document["sourceCommit"], document["version"]
    if (track not in ("internal", "nightly") or not SHA.fullmatch(source)
            or re.fullmatch(rf"[0-9]+(?:\.[0-9]+)+\+g{source[:7]}", version) is None):
        raise PublishError("the mirror requires a rolling track, full source commit and matching version")
    clients = document["parts"]["clients"]
    if clients.get("releaseTag") != track or "prerelease" in clients:
        raise PublishError("rolling clients receipt must bind releaseTag to the track")
    if clients.get("conclusion") != "success" or any(
        type(clients.get(key)) is not int or clients[key] < 1 for key in ("runId", "runAttempt", "artifactId")
    ):
        raise PublishError("the mirror requires a successful clients receipt with runId, runAttempt and artifactId")
    installers, names = _expected_assets(clients)
    if bodies.keys() != names | {CLIENT_SUMS}:
        raise PublishError("client bundle asset set differs from the rolling clients receipt")
    if any(not isinstance(body, bytes) or not body for body in bodies.values()):
        raise PublishError("the client bundle contains an empty or invalid asset body")

    for name, field in ((CLIENT_MANIFEST, "clientsManifestSha256"), (CLIENT_SUMS, "clientsSha256sumsSha256")):
        if sha256(bodies[name]).hexdigest() != clients.get(field):
            raise PublishError(f"{name} digest differs from the rolling clients receipt")
    _check_bundle_identity(document, clients, bodies[CLIENT_MANIFEST])
    sums = _checksums(bodies[CLIENT_SUMS], names, CLIENT_SUMS)

    prefix = f"desktop/{track}/{version}/"
    objects = []
    for name in sorted(names):
        body = bodies[name]
        if name in installers and len(body) != installers[name]["bytes"]:
            raise PublishError(f"{name} size mismatch with the rolling clients receipt")
        if sha256(body).hexdigest() != sums[name] or (name in installers and sums[name] != installers[name]["sha256"]):
            raise PublishError(f"{name} SHA-256 mismatch")
        objects.append(Object(prefix + name, body, ASSET_TYPES[PurePosixPath(name).suffix]))
    objects.append(Object(prefix + INSTALL_SUMS, bodies[CLIENT_SUMS], "text/plain; charset=utf-8"))
    return prefix, objects


def publish(
    document: dict,
    bodies: dict[str, bytes],
    bucket: R2,
    *,
    before_put: Callable[[Object], None],
    public_base: str = PUBLIC_BASE,
) -> None:
    """Under the caller's release lock, mirror the bundle before exposing its wheel."""
    prefix, objects = _mirror_objects(document, bodies)
    keys = frozenset(obj.key for obj in objects)
    publish_objects(bucket, objects, keys.__contains__, public_base=public_base, verify_each=True,
                    before_put=before_put, snapshot_prefix=prefix, immutable_keys=keys)
