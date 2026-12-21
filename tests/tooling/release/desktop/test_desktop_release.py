"""Exercise desktop release admission, verification, and immutable attachment.

All GitHub and git operations are recorders backed by isolated dictionaries.
The fixture starts with a fully valid stable wheel release, a formal signed
desktop prerelease with mixed signing, and a successful packaging run.
Invalid source evidence and target conflicts must fail before any upload.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import urllib.parse
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = ROOT / "scripts" / "ci"
REPO = "owner/mobe"
SHA = "a" * 40
VERSION = "0.5.6.1"
TAG = f"v{VERSION}"
SOURCE_TAG = f"clients-stable-{SHA[:7]}"
CANDIDATE_SOURCE_TAG = f"{SOURCE_TAG}-candidate"
WINDOWS_EXE = f"mobe_{VERSION}_x64-unsigned-setup.exe"
LINUX_APPIMAGE = f"mobe_{VERSION}_amd64.AppImage"
LINUX_DEB = f"mobe_{VERSION}_amd64.deb"
INSTALLERS = (WINDOWS_EXE, LINUX_APPIMAGE, LINUX_DEB)
DESKTOP_PLATFORMS = "macos,windows,linux"
UNSIGNED = {"mode": "candidate", "method": "none", "distributable": False}
MACOS_NOTICE = "The macOS DMG is ad-hoc signed and not notarized."
CANDIDATE_DMG = f"mobe_{VERSION}_aarch64.dmg"
CANDIDATE_EXE = f"mobe_{VERSION}_x64-setup.exe"
PLATFORMS = (
    "macosx_13_0_arm64",
    "macosx_13_0_x86_64",
    "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "win_amd64",
)


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def json_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True).encode("utf-8")


def wire(value):
    if isinstance(value, dict):
        return {key: wire(item) for key, item in value.items() if not key.startswith("_")}
    if isinstance(value, list):
        return [wire(item) for item in value]
    return value


class FakeTracks:
    def __init__(self) -> None:
        self.tags = {TAG: SHA, "stable": SHA}
        self.version = VERSION
        self.remote = "origin"
        self.calls: list[tuple] = []

    def tag(self, name: str) -> tuple[str, str]:
        self.calls.append(("tag", name))
        sha = self.tags.get(name, "")
        return (f"object-{name}" if sha else ""), sha

    def git(self, *args: str) -> str:
        self.calls.append(("git", *args))
        if args == ("show", f"{SHA}:VERSION"):
            return self.version
        raise AssertionError(args)


class GitHub:
    def __init__(self) -> None:
        self.releases: dict[str, dict] = {}
        self.runs: dict[int, dict] = {}
        self.artifacts: dict[int, list[dict]] = {}
        self.dispatches: list[dict] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.calls: list[list[str]] = []
        self.downloads: list[int] = []
        self.next_id = 700
        self.next_asset_id = 1000
        self.public = b"public stable manifest\n"
        self.on_upload = None
        self.dmg = b"signed and notarized DMG bytes"
        self.dmg_name = f"mobe_{VERSION}_aarch64-signed.dmg"
        self.source_tag = SOURCE_TAG
        self.combined: dict = {}
        self.platform: dict = {}
        self.unsigned_platforms: dict = {}
        self.installers = {name: f"installer:{name}".encode() for name in INSTALLERS}
        self._make_valid_releases()

    def asset(self, name: str, body: bytes, *, asset_digest: str | None | object = ...) -> dict:
        self.next_asset_id += 1
        resolved = f"sha256:{digest(body)}" if asset_digest is ... else asset_digest
        return {
            "id": self.next_asset_id,
            "name": name,
            "size": len(body),
            "digest": resolved,
            "_body": body,
        }

    def add_release(self, tag: str, assets: list[dict], *, prerelease: bool, target: str = SHA) -> dict:
        release = {
            "id": len(self.releases) + 1,
            "tag_name": tag,
            "draft": False,
            "prerelease": prerelease,
            "target_commitish": target,
            "upload_url": f"https://uploads.github.com/repos/{REPO}/releases/{len(self.releases) + 1}/assets{{?name,label}}",
            "assets": assets,
        }
        self.releases[tag] = release
        return release

    def _make_valid_releases(self) -> None:
        wheel_assets = [
            self.asset(f"mobe-{VERSION}-py3-none-{platform}.whl", f"wheel:{platform}".encode())
            for platform in PLATFORMS
        ]
        self.public = "".join(
            f"{item['digest'].removeprefix('sha256:')}  {item['name']}\n" for item in sorted(wheel_assets, key=lambda row: row["name"])
        ).encode("ascii")
        wheel_assets.append(self.asset("SHA256SUMS", self.public))
        self.add_release("stable", wheel_assets, prerelease=False)
        self.add_release(TAG, [], prerelease=False)
        signing = {
            "mode": "formal",
            "method": "developer-id",
            "teamId": "X477ZWLC8H",
            "notarized": True,
            "stapled": True,
            "notaryProfile": "mobe-notary",
            "notarySubmissions": [
                {"label": "app", "id": "app-submission", "status": "Accepted"},
                {"label": "dmg", "id": "dmg-submission", "status": "Accepted"},
            ],
            "notarySubmissionIds": ["app-submission", "dmg-submission"],
            "distributable": "yes",
        }
        filename = f"mobe_{VERSION}_aarch64-signed.dmg"
        file_record = {
            "platform": "macos",
            "arch": "arm64",
            "kind": "dmg",
            "filename": filename,
            "bytes": len(self.dmg),
            "sha256": digest(self.dmg),
            "signing": signing,
        }
        self.combined = {
            "schemaVersion": 1,
            "sourceCommit": SHA,
            "shortCommit": SHA[:7],
            "track": "stable",
            "version": VERSION,
            "signing": {
                "mode": "formal",
                "byPlatform": {"macos": signing},
                "formalPlatforms": ["macos"],
                "candidatePlatforms": [],
                "distributable": "yes",
            },
            "builtPlatforms": ["macos"],
            "wheels": [],
            "files": [file_record],
        }
        self.platform = {
            "platform": "macos",
            "arch": "arm64",
            "sourceCommit": SHA,
            "track": "stable",
            "version": VERSION,
            "signing": signing,
            "artifacts": [{"filename": filename, "kind": "dmg", "bytes": len(self.dmg), "sha256": digest(self.dmg)}],
        }
        for key, fmt, installers in (
            ("windows", "nsis", [(WINDOWS_EXE, "nsis-installer")]),
            ("linux", "appimage+deb", [(LINUX_APPIMAGE, "appimage"), (LINUX_DEB, "deb")]),
        ):
            records = [
                {"filename": name, "kind": kind, "bytes": len(self.installers[name]), "sha256": digest(self.installers[name])}
                for name, kind in installers
            ]
            self.unsigned_platforms[key] = {
                "platform": key, "arch": "x86_64", "sourceCommit": SHA, "track": "stable", "version": VERSION,
                "format": fmt, "signing": copy.deepcopy(UNSIGNED), "artifacts": records,
            }
            self.combined["builtPlatforms"].append(key)
            self.combined["signing"]["byPlatform"][key] = copy.deepcopy(UNSIGNED)
            self.combined["signing"]["candidatePlatforms"].append(key)
            self.combined["files"].extend(
                {**item, "platform": key, "arch": "x86_64", "signing": copy.deepcopy(UNSIGNED)} for item in records
            )
        self.combined["requestedPlatforms"] = DESKTOP_PLATFORMS.split(",")
        self.combined["signing"]["distributable"] = False
        self.combined["wheels"] = [
            {"slug": f"{key}-amd64", "sourceCommit": SHA, "version": VERSION, "track": "stable"}
            for key in ("windows", "linux")
        ]
        self.refresh_source()
        self.runs[self.next_id] = {
            "id": self.next_id,
            "path": ".github/workflows/package-clients.yml",
            "event": "workflow_dispatch",
            "head_branch": "dev",
            "head_repository": {"full_name": REPO},
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "display_title": f"package-clients stable {SHA} platforms={DESKTOP_PLATFORMS} signing=formal",
        }
        self.refresh_artifact()

    def select_candidate(self) -> None:
        signing = {"mode": "candidate", "method": "ad-hoc", "distributable": False}
        self.combined["signing"].update(mode="candidate", formalPlatforms=[], candidatePlatforms=DESKTOP_PLATFORMS.split(","))
        self.combined["signing"]["byPlatform"]["macos"] = signing
        self.combined["files"][0].update(signing=signing, filename=CANDIDATE_DMG)
        self.combined["wheels"].insert(0, {"slug": "darwin-arm64", "sourceCommit": SHA, "version": VERSION, "track": "stable"})
        self.platform["signing"] = signing
        self.platform["artifacts"][0]["filename"] = self.dmg_name = CANDIDATE_DMG
        self.combined["files"][1]["filename"] = CANDIDATE_EXE
        self.unsigned_platforms["windows"]["artifacts"][0]["filename"] = CANDIDATE_EXE
        self.installers[CANDIDATE_EXE] = self.installers.pop(WINDOWS_EXE)
        self.runs[self.next_id]["display_title"] = self.runs[self.next_id]["display_title"].replace("signing=formal", "signing=candidate")
        self.releases[TAG]["body"] = f"Existing release notes.\n\n- {MACOS_NOTICE}"
        self.releases.pop(self.source_tag, None)
        self.source_tag = CANDIDATE_SOURCE_TAG
        self.refresh_source()

    def refresh_source(self, *, artifact: bool = True) -> None:
        combined = json_bytes(self.combined)
        platform = json_bytes(self.platform)
        bodies = {
            self.dmg_name: self.dmg,
            "clients-manifest.json": combined,
            "manifest-macos-arm64.json": platform,
            **self.installers,
            **{f"manifest-{key}-x86_64.json": json_bytes(record) for key, record in self.unsigned_platforms.items()},
        }
        sums = "".join(f"{digest(bodies[name])}  {name}\n" for name in sorted(bodies)).encode("ascii")
        bodies["SHA256SUMS"] = sums
        assets = [self.asset(name, body) for name, body in bodies.items()]
        if self.source_tag in self.releases:
            release = self.releases[self.source_tag]
            release["assets"] = assets
        else:
            self.add_release(self.source_tag, assets, prerelease=True)
        if artifact and self.runs:
            self.refresh_artifact()

    def refresh_artifact(self) -> None:
        run_id = self.next_id
        run = self.runs[run_id]
        name = f"mobe-clients-stable-{SHA[:7]}-{run['run_attempt']}"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
            for asset in sorted(self.releases[self.source_tag]["assets"], key=lambda row: row["name"]):
                bundle.writestr(asset["name"], asset["_body"])
        self.artifacts[run_id] = [{
            "id": 9000 + run_id,
            "name": name,
            "expired": False,
            "workflow_run": {"id": run_id},
            "_body": archive.getvalue(),
        }]

    def copy_source_assets_to_target(self) -> None:
        self.releases[TAG]["assets"] = [
            self.asset(item["name"], item["_body"], asset_digest=item["digest"])
            for item in self.releases[self.source_tag]["assets"]
        ]

    def find_asset(self, asset_id: int) -> dict:
        for release in self.releases.values():
            for item in release["assets"]:
                if item["id"] == asset_id:
                    return item
        raise AssertionError(f"unknown asset {asset_id}")

    def dispatch(self, fields: dict) -> int:
        self.dispatches.append(fields)
        return self.next_id

    def gh(self, *argv: str) -> str:
        args = list(argv)
        self.calls.append(args)
        if any("/dispatches" in arg for arg in args):
            fields = dict(arg.split("=", 1) for arg in args if arg.startswith(("ref=", "inputs[")))
            return json.dumps({"workflow_run_id": self.dispatch(fields)})
        if any("/actions/runs/" in arg for arg in args):
            endpoint = next(arg for arg in args if "/actions/runs/" in arg)
            if endpoint.endswith("/artifacts"):
                run_id = int(endpoint.rsplit("/", 2)[-2])
                return json.dumps({"artifacts": wire(copy.deepcopy(self.artifacts.get(run_id, [])))})
            return json.dumps(self.runs[int(endpoint.rsplit("/", 1)[-1])])
        release_endpoint = next((arg for arg in args if "/releases/tags/" in arg), "")
        if release_endpoint:
            tag = urllib.parse.unquote(release_endpoint.rsplit("/", 1)[-1])
            if tag not in self.releases:
                error = subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: Not Found (HTTP 404)\n")
                raise error
            return json.dumps(wire(copy.deepcopy(self.releases[tag])))
        upload = next((arg for arg in args if arg.startswith("https://uploads.github.com/")), "")
        if upload:
            assert "--method" in args and args[args.index("--method") + 1] == "POST"
            assert "Content-Type: application/octet-stream" in args
            assert "Accept: application/vnd.github+json" in args
            release_id = int(upload.split("/releases/")[1].split("/")[0])
            release = next(item for item in self.releases.values() if item["id"] == release_id)
            name = urllib.parse.parse_qs(urllib.parse.urlsplit(upload).query)["name"][0]
            body = Path(args[args.index("--input") + 1]).read_bytes()
            created = self.asset(name, body)
            release["assets"].append(created)
            self.uploads.append((name, body))
            if self.on_upload is not None:
                self.on_upload(release, created)
            return json.dumps(wire(created))
        raise AssertionError(f"unexpected gh call: {args}")

    def gh_bytes(self, *argv: str) -> bytes:
        args = list(argv)
        self.calls.append(args)
        artifact_endpoint = next((arg for arg in args if "/actions/artifacts/" in arg), "")
        if artifact_endpoint:
            artifact_id = int(artifact_endpoint.rsplit("/", 2)[-2])
            for rows in self.artifacts.values():
                for artifact in rows:
                    if artifact["id"] == artifact_id:
                        return artifact["_body"]
            raise AssertionError(f"unknown artifact {artifact_id}")
        endpoint = next(arg for arg in args if "/releases/assets/" in arg)
        asset_id = int(endpoint.rsplit("/", 1)[-1])
        self.downloads.append(asset_id)
        return self.find_asset(asset_id)["_body"]


@pytest.fixture
def hub(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import internal_publish as base
    import desktop_release as module

    github = GitHub()
    tracks = FakeTracks()
    files = {"summary": tmp_path / "summary.md", "output": tmp_path / "output.txt"}
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(files["summary"]))
    monkeypatch.setenv("GITHUB_OUTPUT", str(files["output"]))
    monkeypatch.setattr(base, "gh", github.gh)
    monkeypatch.setattr(base, "gh_bytes", github.gh_bytes)
    monkeypatch.setattr(module, "gh", github.gh)
    monkeypatch.setattr(module, "gh_bytes", github.gh_bytes)
    monkeypatch.setattr(module, "public_manifest", lambda url: github.public)
    monkeypatch.setattr(module, "sleep", lambda seconds: None)
    state = {"dev_ok": True}

    def history(_tracks, candidate) -> None:
        assert candidate == SHA
        if not state["dev_ok"]:
            raise module.PublishError("outside dev history")

    monkeypatch.setattr(module, "require_dev_history", history)
    return module, github, tracks, files, state


def output_of(files) -> str:
    return files["output"].read_text(encoding="utf-8") if files["output"].exists() else ""


def set_path(value: dict, path: str, new_value) -> None:
    keys = path.split(".")
    target = value
    for key in keys[:-1]:
        target = target[int(key)] if isinstance(target, list) else target[key]
    last = keys[-1]
    if isinstance(target, list):
        target[int(last)] = new_value
    else:
        target[last] = new_value


def assert_no_writes(github) -> None:
    assert github.dispatches == []
    assert github.uploads == []


def test_valid_admission_outputs_identity_and_dry_run_dispatches_nothing(hub) -> None:
    module, github, tracks, files, _state = hub
    assert module.admit(tracks, TAG, dry_run=True) == 0
    assert output_of(files) == f"source_sha={SHA}\nshort_sha={SHA[:7]}\nversion={VERSION}\n"
    assert "no dispatch" in files["summary"].read_text(encoding="utf-8")
    assert_no_writes(github)


def test_dispatch_has_only_the_formal_stable_desktop_inputs(hub, monkeypatch) -> None:
    module, github, _tracks, _files, _state = hub
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "nightly")
    assert module.dispatch(SHA, dry_run=False) == github.next_id
    assert github.dispatches == [{
        "ref": "dev",
        "inputs[track]": "stable",
        "inputs[signing]": "formal",
        "inputs[platforms]": DESKTOP_PLATFORMS,
        "inputs[sha]": SHA,
    }]


def test_dispatch_dry_run_is_read_only(hub) -> None:
    module, github, _tracks, _files, _state = hub
    assert module.dispatch(SHA, dry_run=True) is None
    assert_no_writes(github)


@pytest.mark.parametrize("tag", ["0.5.6", "v0", "v0.5.6-rc1", "V0.5.6", "v0.5.6;echo"])
def test_admission_rejects_a_malformed_tag_before_any_read(hub, tag) -> None:
    module, github, tracks, _files, _state = hub
    with pytest.raises(module.PublishError):
        module.admit(tracks, tag, dry_run=True)
    assert tracks.calls == []
    assert_no_writes(github)


@pytest.mark.parametrize(
    "mutation",
    ["version", "tag-ref", "stable-ref", "dev", "target-missing", "target-draft", "target-prerelease", "public"],
)
def test_admission_rejects_ref_release_history_and_public_evidence(hub, mutation) -> None:
    module, github, tracks, _files, state = hub
    if mutation == "version":
        tracks.version = "0.5.7"
    elif mutation == "tag-ref":
        tracks.tags[TAG] = "b" * 40
    elif mutation == "stable-ref":
        tracks.tags["stable"] = "b" * 40
    elif mutation == "dev":
        state["dev_ok"] = False
    elif mutation == "target-missing":
        del github.releases[TAG]
    elif mutation == "target-draft":
        github.releases[TAG]["draft"] = True
    elif mutation == "target-prerelease":
        github.releases[TAG]["prerelease"] = True
    else:
        github.public += b"different"
    with pytest.raises(module.PublishError):
        module.admit(tracks, TAG, dry_run=True)
    assert_no_writes(github)


@pytest.mark.parametrize("mutation", ["extra", "missing", "version", "mixed-abi"])
def test_admission_requires_the_exact_five_wheel_stable_release(hub, mutation) -> None:
    module, github, tracks, _files, _state = hub
    assets = github.releases["stable"]["assets"]
    if mutation == "extra":
        assets.append(github.asset("unexpected.txt", b"extra"))
    elif mutation == "missing":
        assets.pop(0)
    elif mutation == "version":
        wheel = assets[0]
        wheel["name"] = wheel["name"].replace(VERSION, "0.5.7")
    else:
        first = assets[0]["name"]
        second = assets[1]["name"]
        assets[0]["name"] = first.replace("py3-none", "cp312-abi3")
        assets[1]["name"] = second.replace("py3-none", "cp312-abi3")
    with pytest.raises(module.PublishError):
        module.admit(tracks, TAG, dry_run=True)
    assert_no_writes(github)


@pytest.mark.parametrize("mutation", ["empty", "other-version", "wrong-digest", "missing", "extra", "malformed", "duplicate"])
def test_admission_rejects_invalid_stable_checksums_even_when_public_bytes_match(hub, mutation) -> None:
    module, github, tracks, _files, _state = hub
    manifest = next(item for item in github.releases["stable"]["assets"] if item["name"] == "SHA256SUMS")
    lines = manifest["_body"].decode("ascii").splitlines()
    if mutation == "empty":
        body = b""
    elif mutation == "other-version":
        body = manifest["_body"].replace(VERSION.encode(), b"0.5.7")
    elif mutation == "wrong-digest":
        body = manifest["_body"].replace(lines[0].split()[0].encode(), b"0" * 64, 1)
    elif mutation == "missing":
        body = ("\n".join(lines[1:]) + "\n").encode()
    elif mutation == "extra":
        body = manifest["_body"] + (f"{'0' * 64}  mobe-{VERSION}-py3-none-extra.whl\n").encode()
    elif mutation == "malformed":
        body = manifest["_body"].replace(b"  mobe-", b" *mobe-", 1)
    else:
        body = manifest["_body"] + (lines[0] + "\n").encode()
    manifest["_body"] = body
    manifest["size"] = len(body)
    manifest["digest"] = f"sha256:{digest(body)}"
    github.public = body
    with pytest.raises(module.PublishError):
        module.admit(tracks, TAG, dry_run=True)
    assert_no_writes(github)


def test_admission_hashes_wheel_bytes_instead_of_trusting_names_or_api_digests(hub) -> None:
    module, github, tracks, _files, _state = hub
    wheel = next(item for item in github.releases["stable"]["assets"] if item["name"].endswith(".whl"))
    wheel["_body"] = bytes([wheel["_body"][0] ^ 1]) + wheel["_body"][1:]
    with pytest.raises(module.PublishError, match="wheel"):
        module.admit(tracks, TAG, dry_run=True)
    assert_no_writes(github)


def test_valid_publish_uploads_all_nine_assets_and_reports(hub) -> None:
    module, github, _tracks, files, _state = hub
    assert module.publish(TAG, SHA, github.next_id) == 0
    expected = {
        "SHA256SUMS", "clients-manifest.json", "manifest-macos-arm64.json",
        "manifest-windows-x86_64.json", "manifest-linux-x86_64.json",
        f"mobe_{VERSION}_aarch64-signed.dmg", *INSTALLERS,
    }
    assert {name for name, _body in github.uploads} == expected
    assert dict(github.uploads) == {asset["name"]: asset["_body"] for asset in github.releases[github.source_tag]["assets"]}
    assert "attached=9" in output_of(files)
    assert f"run={github.next_id}" in files["summary"].read_text(encoding="utf-8")


def test_candidate_dispatch_pins_signing_and_source(hub) -> None:
    module, github, _tracks, files, _state = hub
    assert module.main(["dispatch", SHA, "--macos-signing", "candidate"]) == 0
    assert github.dispatches == [{
        "ref": "dev", "inputs[track]": "stable", "inputs[sha]": SHA,
        "inputs[platforms]": DESKTOP_PLATFORMS, "inputs[signing]": "candidate",
    }]
    assert f"run_id={github.next_id}" in output_of(files)


@pytest.mark.parametrize("selected,run_mode", [("formal", "candidate"), ("candidate", "formal")])
def test_publish_cannot_switch_packaging_signing_mode(hub, selected, run_mode) -> None:
    module, github, _tracks, _files, _state = hub
    if run_mode == "candidate":
        github.select_candidate()
    with pytest.raises(module.PublishError, match="display_title"):
        module.publish(TAG, SHA, github.next_id, macos_signing=selected)
    assert_no_writes(github)


@pytest.mark.parametrize("method", ["none", "developer-id"])
def test_candidate_publish_requires_an_ad_hoc_record(hub, method) -> None:
    module, github, _tracks, _files, _state = hub
    github.select_candidate()
    github.combined["signing"]["byPlatform"]["macos"]["method"] = method
    github.refresh_source()
    with pytest.raises(module.PublishError, match="ad-hoc"):
        module.publish(TAG, SHA, github.next_id, macos_signing="candidate")
    assert_no_writes(github)


def test_candidate_requires_public_notice_before_dispatch_or_attachment(hub) -> None:
    module, github, tracks, _files, _state = hub
    github.select_candidate()
    github.releases[TAG]["body"] = "Existing release notes without the DMG warning."
    with pytest.raises(module.PublishError, match="not notarized"):
        module.admit(tracks, TAG, dry_run=True, macos_signing="candidate")
    with pytest.raises(module.PublishError, match="not notarized"):
        module.publish(TAG, SHA, github.next_id, macos_signing="candidate")
    assert_no_writes(github)


@pytest.mark.parametrize("mode", ["formal", "candidate"])
def test_publish_accepts_the_bundle_emitted_by_package_clients(hub, monkeypatch, tmp_path, mode) -> None:
    from scripts.build.client_packaging_manifest import main as package

    module, github, tracks, files, _state = hub
    if mode == "candidate":
        github.select_candidate()
    for key, value in {
        "SOURCE_SHA": SHA, "SHORT_SHA": SHA[:7], "MOBE_RELEASE_TRACK": "stable", "EXPECTED_VERSION": VERSION,
        "SIGNING_MODE": mode, "REQUESTED_PLATFORMS": DESKTOP_PLATFORMS, "RUN_WHEELS": "true",
        "RUN_MACOS": "true", "RUN_WINDOWS": "true", "RUN_LINUX": "true", "RUN_ANDROID": "false", "RUN_IOS": "false",
        "RUN_WHEEL_MACOS": str(mode == "candidate").lower(), "RUN_WHEEL_WINDOWS": "true", "RUN_WHEEL_LINUX": "true",
    }.items():
        monkeypatch.setenv(key, value)
    artifacts = tmp_path / "artifacts"
    for platform in (github.platform, *github.unsigned_platforms.values()):
        directory = artifacts / f"client-{platform['platform']}-{platform['arch']}"
        directory.mkdir(parents=True)
        record = copy.deepcopy(platform)
        for item in record["artifacts"]:
            name = item["filename"]
            body = github.installers.get(name, github.dmg)
            native_version = "0.5.6+1" if name in {WINDOWS_EXE, CANDIDATE_EXE} else "0.5.6"
            item["filename"] = name.replace(VERSION, native_version).replace("-unsigned-setup.exe", "-setup.exe")
            (directory / item["filename"]).write_bytes(body)
        (directory / "manifest.json").write_bytes(json_bytes(record))
    for wheel in github.combined["wheels"]:
        directory = artifacts / f"client-wheel-{wheel['slug']}"
        directory.mkdir()
        filename, body = "fixture.whl", b"wheel bytes"
        (directory / filename).write_bytes(body)
        (directory / "manifest.json").write_bytes(json_bytes({**wheel, "file": {"filename": filename, "sha256": digest(body)}}))
    bundle = tmp_path / "bundle"
    assert package(["combine", str(artifacts), str(bundle)]) == 0
    github.releases[github.source_tag]["assets"] = [github.asset(path.name, path.read_bytes()) for path in bundle.iterdir()]
    github.refresh_artifact()
    if mode == "candidate":
        assert module.admit(tracks, TAG, dry_run=True, macos_signing=mode) == 0
        assert module.publish(TAG, SHA, github.next_id, macos_signing=mode) == 0
        assert {CANDIDATE_DMG, CANDIDATE_EXE} <= dict(github.uploads).keys()
        assert MACOS_NOTICE in files["summary"].read_text(encoding="utf-8")
    else:
        assert module.publish(TAG, SHA, github.next_id) == 0
    assert dict(github.uploads) == {path.name: path.read_bytes() for path in bundle.iterdir()}


def test_publish_refuses_a_valid_prerelease_replaced_by_another_run(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.dmg = b"different signed bytes from a later packaging run"
    combined_file = github.combined["files"][0]
    combined_file["bytes"] = len(github.dmg)
    combined_file["sha256"] = digest(github.dmg)
    platform_file = github.platform["artifacts"][0]
    platform_file["bytes"] = len(github.dmg)
    platform_file["sha256"] = digest(github.dmg)
    github.refresh_source(artifact=False)
    with pytest.raises(module.PublishError, match="artifact"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("mutation", ["missing", "expired", "duplicate", "wrong-run", "bad-zip"])
def test_publish_requires_one_unexpired_bundle_artifact_from_the_verified_run(hub, mutation) -> None:
    module, github, _tracks, _files, _state = hub
    rows = github.artifacts[github.next_id]
    if mutation == "missing":
        rows.clear()
    elif mutation == "expired":
        rows[0]["expired"] = True
    elif mutation == "duplicate":
        rows.append({**copy.deepcopy(rows[0]), "id": rows[0]["id"] + 1})
    elif mutation == "wrong-run":
        rows[0]["workflow_run"]["id"] += 1
    else:
        rows[0]["_body"] = b"not a zip archive"
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_a_run_without_a_positive_integer_attempt(hub) -> None:
    module, github, _tracks, _files, _state = hub
    del github.runs[github.next_id]["run_attempt"]
    with pytest.raises(module.PublishError, match="run_attempt"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("field", ["path", "event", "head_branch", "repository", "title"])
def test_publish_rejects_a_run_with_the_wrong_provenance(hub, field) -> None:
    module, github, _tracks, _files, _state = hub
    run = github.runs[github.next_id]
    if field == "repository":
        run["head_repository"]["full_name"] = "other/repository"
    elif field == "title":
        run["display_title"] += " changed"
    else:
        run[field] = "wrong"
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_publish_rejects_an_unsuccessful_run(hub, conclusion) -> None:
    module, github, _tracks, _files, _state = hub
    github.runs[github.next_id]["conclusion"] = conclusion
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("mutation", ["missing", "draft", "target"])
def test_publish_rejects_an_invalid_prerelease(hub, mutation) -> None:
    module, github, _tracks, _files, _state = hub
    if mutation == "missing":
        del github.releases[github.source_tag]
    elif mutation == "draft":
        github.releases[github.source_tag]["draft"] = True
    else:
        github.releases[github.source_tag]["target_commitish"] = "b" * 40
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("mutation", ["extra", "missing", "renamed"])
def test_publish_requires_exactly_the_nine_prerelease_assets(hub, mutation) -> None:
    module, github, _tracks, _files, _state = hub
    assets = github.releases[github.source_tag]["assets"]
    if mutation == "extra":
        assets.append(github.asset("unexpected.txt", b"extra"))
    elif mutation == "missing":
        assets.pop()
    else:
        assets[0]["name"] = "renamed.dmg"
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_a_self_consistent_bundle_for_another_source_commit(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.combined["sourceCommit"] = "b" * 40
    github.platform["sourceCommit"] = "b" * 40
    github.refresh_source()
    with pytest.raises(module.PublishError, match="combined manifest sourceCommit"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("sourceCommit", "b" * 40),
        ("track", "nightly"),
        ("version", "0.5.7"),
        ("signing.mode", "candidate"),
        ("signing.distributable", "yes"),
        ("signing.candidatePlatforms", ["macos"]),
        ("builtPlatforms", ["macos", "windows"]),
        ("wheels", [{"unexpected": True}]),
    ],
)
def test_publish_rejects_a_wrong_combined_manifest(hub, path, value) -> None:
    module, github, _tracks, _files, _state = hub
    set_path(github.combined, path, value)
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("files", []),
        ("files.0.platform", "windows"),
        ("files.0.kind", "package"),
        ("files.0.filename", "other.dmg"),
        ("files.0.bytes", 1),
        ("files.0.sha256", "0" * 64),
        ("files.0.signing.method", "ad-hoc"),
        ("files.0.signing.teamId", "WRONG"),
        ("files.0.signing.notarized", False),
        ("files.0.signing.stapled", False),
        ("files.0.signing.notarySubmissions.0.status", "Invalid"),
        ("files.0.signing.notarySubmissions.1.status", "In Progress"),
    ],
)
def test_publish_rejects_a_wrong_file_or_signing_record(hub, path, value) -> None:
    module, github, _tracks, _files, _state = hub
    set_path(github.combined, path, value)
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_disagreement_between_file_and_platform_signing(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.combined["files"][0]["signing"] = copy.deepcopy(github.combined["files"][0]["signing"])
    github.combined["files"][0]["signing"]["teamId"] = "DIFFERENT"
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_an_additional_failed_notary_submission(hub) -> None:
    module, github, _tracks, _files, _state = hub
    submissions = github.combined["signing"]["byPlatform"]["macos"]["notarySubmissions"]
    submissions.append({"label": "extra", "id": "failed-submission", "status": "Invalid"})
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_more_than_one_combined_release_file(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.combined["files"].append(copy.deepcopy(github.combined["files"][0]))
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("field", ["sourceCommit", "track", "version", "signing"])
def test_publish_rejects_a_platform_manifest_that_disagrees(hub, field) -> None:
    module, github, _tracks, _files, _state = hub
    github.platform[field] = "different"
    github.refresh_source()
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_rejects_a_wrong_signed_dmg_digest_or_checksum_line(hub) -> None:
    module, github, _tracks, _files, _state = hub
    source = github.releases[github.source_tag]
    dmg = next(item for item in source["assets"] if item["name"].endswith(".dmg"))
    dmg["digest"] = "sha256:" + "0" * 64
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_falls_back_to_dmg_bytes_when_api_digest_is_null(hub) -> None:
    module, github, _tracks, _files, _state = hub
    source = github.releases[github.source_tag]
    dmg = next(item for item in source["assets"] if item["name"].endswith(".dmg"))
    dmg["digest"] = None
    dmg["_body"] = bytes([github.dmg[0] ^ 1]) + github.dmg[1:]
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_publish_accepts_a_null_api_digest_when_the_dmg_bytes_match(hub) -> None:
    module, github, _tracks, _files, _state = hub
    source = github.releases[github.source_tag]
    dmg = next(item for item in source["assets"] if item["name"].endswith(".dmg"))
    dmg["digest"] = None
    assert module.publish(TAG, SHA, github.next_id) == 0
    assert len(github.uploads) == 9


def test_publish_rejects_a_checksum_manifest_that_names_other_bytes(hub) -> None:
    module, github, _tracks, _files, _state = hub
    source = github.releases[github.source_tag]
    sums = next(item for item in source["assets"] if item["name"] == "SHA256SUMS")
    sums["_body"] = sums["_body"].replace(digest(github.dmg).encode(), b"0" * 64)
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


def test_existing_identical_target_assets_are_skipped_without_upload(hub) -> None:
    module, github, _tracks, files, _state = hub
    github.copy_source_assets_to_target()
    assert module.publish(TAG, SHA, github.next_id) == 0
    assert github.uploads == []
    assert "attached=0" in output_of(files)


def test_a_different_same_name_target_asset_fails_before_any_mutation(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.copy_source_assets_to_target()
    target = next(item for item in github.releases[TAG]["assets"] if item["name"] == "clients-manifest.json")
    target["_body"] = b"different published bytes"
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert github.uploads == []
    assert not any("--clobber" in arg for call in github.calls for arg in call)


def test_an_untrusted_upload_url_is_refused_before_writing(hub) -> None:
    module, github, _tracks, _files, _state = hub
    github.releases[TAG]["upload_url"] = "https://example.invalid/upload{?name,label}"
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert github.uploads == []


@pytest.mark.parametrize("name", INSTALLERS)
def test_new_target_asset_conflict_is_detected_before_uploading_any_missing_asset(hub, name) -> None:
    module, github, _tracks, _files, _state = hub
    github.releases[TAG]["assets"].append(github.asset(name, b"different"))
    with pytest.raises(module.PublishError, match=f"different bytes for {name}"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("name", INSTALLERS)
def test_publish_rejects_an_installer_rebuilt_by_another_run(hub, name) -> None:
    module, github, _tracks, _files, _state = hub
    body = github.installers[name] = b"different installer from another run"
    platform = "windows" if name == WINDOWS_EXE else "linux"
    for items in (github.combined["files"], github.unsigned_platforms[platform]["artifacts"]):
        item = next(row for row in items if row["filename"] == name)
        item.update(bytes=len(body), sha256=digest(body))
    github.refresh_source(artifact=False)
    with pytest.raises(module.PublishError, match="bytes differ from prerelease asset"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)

    github.refresh_artifact()
    artifact = github.artifacts[github.next_id][0]
    archive = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(artifact["_body"])) as original, zipfile.ZipFile(archive, "w") as altered:
        for filename in original.namelist():
            altered.writestr(filename, b"stale installer" if filename == name else original.read(filename))
    artifact["_body"] = archive.getvalue()
    with pytest.raises(module.PublishError, match=f"bytes differ from prerelease asset {name}"):
        module.publish(TAG, SHA, github.next_id)
    assert_no_writes(github)


@pytest.mark.parametrize("field", ["name", "size", "digest", "bytes"])
@pytest.mark.parametrize("name", INSTALLERS)
def test_a_readback_mismatch_fails_instead_of_reporting_success(hub, name, field) -> None:
    module, github, _tracks, _files, _state = hub

    def corrupt(_release, created) -> None:
        if created["name"] == name:
            key, value = {
                "name": ("name", "other"), "size": ("size", created["size"] + 1),
                "digest": ("digest", "sha256:" + "0" * 64), "bytes": ("_body", b"wrong"),
            }[field]
            created[key] = value

    github.on_upload = corrupt
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id)
    assert github.uploads


def test_wait_does_not_spend_active_polls_while_queued_or_waiting(hub, monkeypatch) -> None:
    module, _github, _tracks, _files, _state = hub
    rows = iter([
        {"id": 9, "status": "queued"},
        {"id": 9, "status": "waiting"},
        {"id": 9, "status": "in_progress"},
        {"id": 9, "status": "completed", "conclusion": "success"},
    ])
    monkeypatch.setattr(module, "read_run", lambda run_id: next(rows))
    sleeps = []
    monkeypatch.setattr(module, "sleep", sleeps.append)
    assert module.wait_for(9)["status"] == "completed"
    assert sleeps == [module.POLL_SECONDS] * 3


def test_active_wait_timeout_names_the_resume_path(hub, monkeypatch) -> None:
    module, _github, _tracks, _files, _state = hub
    monkeypatch.setattr(module, "ACTIVE_MAX_POLLS", 2)
    monkeypatch.setattr(module, "read_run", lambda run_id: {"id": run_id, "status": "in_progress"})
    with pytest.raises(module.PublishError, match="clients_run_id"):
        module.wait_for(9)


def test_script_has_no_forbidden_release_or_ref_mutation_surface() -> None:
    source = (SCRIPTS / "desktop_release.py").read_text(encoding="utf-8")
    ast.parse(source)
    for forbidden in ("git push", "update-ref", "release delete", "release edit", "release create", "--clobber"):
        assert forbidden not in source
    assert "create_github_app_token" not in source
    assert "runtime" + "Manifest" not in source
    assert "runtime" + "-manifest.json" not in source
    upload = source.index("def upload_missing")
    first_target_read = source.index("_release(tag)", upload)
    assert first_target_read < source.index("def _upload_one", upload)


@pytest.mark.parametrize("mode", ["formal", "candidate"])
def test_each_signing_mode_reads_only_its_own_prerelease(hub, mode) -> None:
    module, github, _tracks, _files, _state = hub
    if mode == "candidate":
        github.select_candidate()
    other = SOURCE_TAG if mode == "candidate" else CANDIDATE_SOURCE_TAG
    github.releases[other] = github.releases.pop(github.source_tag)
    with pytest.raises(module.PublishError):
        module.publish(TAG, SHA, github.next_id, macos_signing=mode)
    assert not github.uploads

