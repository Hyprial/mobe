"""Exercise exact client artifact selection and byte verification with an offline API fake."""

from __future__ import annotations

import hashlib
import io
import json
import warnings
import zipfile

import pytest

from tests.tooling.release.track.orchestrator.fakes import REPO, Hub, client_bodies, seal, zipped
from tests.tooling.release.track.test_release_tracks import SCRIPTS

SHA = "1234567" + "a" * 33
PLATFORMS = ("macos", "windows", "linux", "android")
VERSION = "0.5.6+g1234567"


@pytest.fixture
def bundle_api(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import client_bundle as module

    fake = Hub()
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(module, "gh", fake.gh)
    monkeypatch.setattr(module, "gh_bytes", fake.gh_bytes)
    return module, fake


def packaging(fake, *, track="internal", attempt=1, signing="formal", platforms=PLATFORMS):
    version = VERSION if track != "stable" else "0.5.6"
    title = f"package-clients {track} {SHA} platforms={','.join(platforms)} signing={signing}"
    run = fake.run("package-clients.yml", title, "success", attempt=attempt)
    bodies = client_bodies(track, SHA, run["id"], attempt, signing=signing, platforms=platforms)
    name = f"mobe-clients-{track}-{SHA[:7]}-{attempt}"
    artifact_id = fake.artifact(run["id"], name, zipped(bodies))
    expected = {"track": track, "source_sha": SHA, "version": version, "platforms": platforms, "signing": signing}
    return run, artifact_id, bodies, expected


@pytest.mark.parametrize(("track", "signing", "platforms"), [
    ("internal", "formal", PLATFORMS), ("nightly", "formal", PLATFORMS),
    ("stable", "formal", PLATFORMS[:3]), ("stable", "candidate", PLATFORMS[:3]),
    ("stable", "formal", ("linux",)),
])
def test_returns_complete_bundle_for_explicit_inputs(bundle_api, track, signing, platforms):
    module, fake = bundle_api
    run, artifact_id, bodies, expected = packaging(fake, track=track, signing=signing, platforms=platforms)
    assert module.download_client_bundle(run["id"], 1, **expected) == (artifact_id, bodies)
    assert "clients-SHA256SUMS" in bodies and "SHA256SUMS" not in bodies


@pytest.mark.parametrize("override", [
    {"signing": "candidate"}, {"platforms": PLATFORMS[:3]}, {"source_sha": SHA[:7]},
])
def test_rolling_rejects_unapproved_inputs_before_github(bundle_api, monkeypatch, override):
    module, fake = bundle_api
    run, _, _, expected = packaging(fake)
    monkeypatch.setattr(module, "gh", lambda *args: pytest.fail("queried GitHub for unapproved inputs"))
    with pytest.raises(module.PublishError):
        module.download_client_bundle(run["id"], 1, **{**expected, **override})


def test_replay_uses_the_original_successful_attempt_even_after_a_later_attempt(bundle_api):
    module, fake = bundle_api
    run, artifact_id, bodies, expected = packaging(fake)
    fake.attempts[(run["id"], 1)] = run.copy()
    run.update(run_attempt=2, conclusion="failure")
    assert module.download_client_bundle(run["id"], 1, artifact_id=artifact_id, **expected) == (artifact_id, bodies)


@pytest.mark.parametrize(("field", "value"), [
    ("id", 8001), ("run_attempt", 2), ("head_branch", "feature"), ("event", "push"),
    ("path", ".github/workflows/release-desktop.yml"), ("head_repository", {"full_name": "foreign/mobe"}),
    ("repository", {"full_name": "foreign/mobe"}), ("conclusion", "failure"), ("status", "in_progress"),
    ("head_sha", "bad"), ("display_title", "wrong source or inputs"),
])
def test_rejects_a_run_with_wrong_provenance(bundle_api, field, value):
    module, fake = bundle_api
    run, _, _, expected = packaging(fake)
    fake.attempts[(run["id"], 1)] = {**run, field: value}
    with pytest.raises(module.PublishError, match="provenance"):
        module.download_client_bundle(run["id"], 1, **expected)


@pytest.mark.parametrize("problem", ["missing", "expired", "duplicate", "foreign", "wrong id", "old name"])
def test_artifact_must_be_unique_live_and_exactly_bound_before_download(bundle_api, monkeypatch, problem):
    module, fake = bundle_api
    run, artifact_id, _, expected = packaging(fake, attempt=2)
    rows = fake.artifacts[run["id"]]
    if problem == "missing":
        rows.clear()
    elif problem == "expired":
        rows[0]["expired"] = True
    elif problem == "duplicate":
        rows.append({**rows[0], "id": artifact_id + 1})
    elif problem == "foreign":
        rows[0]["workflow_run"]["id"] += 1
    elif problem == "wrong id":
        artifact_id += 1
    else:
        rows[0]["name"] = rows[0]["name"].removesuffix("2") + "1"
    monkeypatch.setattr(module, "gh_bytes", lambda *args: pytest.fail("downloaded an unbound artifact"))
    with pytest.raises(module.PublishError):
        module.download_client_bundle(run["id"], 2, artifact_id=artifact_id, **expected)


@pytest.mark.parametrize(("field", "value"), [
    ("sourceCommit", SHA[:7] + "b" * 33), ("shortCommit", "b" * 7), ("runId", 999),
    ("runAttempt", True), ("expectedVersion", "0.5.7+g1234567"), ("version", "0.5.7+g1234567"),
    ("track", "nightly"), ("requestedPlatforms", list(PLATFORMS[:3])),
    ("builtPlatforms", list(PLATFORMS[:3])), ("signing", {"mode": "candidate"}),
])
def test_rejects_forged_package_identity_even_with_valid_checksums(bundle_api, field, value):
    module, fake = bundle_api
    run, artifact_id, bodies, expected = packaging(fake)
    combined = json.loads(bodies["clients-manifest.json"])
    combined[field] = value
    bodies["clients-manifest.json"] = json.dumps(combined).encode()
    fake.blobs[artifact_id] = zipped(seal(bodies))
    with pytest.raises(module.PublishError):
        module.download_client_bundle(run["id"], 1, **expected)


@pytest.mark.parametrize("change", ["macos", "android", "windows", "size", "digest", "platform identity", "duplicate file"])
def test_rejects_wrong_signing_or_file_records_even_when_the_table_is_recomputed(bundle_api, change):
    module, fake = bundle_api
    run, artifact_id, bodies, expected = packaging(fake)
    combined = json.loads(bodies["clients-manifest.json"])
    if change in PLATFORMS:
        key, wrong = {"macos": ("notarized", False), "android": ("method", "local-ephemeral-keystore"),
                      "windows": ("distributable", "yes")}[change]
        combined["signing"]["byPlatform"][change][key] = wrong
    elif change == "size":
        combined["files"][0]["bytes"] += 1
    elif change == "digest":
        combined["files"][0]["sha256"] = "0" * 64
    elif change == "duplicate file":
        combined["files"].append(combined["files"][0])
    else:
        filename = "manifest-linux-x86_64.json"
        record = json.loads(bodies[filename])
        record["arch"] = "arm64"
        bodies[filename] = json.dumps(record).encode()
    bodies["clients-manifest.json"] = json.dumps(combined).encode()
    fake.blobs[artifact_id] = zipped(seal(bodies))
    with pytest.raises(module.PublishError):
        module.download_client_bundle(run["id"], 1, **expected)


@pytest.mark.parametrize("change", ["missing", "unexpected", "traversal", "duplicate zip", "duplicate checksum", "bytes"])
def test_bundle_must_have_exact_safe_names_and_correct_bytes(bundle_api, change):
    module, fake = bundle_api
    run, artifact_id, bodies, expected = packaging(fake)
    if change == "missing":
        del bodies["mobe-mobile-arm64-v8a.apk"]
    elif change == "unexpected":
        bodies["ad-hoc.ipa"] = b"not allowed"
    elif change == "traversal":
        bodies["../clients-manifest.json"] = bodies.pop("clients-manifest.json")
    elif change == "duplicate checksum":
        table = "clients-SHA256SUMS"
        bodies[table] += bodies[table].splitlines(keepends=True)[0]
    elif change == "bytes":
        bodies["mobe-mobile-arm64-v8a.apk"] = b"rebuilt APK"
    archive = zipped(bodies)
    if change == "duplicate zip":
        stream = io.BytesIO(archive)
        with zipfile.ZipFile(stream, "a") as bundle, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            bundle.writestr("clients-manifest.json", b"duplicate member")
        archive = stream.getvalue()
    fake.blobs[artifact_id] = archive
    with pytest.raises(module.PublishError):
        module.download_client_bundle(run["id"], 1, **expected)


def receipt_document(module, run, artifact_id, bodies):
    import track_manifest as tm

    return tm.assemble("internal", SHA, VERSION, {
        "clients": {"workflow": "package-clients.yml", "runId": run["id"], "runAttempt": 1,
                    "conclusion": "success", **module.client_receipt("internal", artifact_id, bodies)},
        "wheels": {"workflow": "wheel-release.yml", "runId": 700, "runAttempt": 1, "conclusion": "success",
                   "artifactId": 800, "sha256sums": hashlib.sha256(b"wheel").hexdigest()},
        "ios": {"workflow": "testflight.yml", "runId": 701, "runAttempt": 1, "conclusion": "success",
                "runNumber": 12, "buildNumber": "12.1", "marketingVersion": "0.5.6"},
    })


@pytest.mark.parametrize("field", ["clientsManifestSha256", "clientsSha256sumsSha256", "files"])
def test_publish_reverifies_both_receipt_digests_and_installers(bundle_api, field):
    module, fake = bundle_api
    run, artifact_id, bodies, _ = packaging(fake)
    document = receipt_document(module, run, artifact_id, bodies)
    assert module.verified_clients(document) == bodies
    receipt = document["parts"]["clients"]
    if field == "files":
        receipt[field][0]["sha256"] = "0" * 64
    else:
        receipt[field] = "0" * 64
    with pytest.raises(module.PublishError, match="differs from the bound client receipt"):
        module.verified_clients(document)


def test_legacy_receipt_cannot_authorize_a_new_client_publication(bundle_api):
    module, fake = bundle_api
    run, artifact_id, bodies, _ = packaging(fake)
    document = receipt_document(module, run, artifact_id, bodies)
    clients = document["parts"]["clients"]
    for field in ("clientsManifestSha256", "clientsSha256sumsSha256", "releaseTag"):
        del clients[field]
    clients["prerelease"] = f"clients-internal-{SHA[:7]}"
    with pytest.raises(module.PublishError, match="new client receipt"):
        module.verified_clients(document)
