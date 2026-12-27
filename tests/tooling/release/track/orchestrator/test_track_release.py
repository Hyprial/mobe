"""The five-platform track release, ``scripts/ci/track_release.py``.

Runs against ``fakes.Hub`` for every ``gh`` call and the public bucket, and the
real ``git ls-remote`` on an isolated bare remote for the track tag.

Rulings (coordinator 2026-12-21, #1605): dispatch-only; internal and nightly
only; a dry run dispatches only the wheel stage; resume reruns the failed jobs
of the same run and never dispatches one platform on its own.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from tests.tooling.release.track.orchestrator.fakes import ANDROID_SIGNED, MACOS_FORMAL, REPO, UNSIGNED, Hub, wheel_sums, zipped
from tests.tooling.release.track.test_release_tracks import SCRIPTS
from tests.tooling.release.track.test_release_tracks import repo as repo


@pytest.fixture
def hub(repo, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(repo[0])
    import client_bundle
    import internal_publish
    import track_release as module

    fake = Hub()
    for key, value in {"GITHUB_REPOSITORY": REPO, "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
                       "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"), "GITHUB_RUN_ID": "6000",
                       "GITHUB_RUN_ATTEMPT": "1"}.items():
        monkeypatch.setenv(key, value)
    for target in (module, internal_publish, client_bundle):
        monkeypatch.setattr(target, "gh", fake.gh)
        monkeypatch.setattr(target, "gh_bytes", fake.gh_bytes)
    monkeypatch.setattr(module, "public_manifest", fake.public_manifest)
    monkeypatch.setattr(internal_publish, "sleep", lambda seconds: None)
    monkeypatch.setattr(module.Tracks, "move", lambda *a, **k: pytest.fail("a track release never moves a tag"))
    return module, fake, repo, tmp_path


def outputs(tmp_path) -> dict[str, str]:
    path = tmp_path / "output.txt"
    rows = path.read_text().splitlines() if path.exists() else []
    return dict(row.split("=", 1) for row in rows)


def manifest(tmp_path) -> dict:
    return json.loads((tmp_path / "out" / "release-manifest.json").read_bytes())


def build(module, tmp_path, *, track="internal", dry_run=False, resume=None):
    return module.build(module.Tracks(), track, dry_run=dry_run, out=tmp_path / "out", resume_run_id=resume)


def workflows(fake) -> list[str]:
    return [workflow for workflow, _inputs in fake.dispatches]


def test_a_release_dispatches_three_parts_and_records_a_complete_manifest(hub) -> None:
    module, fake, repo, tmp_path = hub
    sha = repo[2][2]
    assert build(module, tmp_path) == 0
    assert workflows(fake) == ["wheel-release.yml", "package-clients.yml", "testflight.yml"]
    assert fake.dispatches[1][1] == {"track": "internal", "sha": sha, "platforms": "macos,windows,linux,android",
                                    "signing": "formal"}
    assert fake.dispatches[2][1] == {"ref": sha, "track": "internal"}
    document = manifest(tmp_path)
    assert document["status"] == "complete" and document["failed"] == []
    assert document["version"] == f"0.5.6+g{sha[:7]}"
    clients = document["parts"]["clients"]
    assert clients["releaseTag"] == "internal" and "prerelease" not in clients
    assert [row["platform"] for row in clients["files"]] == ["macos", "windows", "linux", "linux", "android"]
    bodies = module.client_bundle.verified_clients(document)
    assert clients["clientsManifestSha256"] == hashlib.sha256(bodies["clients-manifest.json"]).hexdigest()
    assert clients["clientsSha256sumsSha256"] == hashlib.sha256(bodies["clients-SHA256SUMS"]).hexdigest()
    assert document["parts"]["ios"]["buildNumber"] == f"{document['parts']['ios']['runNumber']}.1"
    assert document["parts"]["wheels"]["sha256sums"] == hashlib.sha256(wheel_sums(sha)).hexdigest()
    found = outputs(tmp_path)
    assert found["status"] == "complete"
    assert found["staged_manifest_sha256"] == document["parts"]["wheels"]["sha256sums"]
    body = (tmp_path / "out" / "release-manifest.json").read_bytes()
    assert found["manifest_sha256"] == hashlib.sha256(body).hexdigest()


def test_a_dry_run_stages_the_wheels_and_dispatches_no_client_or_testflight_run(hub) -> None:
    module, fake, _repo, tmp_path = hub
    assert build(module, tmp_path, dry_run=True) == 0
    assert workflows(fake) == ["wheel-release.yml"]
    assert fake.dispatches[0][1]["dry_run"] == "true"
    assert outputs(tmp_path)["status"] == "dry-run"
    assert not (tmp_path / "out").exists()


def release_publicly(module, fake) -> tuple[str, bytes]:
    version, body = "0.5.6.3+g0da9af5", b"manifest"
    encoded = module.tm.public_url(module.tm.manifest_key("internal", version))
    assert "%2B" in encoded
    publish_manifest(module, fake, version, body, {
        "version": version, "manifest": encoded, "sha256": hashlib.sha256(body).hexdigest()})
    return encoded, body


def test_a_dry_run_reads_the_public_manifest_in_both_spellings_of_plus(hub, capsys) -> None:
    module, fake, _repo, tmp_path = hub
    encoded, body = release_publicly(module, fake)
    fake.public[encoded.replace("%2B", "+")] = body
    assert build(module, tmp_path, dry_run=True) == 0
    assert "public read check: PASS" in capsys.readouterr().out
    assert "public read check: PASS" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize(("spelling", "served"), [("%2B", None), ("+", None), ("%2B", b"old"), ("+", b"old")])
def test_a_dry_run_fails_when_the_public_manifest_is_missing_or_differs(hub, spelling, served) -> None:
    module, fake, _repo, tmp_path = hub
    encoded, body = release_publicly(module, fake)
    fake.public[encoded.replace("%2B", "+")] = body
    url = encoded.replace("%2B", spelling)
    if served is None:
        del fake.public[url]
    else:
        fake.public[url] = served
    with pytest.raises(module.PublishError):
        build(module, tmp_path, dry_run=True)
    assert fake.dispatches == []


def test_a_dry_run_before_the_first_release_says_unknown(hub, capsys) -> None:
    module, _fake, _repo, tmp_path = hub
    assert build(module, tmp_path, dry_run=True) == 0
    assert "public read check: UNKNOWN" in capsys.readouterr().out


@pytest.mark.parametrize("track", ["stable", "beta"])
def test_only_internal_and_nightly_are_released(hub, track) -> None:
    module, fake, _repo, tmp_path = hub
    with pytest.raises(module.PublishError, match="stable waits for P7"):
        build(module, tmp_path, track=track)
    assert module.main(["build", "--track", track, "--out", str(tmp_path / "out")]) == 1
    assert fake.dispatches == []


def publish_manifest(module, fake, version: str, body: bytes, pointer: dict | None) -> None:
    fake.public[module.tm.public_url(module.tm.manifest_key("internal", version))] = body
    key = module.tm.public_url("release/internal.json")
    if pointer is None:
        fake.public.pop(key, None)
    else:
        fake.public[key] = json.dumps(pointer).encode()


def test_a_published_release_stops_before_any_dispatch(hub) -> None:
    module, fake, repo, tmp_path = hub
    version = f"0.5.6+g{repo[2][2][:7]}"
    publish_manifest(module, fake, version, b"{}", {"version": version, "sha256": hashlib.sha256(b"{}").hexdigest()})
    assert build(module, tmp_path) == 0
    assert fake.dispatches == []
    assert outputs(tmp_path)["status"] == "published"


def test_a_manifest_without_its_pointer_is_reported_not_taken_as_published(hub) -> None:
    module, fake, repo, tmp_path = hub
    version = f"0.5.6+g{repo[2][2][:7]}"
    publish_manifest(module, fake, version, b"{}", {"version": "0.5.5.1+gaaaaaaa", "commit": repo[2][1],
                                                     "sha256": "0" * 64})
    with pytest.raises(module.PublishError, match="rerun the commit job"):
        build(module, tmp_path)
    publish_manifest(module, fake, version, b"{}", None)
    with pytest.raises(module.PublishError, match="names nothing"):
        build(module, tmp_path)
    assert fake.dispatches == []


def test_a_successful_new_attempt_cannot_use_the_previous_attempts_bundle(hub) -> None:
    module, fake, _repo, tmp_path = hub
    original = fake.complete

    def complete_without_new_bundle(workflow, inputs, run):
        original(workflow, inputs, run)
        if workflow == "package-clients.yml":
            run["run_attempt"] = 2

    fake.complete = complete_without_new_bundle
    with pytest.raises(module.PublishError, match="expected one client artifact"):
        build(module, tmp_path)
    clients = manifest(tmp_path)["parts"]["clients"]
    assert clients["conclusion"] == "in_progress"
    assert "staged_artifact_id" not in outputs(tmp_path)


def test_resume_uses_a_fresh_bundle_from_the_failed_client_runs_new_attempt(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.conclusions["package-clients.yml"] = "failure"
    assert build(module, tmp_path) == 1
    first = manifest(tmp_path)["parts"]["clients"]
    run_id = first["runId"]
    old_id = fake.artifact(run_id, f"mobe-clients-internal-{manifest(tmp_path)['sourceCommit'][:7]}-1", b"old")
    upload_manifest(fake, 6100, 1, tmp_path)
    fake.conclusions["package-clients.yml"] = "success"
    assert build(module, tmp_path, resume=6100) == 0
    part = manifest(tmp_path)["parts"]["clients"]
    assert (part["runId"], part["runAttempt"]) == (run_id, 2)
    assert part["artifactId"] != old_id
    assert fake.reruns == [run_id]


def test_wheels_another_run_published_for_the_commit_are_refused_before_dispatch(hub) -> None:
    module, fake, repo, tmp_path = hub
    fake.public["https://dl.hyprial.com/wheel/internal/SHA256SUMS"] = wheel_sums(repo[2][2])
    with pytest.raises(module.PublishError, match="published by another run"):
        build(module, tmp_path)
    assert fake.dispatches == []


def test_wheels_of_an_older_commit_do_not_block_the_release(hub) -> None:
    module, fake, repo, tmp_path = hub
    fake.public["https://dl.hyprial.com/wheel/internal/SHA256SUMS"] = wheel_sums(repo[2][0])
    assert build(module, tmp_path) == 0


def test_a_failed_part_leaves_an_incomplete_manifest_and_no_staged_binding(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    document = manifest(tmp_path)
    assert document["status"] == "incomplete" and document["failed"] == ["ios"]
    assert document["parts"]["ios"]["conclusion"] == "failure"
    assert outputs(tmp_path)["status"] == "incomplete"


def test_a_part_that_cannot_be_dispatched_is_recorded_and_the_others_still_run(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.fail_dispatch.add("package-clients.yml")
    assert build(module, tmp_path) == 1
    document = manifest(tmp_path)
    assert document["failed"] == ["clients"]
    assert document["parts"]["clients"] == {"workflow": "package-clients.yml", "runId": None, "runAttempt": None,
                                           "conclusion": "not-dispatched"}
    assert document["parts"]["ios"]["conclusion"] == "success"


def upload_manifest(fake, run_id: int, attempt: int, tmp_path) -> None:
    fake.runs[run_id] = {"id": run_id, "path": ".github/workflows/track-release.yml", "head_branch": "dev",
                         "event": "workflow_dispatch", "head_repository": {"full_name": REPO},
                         "status": "completed", "conclusion": "failure", "run_attempt": attempt,
                         "display_title": "track-release internal dry_run=false resume=none"}
    body = (tmp_path / "out" / "release-manifest.json").read_bytes()
    fake.artifact(run_id, f"release-manifest-internal-{attempt}", zipped({"release-manifest.json": body}))


def test_resume_reruns_the_failed_run_and_keeps_the_parts_that_succeeded(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    failed_ios = manifest(tmp_path)["parts"]["ios"]["runId"]
    upload_manifest(fake, 6100, 1, tmp_path)
    fake.conclusions["testflight.yml"] = "success"
    dispatched = len(fake.dispatches)
    assert build(module, tmp_path, resume=6100) == 0
    assert len(fake.dispatches) == dispatched
    assert fake.reruns == [failed_ios]
    document = manifest(tmp_path)
    assert document["status"] == "complete"
    assert document["parts"]["ios"]["runId"] == failed_ios and document["parts"]["ios"]["runAttempt"] == 2


def test_rerunning_the_build_job_resumes_from_its_own_earlier_attempt(hub, monkeypatch) -> None:
    module, fake, _repo, tmp_path = hub
    fake.fail_dispatch.add("package-clients.yml")
    assert build(module, tmp_path) == 1
    upload_manifest(fake, 6000, 1, tmp_path)
    fake.fail_dispatch.clear()
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert build(module, tmp_path) == 0
    assert workflows(fake) == ["wheel-release.yml", "package-clients.yml", "testflight.yml", "package-clients.yml"]
    assert manifest(tmp_path)["status"] == "complete"


def test_resume_refuses_when_the_track_has_moved_since(hub) -> None:
    from tests.tooling.release.track.test_release_tracks import move

    module, fake, repo, tmp_path = hub
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    upload_manifest(fake, 6100, 1, tmp_path)
    move(repo, "internal", repo[2][1])
    with pytest.raises(module.PublishError, match="cannot be resumed"):
        build(module, tmp_path, resume=6100)


def test_a_dry_run_never_resumes(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    upload_manifest(fake, 6100, 1, tmp_path)
    with pytest.raises(module.PublishError, match="dry run does not resume"):
        build(module, tmp_path, dry_run=True, resume=6100)


def test_resume_revalidates_a_previously_successful_client_receipt(hub) -> None:
    module, fake, _repo, tmp_path = hub
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    part = manifest(tmp_path)["parts"]["clients"]
    upload_manifest(fake, 6100, 1, tmp_path)
    fake.artifacts[part["runId"]][0]["expired"] = True
    with pytest.raises(module.PublishError, match="expired"):
        build(module, tmp_path, resume=6100)
    assert fake.reruns == []


def test_commit_binds_stage_and_manifest_and_reads_both_back(hub, monkeypatch) -> None:
    module, fake, repo, tmp_path = hub
    sha = repo[2][2]
    assert build(module, tmp_path) == 0
    found = outputs(tmp_path)
    body = (tmp_path / "out" / "release-manifest.json").read_bytes()
    version = found["version"]

    def published(inputs: dict) -> None:
        document = json.loads(body)
        fake.public[module.tm.public_url(module.tm.manifest_key("internal", version))] = body
        fake.public[module.tm.public_url("release/internal.json")] = module.tm.encode(module.tm.pointer(document, body))

    fake.after_publish = published
    for key in ("staged_run_id", "staged_run_attempt", "staged_artifact_id", "staged_manifest_sha256"):
        monkeypatch.setenv(key.upper(), found[key])
    monkeypatch.setenv("SOURCE_SHA", sha)
    monkeypatch.setenv("RELEASE_VERSION", version)
    monkeypatch.setenv("MANIFEST_SHA256", found["manifest_sha256"])
    monkeypatch.setenv("MANIFEST_ARTIFACT_ID", "4242")
    assert module.commit("internal") == 0
    workflow, inputs = fake.dispatches[-1]
    assert workflow == "wheel-release.yml" and inputs["dry_run"] == "false"
    assert inputs["release_manifest"] == f"6000:4242:{found['manifest_sha256']}"
    assert inputs["staged_artifact_id"] == found["staged_artifact_id"]


def test_commit_fails_when_the_public_pointer_names_another_manifest(hub, monkeypatch) -> None:
    module, fake, repo, tmp_path = hub
    assert build(module, tmp_path) == 0
    found = outputs(tmp_path)
    body = (tmp_path / "out" / "release-manifest.json").read_bytes()

    def published(inputs: dict) -> None:
        fake.public[module.tm.public_url(module.tm.manifest_key("internal", found["version"]))] = body
        fake.public[module.tm.public_url("release/internal.json")] = json.dumps({"version": "0.5.5", "sha256": "0"}).encode()

    fake.after_publish = published
    for key in ("staged_run_id", "staged_run_attempt", "staged_artifact_id", "staged_manifest_sha256"):
        monkeypatch.setenv(key.upper(), found[key])
    for key, value in {"SOURCE_SHA": repo[2][2], "RELEASE_VERSION": found["version"],
                       "MANIFEST_SHA256": found["manifest_sha256"], "MANIFEST_ARTIFACT_ID": "4242"}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(module.PublishError, match="does not name"):
        module.commit("internal")



def test_a_later_pointer_means_this_version_was_superseded_not_half_published(hub) -> None:
    module, fake, repo, tmp_path = hub
    _work, git, commits = repo
    version = f"0.5.6+g{commits[2][:7]}"
    git("commit", "-q", "--allow-empty", "-m", "later")
    later = git("rev-parse", "HEAD")
    publish_manifest(module, fake, version, b"{}", {"version": f"0.5.6+g{later[:7]}", "commit": later, "sha256": "0" * 64})
    assert build(module, tmp_path) == 0
    assert outputs(tmp_path)["status"] == "published" and fake.dispatches == []


def real_bundle(tmp_path, monkeypatch, sha: str, run_id: int) -> dict[str, bytes]:
    """Run the real package-clients combine over four platform artifacts and return the bundle."""

    from scripts.build.client_packaging_manifest import main as package

    version = f"0.5.6+g{sha[:7]}"
    platforms = {
        "macos": ("client-macos-arm64", "arm64", [("mobe_0.5.6_aarch64-signed.dmg", "dmg")], MACOS_FORMAL),
        "windows": ("client-windows-x86_64", "x86_64", [("mobe_0.5.6_x64-setup.exe", "nsis-installer")], UNSIGNED),
        "linux": ("client-linux-x86_64", "x86_64", [("mobe_0.5.6_amd64.AppImage", "appimage"),
                                                   ("mobe_0.5.6_amd64.deb", "deb")], UNSIGNED),
        "android": ("client-android-arm64", "arm64", [("mobe-mobile-arm64-v8a.apk", "apk")], ANDROID_SIGNED),
    }
    artifacts = tmp_path / "artifacts"
    for platform, (directory, arch, items, signing) in platforms.items():
        folder = artifacts / directory
        folder.mkdir(parents=True)
        rows = []
        for name, kind in items:
            body = f"{platform} {name} of {sha}".encode()
            (folder / name).write_bytes(body)
            rows.append({"filename": name, "kind": kind, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()})
        (folder / "manifest.json").write_text(json.dumps({
            "platform": platform, "arch": arch, "sourceCommit": sha, "version": version, "track": "internal",
            "signing": signing, "artifacts": rows,
        }))
    for slug in ("windows-amd64", "linux-amd64"):
        wheel = artifacts / f"client-wheel-{slug}"
        wheel.mkdir()
        path = wheel / "build.whl"
        path.write_bytes(slug.encode())
        (wheel / "manifest.json").write_text(json.dumps({
            "slug": slug, "sourceCommit": sha, "version": version, "track": "internal",
            "file": {"filename": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
        }))
    for key, value in {"SOURCE_SHA": sha, "SHORT_SHA": sha[:7], "MOBE_RELEASE_TRACK": "internal",
                       "EXPECTED_VERSION": version, "SIGNING_MODE": "formal", "MOBE_CLIENT_BUNDLE_V2": "1",
                       "GITHUB_RUN_ID": str(run_id), "GITHUB_RUN_ATTEMPT": "1",
                       "REQUESTED_PLATFORMS": "macos,windows,linux,android", "RUN_WHEELS": "true",
                       "RUN_WHEEL_MACOS": "false", "RUN_WHEEL_WINDOWS": "true", "RUN_WHEEL_LINUX": "true",
                       "RUN_MACOS": "true", "RUN_WINDOWS": "true", "RUN_LINUX": "true", "RUN_ANDROID": "true",
                       "RUN_IOS": "false"}.items():
        monkeypatch.setenv(key, value)
    bundle = tmp_path / "bundle"
    assert package(["combine", str(artifacts), str(bundle)]) == 0
    return {path.name: path.read_bytes() for path in bundle.iterdir()}


def test_the_bundle_the_real_combine_writes_is_read_into_a_valid_manifest(hub, monkeypatch) -> None:
    import jsonschema

    from tests.tooling.release.track.test_release_tracks import ROOT

    module, fake, repo, tmp_path = hub
    sha = repo[2][2]

    original = fake.complete

    def package_client_run(workflow, inputs, run):
        if workflow == "package-clients.yml":
            with monkeypatch.context() as package_env:
                member_bodies = real_bundle(tmp_path, package_env, sha, run["id"])
            fake.artifact(run["id"], f"mobe-clients-internal-{sha[:7]}-1", zipped(member_bodies))
        else:
            original(workflow, inputs, run)

    fake.complete = package_client_run
    assert build(module, tmp_path) == 0
    document = manifest(tmp_path)
    files = document["parts"]["clients"]["files"]
    assert [row["platform"] for row in files] == ["macos", "windows", "linux", "linux", "android"]
    assert files[-1]["filename"] == "mobe-mobile-arm64-v8a.apk" and files[-1]["kind"] == "apk"
    assert files[-1]["signing"]["certSha256"] == "c" * 64
    schema = json.loads((ROOT / "contract/release/track-release.schema.json").read_bytes())
    jsonschema.Draft202012Validator(schema).validate(document)
