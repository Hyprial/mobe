"""Mirror the verified client prerelease before publishing the wheel index."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import zipfile

from desktop_mirror import CONTENT_TYPES
from internal_publish import GH_ERRORS, PublishError
from publish_wheels import require_current_track
from r2_upload import PUBLIC_BASE, Object, R2, publish_objects
from track_manifest import _bound_from_env
from track_release import _asset_bytes, _release_assets, _sums

ASSET_TYPES = {**CONTENT_TYPES, ".apk": "application/vnd.android.package-archive"}


def _desktop_objects(document: dict, prefix: str) -> list[Object]:
    clients = document["parts"]["clients"]
    tag = clients["prerelease"]
    assets = _release_assets(tag, document["sourceCommit"])
    if "SHA256SUMS" not in assets:
        raise PublishError(f"Release {tag} has no SHA256SUMS")
    sums = _sums(_asset_bytes(assets["SHA256SUMS"]))
    installers = {row["filename"]: row for row in clients["files"]}
    for name, row in installers.items():
        if sums.get(name) != row["sha256"]:
            raise PublishError(f"Release {tag} SHA256SUMS differs from the bound release manifest for {name}")

    manifests = {f"manifest-{row['platform']}-{row['arch']}.json" for row in installers.values()}
    names = sorted(installers.keys() | manifests)
    objects = []
    for name in names:
        if name not in assets or name not in sums or "/" in name or "\\" in name:
            raise PublishError(f"Release {tag} has no valid checked asset for {name}")
        content_type = ASSET_TYPES.get(os.path.splitext(name)[1])
        if content_type is None:
            raise PublishError(f"Release {tag} has an unsupported client asset type for {name}")
        body = _asset_bytes(assets[name])
        if name in installers and len(body) != installers[name]["bytes"]:
            raise PublishError(f"Release {tag} asset {name} has a size mismatch")
        if hashlib.sha256(body).hexdigest() != sums[name]:
            raise PublishError(f"Release {tag} asset {name} has a SHA-256 mismatch")
        objects.append(Object(f"{prefix}{name}", body, content_type))
    checksums = "".join(f"{sums[name]}  {name}\n" for name in names).encode("ascii")
    objects.append(Object(f"{prefix}SHA256SUMS", checksums, "text/plain; charset=utf-8"))
    return objects


def publish(document: dict, bucket: R2, *, public_base: str = PUBLIC_BASE) -> None:
    track, sha, version = document["track"], document["sourceCommit"], document["version"]
    prefix = f"desktop/{track}/{version}/"
    objects = _desktop_objects(document, prefix)
    keys = frozenset(obj.key for obj in objects)
    publish_objects(bucket, objects, keys.__contains__, public_base=public_base, verify_each=True,
                    before_put=lambda _: require_current_track(track, sha),
                    snapshot_prefix=prefix, immutable_keys=keys)


def main() -> int:
    try:
        document = json.loads(_bound_from_env())
        publish(document, R2(dict(os.environ)))
    except (*GH_ERRORS, KeyError, RuntimeError, zipfile.BadZipFile) as error:
        print(f"track-desktop: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
