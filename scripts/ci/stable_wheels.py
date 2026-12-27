"""Publish the immutable wheel domain before the formal parent advances stable."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys

import attach_wheel_assets as assets
from internal_publish import PublishError, repo
from publish_wheels import wheel_objects
from r2_upload import Object, R2, publish_objects
import release_candidate as candidate


def guard(bucket: R2) -> None:
    env = os.environ
    version = env["MOBE_TAILCAT_WHEEL_VERSION"]
    visible = candidate.check_publication(env["SOURCE_SHA"], version, env["STABLE_BEFORE"],
                                          env["FORMAL_RUN_ID"], env["FORMAL_RUN_ATTEMPT"])
    key = "wheel/stable/SHA256SUMS"
    if visible is None:
        if key in bucket.snapshot(key):
            raise PublishError("public stable wheel table missing but present at the R2 origin")
    elif visible != bucket.read_manifest(key):
        raise PublishError("public stable wheel table differs from the R2 origin")


def preflight(tag: str, desired: dict[str, bytes], token: str) -> tuple[dict, set[str]]:
    release = assets._release(repo(), tag, token, dry_run=True)
    if (not release.get("id") or release.get("tag_name") != tag or release.get("draft") is not False
            or release.get("prerelease") is not False):
        raise PublishError("expected the existing version Release")
    found = set()
    for row in release["assets"]:
        name = row["name"]
        if name.endswith(".whl") or name == "SHA256SUMS" or name.startswith("SHA256SUMS."):
            if name in found or name not in desired or assets._asset_bytes(row, token) != desired[name]:
                raise PublishError(f"conflicting version Release wheel asset {name}")
            found.add(name)
    return release, found


def publish(directory: Path) -> None:
    version, token = os.environ["MOBE_TAILCAT_WHEEL_VERSION"], os.environ["GH_TOKEN"]
    tag = f"v{version}"
    objects: list[Object] = wheel_objects(directory, "stable", os.environ["SOURCE_SHA"])
    desired = {Path(obj.key).name: obj.body for obj in objects}
    assets.asset_plan([name for name in desired if name.endswith(".whl")], version)
    if hashlib.sha256(desired["SHA256SUMS"]).hexdigest() != os.environ["STAGED_MANIFEST_SHA256"]:
        raise PublishError("stable wheel bytes differ from the staged manifest")
    bucket = R2(dict(os.environ))
    guard(bucket)
    release, found = preflight(tag, desired, token)
    for name, body in desired.items():
        if name in found:
            continue
        guard(bucket)
        uploaded = assets._upload(repo(), release["id"], release["upload_url"], token, body, name, dry_run=False)
        if not uploaded or assets._asset_bytes(uploaded, token) != body:
            raise PublishError(f"immutable wheel upload or read-back failed for {name}")
    verified, present = preflight(tag, desired, token)
    if verified["id"] != release["id"] or present != desired.keys():
        raise PublishError("version Release changed or missing wheels after upload")
    guard(bucket)
    keys = frozenset(obj.key for obj in objects)
    publish_objects(bucket, objects, keys.__contains__, verify_each=True, before_put=lambda _: guard(bucket),
                    snapshot_prefix="wheel/stable/", immutable_keys=frozenset(obj.key for obj in objects[:-1]))


if __name__ == "__main__":
    publish(Path(sys.argv[1]))
