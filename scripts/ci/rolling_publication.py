"""Commit a bound rolling release while holding the shared publication lock."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import attach_wheel_assets as assets
from client_bundle import verified_clients
from internal_lag import is_ancestor
from internal_publish import PublishError, public_manifest, published_sha7, repo
import publish_wheels
from publish_wheels import require_current_track
from r2_upload import R2
import track_desktop
import track_manifest as tm


CLIENT = re.compile(r"(?:[^/]+\.(?:dmg|exe|AppImage|deb|apk)|manifest-[\w.-]+\.json|clients-manifest\.json|clients-SHA256SUMS(?:\.(?:previous-\d+|\d[\w.+-]*))?)")


def wheel_bodies(directory: Path, document: dict) -> dict[str, bytes]:
    objects = publish_wheels.wheel_objects(directory, document["track"], document["sourceCommit"])
    result = {Path(obj.key).name: obj.body for obj in objects}
    assets.asset_plan([name for name in result if name.endswith(".whl")], document["version"])
    if hashlib.sha256(result["SHA256SUMS"]).hexdigest() != document["parts"]["wheels"]["sha256sums"]:
        raise PublishError("staged wheels differ from the bound manifest")
    return result


def current_receipt(bucket: R2, key: str) -> bytes:
    body = public_manifest(tm.public_url(key))
    if body != bucket.read_manifest(key):
        raise PublishError(f"public {key} differs from the R2 origin")
    return body


def committed(doc: dict, bucket: R2) -> bool:
    """Reject stale writers and conflicting immutable receipts, including on title retries."""
    track, sha, version = doc["track"], doc["sourceCommit"], doc["version"]
    require_current_track(track, sha)
    keys = bucket.snapshot(f"release/{track}")
    key = tm.manifest_key(track, version)
    pointer_key = tm.pointer_key(track)
    body = tm.encode(doc)
    if key in keys and public_manifest(tm.public_url(key)) != body:
        raise PublishError("version already has a different immutable receipt")
    same = False
    if pointer_key in keys:
        pointer = json.loads(current_receipt(bucket, pointer_key))
        old, old_version = pointer["commit"], pointer["version"]
        if not tm.SHA.fullmatch(old) or old_version != tm.version_for(old_version.split("+", 1)[0], old):
            raise PublishError("invalid prior release pointer")
        old_key = tm.manifest_key(track, old_version)
        if old_key not in keys:
            raise PublishError("public pointer has no immutable manifest")
        raw = public_manifest(tm.public_url(old_key))
        previous = tm.check(json.loads(raw), track=track, sha=old, version=old_version)
        if previous["status"] != "complete" or pointer != tm.pointer(previous, raw):
            raise PublishError("public pointer and manifest disagree")
        if old == sha:
            if raw != body:
                raise PublishError("same commit already has another binding")
            same = True
        elif not is_ancestor(old, sha):
            raise PublishError("release pointer has superseded this publication")
    elif any(k != key and k.endswith("/release-manifest.json") for k in keys):
        raise PublishError("missing pointer for an earlier publication")
    sums = f"wheel/{track}/SHA256SUMS"
    if sums in bucket.snapshot(sums):
        data = current_receipt(bucket, sums)
        stamp = published_sha7(data)
        if stamp == sha[:7]:
            if hashlib.sha256(data).hexdigest() != doc["parts"]["wheels"]["sha256sums"]:
                raise PublishError("same commit already has a different public wheel table")
        else:
            prior = subprocess.check_output(["git", "rev-parse", "--verify", f"{stamp}^{{commit}}"],
                                            text=True, timeout=60).strip()
            if same or not is_ancestor(prior, sha):
                raise PublishError("public wheels have superseded this publication")
    elif pointer_key in keys:
        raise PublishError("public pointer has no wheel table")
    return same


def release_assets(doc: dict) -> tuple[dict, dict[str, dict]]:
    release = assets._release(repo(), doc["track"], os.environ["GH_TOKEN"], dry_run=True)
    if not release.get("id") or release.get("draft") is not False or release.get("tag_name") != doc["track"]:
        raise PublishError("missing or invalid rolling Release")
    rows = release["assets"]
    indexed = {row["name"]: row for row in rows}
    if len(indexed) != len(rows):
        raise PublishError("duplicate Release asset names")
    return release, indexed


def attach_clients(doc: dict, bodies: dict[str, bytes]) -> None:
    if not bodies.keys() >= {"clients-manifest.json", "clients-SHA256SUMS"} or not all(map(CLIENT.fullmatch, bodies)):
        raise PublishError("invalid client domain")
    release, existing = release_assets(doc)
    token = os.environ["GH_TOKEN"]
    repository = repo()

    def guard():
        require_current_track(doc["track"], doc["sourceCommit"])

    def remove(item):
        guard()
        if not assets._delete_asset(repository, item["id"], token, dry_run=False):
            raise PublishError("could not remove old client asset")

    tables = ["clients-manifest.json", "clients-SHA256SUMS"]
    for name in sorted(bodies.keys() - set(tables)) + tables:
        data = bodies[name]
        if name in existing:
            previous = assets._asset_bytes(existing[name], token)
            if previous is None:
                raise PublishError(f"cannot read existing {name}")
            if previous == data:
                continue
            remove(existing[name])
        guard()
        uploaded = assets._upload(repository, release["id"], release["upload_url"], token, data, name, dry_run=False)
        if not uploaded or assets._asset_bytes(uploaded, token) != data:
            raise PublishError(f"client upload or read-back failed for {name}")
    for name in sorted(existing.keys() - bodies.keys()):
        if CLIENT.fullmatch(name):
            remove(existing[name])


def read_back(doc: dict, bodies: dict[str, bytes]) -> None:
    _, by_name = release_assets(doc)
    managed = {name for name in by_name if CLIENT.fullmatch(name) or name.endswith(".whl") or name == "SHA256SUMS"}
    if managed != bodies.keys():
        raise PublishError("rolling Release asset set differs from both bound domains")
    for name, data in bodies.items():
        if assets._asset_bytes(by_name[name], os.environ["GH_TOKEN"]) != data:
            raise PublishError(f"rolling Release read-back failed for {name}")


def finish(doc: dict, bucket: R2) -> None:
    release, _ = release_assets(doc)
    track, sha = doc["track"], doc["sourceCommit"]
    receipts = {key: {field: value for field, value in part.items() if field != "files"}
                for key, part in doc["parts"].items()}
    notes = f"Commit `{sha}`\n\nManifest SHA-256 `{hashlib.sha256(tm.encode(doc)).hexdigest()}`\n\n"
    notes += f"```json\n{json.dumps(receipts, sort_keys=True, indent=2)}\n```\n"
    fields = {"name": f"{track} @ {sha[:8]}", "body": notes, "prerelease": True}
    if not committed(doc, bucket):
        raise PublishError("cannot name a release before its exact pointer is public")
    if all(release.get(k) == v for k, v in fields.items()):
        return
    url = f"https://api.github.com/repos/{repo()}/releases/{release['id']}"
    status, response, _ = assets._http(url, method="PATCH", data=json.dumps({**fields, "make_latest": "false"}).encode(),
                                       headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                                                "Content-Type": "application/json"})
    if status != 200 or any(json.loads(response).get(k) != v for k, v in fields.items()):
        raise PublishError("pointer committed, rerun this publication to repair the Release title and notes")


def publish(body: bytes, directory: Path) -> None:
    doc = json.loads(body)
    track, sha = doc["track"], doc["sourceCommit"]
    env = dict(os.environ)
    bucket = R2(env)
    clients = verified_clients(doc)
    wheels = wheel_bodies(directory, doc)
    done = committed(doc, bucket)
    if not done:
        track_desktop.publish(doc, clients, bucket, before_put=lambda _: require_current_track(track, sha))
        require_current_track(track, sha)
        publish_wheels.publish(directory, track, env, source_sha=sha)
        if assets.main(["--directory", str(directory), "--tag", track, "--version", doc["version"],
                        "--source-sha", sha, "--github-repo", repo()], defer_name=True):
            raise PublishError("wheel attachment failed")
        attach_clients(doc, clients)
    read_back(doc, {**wheels, **clients})
    if not done and not committed(doc, bucket):
        tm.publish(body, env)
    finish(doc, bucket)


if __name__ == "__main__":
    publish(tm._bound_from_env(), Path(sys.argv[1]))
