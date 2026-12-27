"""The release manifest, its contract, its binding and its R2 writes (``scripts/ci/track_manifest.py``)."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess

import jsonschema
import pytest

from tests.tooling.release.track.orchestrator.fakes import REPO, zipped
from tests.tooling.release.track.test_release_tracks import ROOT, SCRIPTS

SHA = "a" * 40
VERSION = "0.5.6+gaaaaaaa"
SCHEMAS = ROOT / "contract/release"


@pytest.fixture
def tm(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import track_manifest

    return track_manifest


def parts(**conclusions: str) -> dict:
    files = [{"platform": platform, "arch": "x", "kind": "k", "filename": f"{platform}.bin", "bytes": 3,
              "sha256": hashlib.sha256(platform.encode()).hexdigest(), "signing": {"mode": "formal"}}
             for platform in ("macos", "windows", "linux", "android")]
    done = {
        "wheels": {"workflow": "wheel-release.yml", "runId": 1, "runAttempt": 1, "conclusion": "success",
                   "artifactId": 11, "sha256sums": "b" * 64},
        "clients": {"workflow": "package-clients.yml", "runId": 2, "runAttempt": 1, "conclusion": "success",
                    "artifactId": 12, "platforms": ["macos", "windows", "linux", "android"],
                    "prerelease": "clients-internal-aaaaaaa", "files": files},
        "ios": {"workflow": "testflight.yml", "runId": 3, "runAttempt": 2, "conclusion": "success", "runNumber": 41,
                "buildNumber": "41.2", "marketingVersion": "0.5.6"},
    }
    for name, conclusion in conclusions.items():
        done[name] = {"workflow": done[name]["workflow"], "runId": done[name]["runId"],
                      "runAttempt": 1, "conclusion": conclusion}
    return done


def validate(name: str, document: dict) -> None:
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_bytes())
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(document)


def test_a_complete_manifest_and_its_pointer_meet_the_contracts(tm) -> None:
    document = tm.assemble("internal", SHA, VERSION, parts())
    body = tm.encode(document)
    validate("track-release", document)
    pointer = tm.pointer(document, body)
    validate("track-pointer", pointer)
    assert pointer["manifest"] == "https://dl.hyprial.com/release/internal/0.5.6%2Bgaaaaaaa/release-manifest.json"
    assert pointer["sha256"] == hashlib.sha256(body).hexdigest()
    assert body == tm.encode(json.loads(body)) and body.endswith(b"}\n")


def bundled_parts(track: str) -> dict:
    done = parts()
    clients = done["clients"]
    del clients["prerelease"]
    clients.update(releaseTag=track, clientsManifestSha256="c" * 64, clientsSha256sumsSha256="d" * 64)
    return done


@pytest.mark.parametrize("track", ["internal", "nightly"])
@pytest.mark.parametrize("format_version", ["legacy", "bundled"])
def test_client_receipt_round_trip_keeps_the_original_bytes(tm, track, format_version) -> None:
    done = bundled_parts(track) if format_version == "bundled" else parts()
    if format_version == "legacy":
        done["clients"]["prerelease"] = f"clients-{track}-aaaaaaa"
    expected = {"schema": "mobe-track-release@1", "track": track, "sourceCommit": SHA, "version": VERSION,
                "status": "complete", "failed": [], "parts": copy.deepcopy(done)}
    body = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode("ascii")
    document = tm.assemble(track, SHA, VERSION, done)
    validate("track-release", document)
    reloaded = json.loads(body)
    assert tm.check(reloaded, track=track, sha=SHA, version=VERSION) is reloaded
    assert tm.encode(document) == tm.encode(reloaded) == body
    assert done == expected["parts"]
    pointer = tm.pointer(reloaded, body)
    validate("track-pointer", pointer)
    assert pointer["sha256"] == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize("format_version,updates,missing", [
    ("legacy", {}, ("prerelease",)),
    ("legacy", {"prerelease": None}, ()),
    ("legacy", {"releaseTag": None}, ()),
    ("legacy", {"clientsManifestSha256": "c" * 64}, ()),
    ("legacy", {"clientsSha256sumsSha256": None}, ()),
    ("bundled", {"prerelease": "clients-internal-aaaaaaa"}, ()),
    ("bundled", {"releaseTag": None}, ()),
    ("bundled", {}, ("releaseTag",)),
    ("bundled", {}, ("clientsManifestSha256",)),
    ("bundled", {}, ("clientsSha256sumsSha256",)),
    ("bundled", {"clientsManifestSha256": "C" * 64}, ()),
    ("bundled", {"clientsManifestSha256": "c" * 64 + "\n"}, ()),
    ("bundled", {"clientsSha256sumsSha256": None}, ()),
    ("bundled", {"artifactId": 0}, ()),
    ("bundled", {"runId": True}, ()),
    ("bundled", {"runAttempt": "1"}, ()),
])
def test_both_readers_refuse_invalid_client_receipt_shapes(tm, format_version, updates, missing) -> None:
    document = tm.assemble("internal", SHA, VERSION, parts())
    clients = (bundled_parts("internal") if format_version == "bundled" else parts())["clients"]
    clients.update(updates)
    for key in missing:
        del clients[key]
    document["parts"]["clients"] = clients
    with pytest.raises(jsonschema.ValidationError):
        validate("track-release", document)
    with pytest.raises(tm.ManifestError):
        tm.check(document, track="internal", sha=SHA, version=VERSION)


@pytest.mark.parametrize("damage", [
    lambda d: d["parts"]["clients"].update(releaseTag="nightly"),
    lambda d: d["parts"]["clients"]["files"][1].update(filename="macos.bin"),
    lambda d: d["parts"]["clients"]["files"][3].update(platform="linux"),
])
def test_read_side_refuses_client_receipts_with_inconsistent_fields(tm, damage) -> None:
    document = tm.assemble("internal", SHA, VERSION, parts())
    document["parts"]["clients"] = bundled_parts("internal")["clients"]
    damage(document)
    validate("track-release", document)
    with pytest.raises(tm.ManifestError):
        tm.check(document, track="internal", sha=SHA, version=VERSION)


@pytest.mark.parametrize("conclusions,failed", [
    ({"ios": "failure"}, ["ios"]),
    ({"wheels": "in_progress", "clients": "cancelled"}, ["wheels", "clients"]),
])
def test_an_incomplete_manifest_names_its_failed_parts_and_meets_the_contract(tm, conclusions, failed) -> None:
    document = tm.assemble("nightly", SHA, VERSION, {
        **parts(**conclusions),
        "clients": {**parts(**conclusions)["clients"],
                    **({"prerelease": "clients-nightly-aaaaaaa"} if "clients" not in conclusions else {})},
    })
    assert document["status"] == "incomplete" and document["failed"] == failed
    validate("track-release", document)


def test_a_part_that_was_never_dispatched_meets_the_contract(tm) -> None:
    done = parts()
    done["ios"] = {"workflow": "testflight.yml", "runId": None, "runAttempt": None, "conclusion": "not-dispatched"}
    document = tm.assemble("internal", SHA, VERSION, done)
    assert document["failed"] == ["ios"]
    validate("track-release", document)


@pytest.mark.parametrize("damage", [
    lambda d: d.update(track="stable"),
    lambda d: d.update(sourceCommit="b" * 40),
    lambda d: d.update(version="0.5.6+gbbbbbbb"),
    lambda d: d.update(status="incomplete"),
    lambda d: d.update(failed=["ios"]),
    lambda d: d["parts"].pop("ios"),
    lambda d: d["parts"]["clients"].update(prerelease="clients-internal-bbbbbbb"),
    lambda d: d["parts"]["clients"].update(platforms=["macos", "windows", "linux"]),
    lambda d: d["parts"]["clients"]["files"].pop(),
    lambda d: d["parts"]["clients"]["files"][0].update(sha256="nope"),
    lambda d: d["parts"]["ios"].update(buildNumber="41.1"),
    lambda d: d["parts"]["ios"].update(marketingVersion="0.5.7"),
    lambda d: d["parts"]["wheels"].update(workflow="package-clients.yml"),
    lambda d: d["parts"]["wheels"].update(sha256sums=None),
])
def test_check_refuses_a_manifest_of_another_release_or_with_a_broken_part(tm, damage) -> None:
    document = tm.assemble("internal", SHA, VERSION, parts())
    damage(document)
    with pytest.raises(tm.ManifestError):
        tm.check(document, track="internal", sha=SHA, version=VERSION)


def test_stable_has_no_track_release(tm) -> None:
    with pytest.raises(tm.ManifestError, match="P7"):
        tm.assemble("stable", SHA, "0.5.6+gaaaaaaa", parts())


class Binding:
    """``gh`` answering for one track-release run and its manifest artifact."""

    def __init__(self, body: bytes, *, title="track-release internal dry_run=false resume=none", run_id=6000):
        self.body = body
        self.run = {"id": run_id, "path": ".github/workflows/track-release.yml", "head_branch": "dev",
                    "event": "workflow_dispatch", "head_repository": {"full_name": REPO}, "display_title": title}
        self.artifact = {"id": 77, "expired": False, "workflow_run": {"id": run_id}}
        self.members = {"release-manifest.json": body}

    def __call__(self, argv, timeout):
        endpoint = argv[2]
        if endpoint.endswith("/zip"):
            return zipped(self.members)
        if "/actions/artifacts/" in endpoint:
            return json.dumps(self.artifact).encode()
        return json.dumps(self.run).encode()


STAGED = {"run_id": "1", "run_attempt": "1", "artifact_id": "11", "sha256sums": "b" * 64}


def bound(tm, monkeypatch, gh: Binding, digest: str | None = None, staged=STAGED) -> bytes:
    monkeypatch.setattr(subprocess, "check_output", gh)
    digest = digest or hashlib.sha256(gh.body).hexdigest()
    return tm.bound_manifest(f"6000:77:{digest}", repo=REPO, track="internal", sha=SHA, version=VERSION,
                             staged=staged)


@pytest.mark.parametrize("records", [parts, lambda: bundled_parts("internal")])
def test_the_bound_manifest_is_returned_byte_for_byte(tm, monkeypatch, records) -> None:
    body = tm.encode(tm.assemble("internal", SHA, VERSION, records()))
    assert bound(tm, monkeypatch, Binding(body)) == body


@pytest.mark.parametrize("damage,match", [
    (lambda g: g.run.update(path=".github/workflows/internal-publish.yml"), "not a track-release run"),
    (lambda g: g.run.update(head_branch="feature"), "not a track-release run"),
    (lambda g: g.run.update(display_title="track-release nightly dry_run=false resume=none"), "not a internal"),
    (lambda g: g.artifact.update(workflow_run={"id": 6001}), "not an unexpired artifact"),
    (lambda g: g.artifact.update(expired=True), "not an unexpired artifact"),
    (lambda g: g.members.update(extra=b"x"), "only release-manifest.json"),
])
def test_a_binding_to_another_run_or_artifact_is_refused(tm, monkeypatch, damage, match) -> None:
    gh = Binding(tm.encode(tm.assemble("internal", SHA, VERSION, parts())))
    damage(gh)
    with pytest.raises(tm.ManifestError, match=match):
        bound(tm, monkeypatch, gh)


def test_a_binding_whose_digest_differs_is_refused(tm, monkeypatch) -> None:
    gh = Binding(tm.encode(tm.assemble("internal", SHA, VERSION, parts())))
    with pytest.raises(tm.ManifestError, match="digest differs"):
        bound(tm, monkeypatch, gh, digest="c" * 64)


def test_an_incomplete_or_non_canonical_manifest_is_never_published(tm, monkeypatch) -> None:
    incomplete = tm.encode(tm.assemble("internal", SHA, VERSION, parts(ios="failure")))
    with pytest.raises(tm.ManifestError, match="only a complete manifest"):
        bound(tm, monkeypatch, Binding(incomplete))
    loose = json.dumps(tm.assemble("internal", SHA, VERSION, parts())).encode()
    with pytest.raises(tm.ManifestError, match="canonical"):
        bound(tm, monkeypatch, Binding(loose))


def test_a_manifest_of_another_wheel_stage_is_refused(tm, monkeypatch) -> None:
    body = tm.encode(tm.assemble("internal", SHA, VERSION, parts()))
    with pytest.raises(tm.ManifestError, match="another wheel stage"):
        bound(tm, monkeypatch, Binding(body), staged={**STAGED, "artifact_id": "12"})


@pytest.mark.parametrize("value", ["6000:77", "0:77:" + "a" * 64, "6000:77:" + "A" * 64, "x:y:z"])
def test_a_malformed_binding_is_refused(tm, value) -> None:
    with pytest.raises(tm.ManifestError, match="release_manifest must be"):
        tm.parse_binding(value)


def test_publish_writes_the_immutable_manifest_then_the_pointer_and_rechecks_the_track(tm, monkeypatch) -> None:
    body = tm.encode(tm.assemble("internal", SHA, VERSION, parts()))
    seen = {}
    checks = []

    def publish_objects(client, objects, allowed, **kwargs):
        seen.update(objects=objects, allowed=allowed, **kwargs)
        for obj in objects:
            kwargs["before_put"](obj)

    monkeypatch.setattr(tm, "R2", lambda env: "client")
    monkeypatch.setattr(tm, "publish_objects", publish_objects)
    monkeypatch.setattr(tm, "require_current_track", lambda track, sha: checks.append((track, sha)))
    tm.publish(body, {})
    keys = [obj.key for obj in seen["objects"]]
    assert keys == [f"release/internal/{VERSION}/release-manifest.json", "release/internal.json"]
    assert seen["objects"][0].body == body
    assert seen["immutable_keys"] == frozenset({keys[0]})
    assert seen["snapshot_prefix"] == "release/internal"
    assert not seen["allowed"]("release/stable.json") and not seen["allowed"]("release/nightly.json")
    assert checks == [("internal", SHA), ("internal", SHA)]
    pointer = json.loads(seen["objects"][1].body)
    assert pointer["sha256"] == hashlib.sha256(body).hexdigest()


def test_a_copy_of_parts_is_not_mutated_by_assemble(tm) -> None:
    given = parts()
    kept = copy.deepcopy(given)
    tm.assemble("internal", SHA, VERSION, given)
    assert given == kept
