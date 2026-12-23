"""Regression tests for local artifact admission and GitHub manifest replacement."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import zipfile
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "attach_wheel_assets.py"


def _module():
    spec = importlib.util.spec_from_file_location("attach_wheel_assets", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={k: v for k, v in os.environ.items() if k not in {"GH_TOKEN", "GITHUB_TOKEN"}},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_script_exists_and_compiles() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    compile(source, str(SCRIPT), "exec")


SHA = "1234567" + "0" * 33


def _args(directory, track="stable", version="0.5.5.5"):
    return ["--tag", track, "--source-sha", SHA, "--version", version,
            "--directory", str(directory), "--github-repo", "Hyprial/mobe"]


def test_missing_github_token_is_not_evaluable(tmp_path):
    done = _run(*_args(tmp_path))
    assert done.returncode == 2, done.stderr
    assert "missing GH_TOKEN" in done.stderr


def write_artifacts(directory, version, remote="https://github.com/Hyprial/mobe.git", commit=SHA):
    lines = []
    for platform in _module().PLATFORM_TAGS:
        name = f"mobe-{version}-cp312-abi3-{platform}.whl"
        path = directory / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("mobe/_gui/release.json", json.dumps({
                "sourceRemote": remote, "sourceCommit": commit, "packageVersion": version,
            }))
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n")
    (directory / "SHA256SUMS").write_text("".join(lines))
    return path


@pytest.mark.parametrize(("track", "version"), [("stable", "0.5.5.5"), ("nightly", "0.5.5.5+g1234567")])
def test_dry_run_verifies_local_manifest_without_credentials(tmp_path, track, version):
    write_artifacts(tmp_path, version)
    done = _run(*_args(tmp_path, track, version), "--dry-run")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("problem", ["source SHA", "remote", "hash", "missing", "unexpected", "sdist", "symlink"])
def test_reject_bad_artifacts_before_upload(monkeypatch, tmp_path, problem):
    module = _module()
    kwargs = {}
    if problem == "source SHA":
        kwargs["commit"] = SHA[:-1] + "f"
    if problem == "remote":
        kwargs["remote"] = "https://example.invalid/private.git"
    path = write_artifacts(tmp_path, "0.5.5.5", **kwargs)
    if problem == "hash":
        path.write_bytes(b"changed")
    if problem == "missing":
        path.unlink()
    if problem == "unexpected":
        (tmp_path / "unexpected.whl").touch()
    if problem == "sdist":
        (tmp_path / "mobe-0.5.5.5.tar.gz").touch()
    if problem == "symlink":
        source = path.rename(path.with_suffix(".source"))
        path.symlink_to(source)
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path)])
    monkeypatch.setattr(module, "_http", lambda *a, **kw: pytest.fail("GitHub called before validation"))
    assert module.main() == 1


@pytest.mark.parametrize("abi", ["py3-none", "cp312-abi3"])
def test_internal_plan_selects_exactly_five_wheels_and_sums(abi) -> None:
    module = _module()
    version = "0.5.5+g1234567"
    names = [f"mobe-{version}-{abi}-{tag}.whl" for tag in module.PLATFORM_TAGS]
    assert module.asset_plan(names, version) == (*sorted(names), "SHA256SUMS")


@pytest.mark.parametrize("problem", ["mixed", "unsupported", "duplicate", "unsafe"])
def test_asset_plan_refuses_abi_or_name_ambiguity(problem) -> None:
    module = _module()
    version = "0.5.5+g1234567"
    names = [f"mobe-{version}-cp312-abi3-{tag}.whl" for tag in module.PLATFORM_TAGS]
    if problem == "mixed":
        names[0] = names[0].replace("cp312-abi3", "py3-none")
    elif problem == "unsupported":
        names = [name.replace("cp312-abi3", "cp313-abi3") for name in names]
    elif problem == "duplicate":
        names[-1] = names[0]
    else:
        names[0] = "../" + names[0]
    with pytest.raises(module.WheelSetError):
        module.asset_plan(names, version)


def _complete_assets(module, version: str, *, canonical: bool = True, distribution="mobe"):
    import hashlib

    assets = []
    lines = []
    for index, platform in enumerate(module.PLATFORM_TAGS, 1):
        name = f"{distribution}-{version}-py3-none-{platform}.whl"
        body = f"wheel-{index}".encode()
        assets.append({"id": index, "name": name, "body": body})
        lines.append(f"{hashlib.sha256(body).hexdigest()}  {name}")
    manifest = ("\n".join(sorted(lines)) + "\n").encode()
    assets.append(
        {
            "id": 10,
            "name": "SHA256SUMS" if canonical else "SHA256SUMS.previous-10",
            "body": manifest,
        }
    )
    return assets, manifest


def test_second_pointer_rename_exhausts_retries_then_rolls_back(capsys) -> None:
    module = _module()
    assets, manifest = _complete_assets(module, "0.5.4+gold0000")
    old = assets[-1]
    staged = {"id": 20, "name": "SHA256SUMS.0.5.5+gnew0000", "body": manifest}
    attempts: list[tuple[int, str]] = []

    def rename(_repo, asset_id, name, _token, *, dry_run):
        attempts.append((asset_id, name))
        if asset_id == staged["id"]:
            return False
        next(asset for asset in [old, staged] if asset["id"] == asset_id)["name"] = name
        return True

    rc = module._swap_manifest_pointer(
        "Hyprial/mobe", old, staged, "token", dry_run=False,
        repair_command="repair-now", rename=rename, sleep=lambda _delay: None,
    )
    assert rc == 1
    assert old["name"] == "SHA256SUMS"
    assert attempts.count((20, "SHA256SUMS")) == module.NETWORK_RETRY_ATTEMPTS
    assert attempts[-1] == (10, "SHA256SUMS")
    assert "previous complete manifest was restored" in capsys.readouterr().err


def test_pointer_rename_and_rollback_failure_is_loud_and_preserves_assets(capsys) -> None:
    module = _module()
    assets, manifest = _complete_assets(module, "0.5.4+gold0000")
    old = assets[-1]
    staged = {"id": 20, "name": "SHA256SUMS.0.5.5+gnew0000", "body": manifest}
    original_ids = {asset["id"] for asset in [*assets, staged]}
    attempts: list[tuple[int, str]] = []

    def rename(_repo, asset_id, name, _token, *, dry_run):
        attempts.append((asset_id, name))
        if name == "SHA256SUMS.previous-10":
            old["name"] = name
            return True
        return False

    rc = module._swap_manifest_pointer(
        "Hyprial/mobe", old, staged, "token", dry_run=False,
        repair_command="repair-now", rename=rename, sleep=lambda _delay: None,
    )
    assert rc == 4
    assert {asset["id"] for asset in [*assets, staged]} == original_ids
    assert attempts.count((20, "SHA256SUMS")) == module.NETWORK_RETRY_ATTEMPTS
    assert attempts.count((10, "SHA256SUMS")) == module.NETWORK_RETRY_ATTEMPTS
    error = capsys.readouterr().err
    assert "SHA256SUMS.previous-10" in error
    assert "repair-now" in error
    assert "CANONICAL SHA256SUMS IS MISSING" in error


def test_first_pointer_rename_lost_responses_rolls_back_applied_change(capsys) -> None:
    module = _module()
    assets, manifest = _complete_assets(module, "0.5.4+gold0000")
    old = assets[-1]
    staged = {"id": 20, "name": "SHA256SUMS.0.5.5+gnew0000", "body": manifest}
    backup_name = "SHA256SUMS.previous-10"
    remote_old = dict(old)
    attempts: list[tuple[int, str]] = []

    def rename(_repo, asset_id, name, _token, *, dry_run):
        attempts.append((asset_id, name))
        if name == backup_name:
            # GitHub applied every PATCH, but every response was lost.
            remote_old["name"] = name
            return False
        remote_old["name"] = name
        return True

    def release(_repo, _tag, _token, *, dry_run):
        return {"assets": [remote_old, staged]}

    rc = module._swap_manifest_pointer(
        "Hyprial/mobe", old, staged, "token", tag="internal", dry_run=False,
        repair_command="repair-now", rename=rename, release=release,
        sleep=lambda _delay: None,
    )
    assert rc == 1
    assert remote_old["name"] == "SHA256SUMS"
    assert attempts.count((10, backup_name)) == module.NETWORK_RETRY_ATTEMPTS
    assert attempts[-1] == (10, "SHA256SUMS")
    assert not any(asset_id == 20 for asset_id, _name in attempts)
    assert "previous complete manifest was restored" in capsys.readouterr().err


def test_first_pointer_rename_lost_responses_and_rollback_failure_is_loud(capsys) -> None:
    module = _module()
    assets, manifest = _complete_assets(module, "0.5.4+gold0000")
    old = assets[-1]
    staged = {"id": 20, "name": "SHA256SUMS.0.5.5+gnew0000", "body": manifest}
    backup_name = "SHA256SUMS.previous-10"
    remote_old = dict(old)

    def rename(_repo, _asset_id, name, _token, *, dry_run):
        if name == backup_name:
            remote_old["name"] = name
        return False

    rc = module._swap_manifest_pointer(
        "Hyprial/mobe", old, staged, "token", tag="internal", dry_run=False,
        repair_command="repair-now", rename=rename,
        release=lambda *_args, **_kwargs: {"assets": [remote_old, staged]},
        sleep=lambda _delay: None,
    )
    assert rc == 4
    error = capsys.readouterr().err
    assert "CANONICAL SHA256SUMS IS MISSING" in error
    assert backup_name in error
    assert "repair-now" in error


def test_next_run_repairs_missing_canonical_from_newest_complete_manifest() -> None:
    module = _module()
    old_assets, _old_manifest = _complete_assets(
        module, "0.5.4+gold0000", canonical=False
    )
    new_assets, new_manifest = _complete_assets(
        module, "0.5.5+gnew0000", canonical=False
    )
    # Keep both complete wheel sets, but give the staged candidate the newest id.
    staged = {
        "id": 30,
        "name": "SHA256SUMS.0.5.5+gnew0000",
        "body": new_manifest,
    }
    assets = old_assets + new_assets[:-1] + [staged]
    renamed: list[tuple[int, str]] = []

    def body(asset, _token):
        return asset["body"]

    def rename(_repo, asset_id, name, _token, *, dry_run):
        renamed.append((asset_id, name))
        next(asset for asset in assets if asset["id"] == asset_id)["name"] = name
        return True

    assert module._repair_missing_manifest(
        assets, "Hyprial/mobe", "token", dry_run=False,
        repair_command="repair-now", asset_bytes=body, rename=rename,
        sleep=lambda _delay: None,
    )
    assert renamed == [(30, "SHA256SUMS")]
    canonical = next(asset for asset in assets if asset["name"] == "SHA256SUMS")
    assert canonical["body"] == new_manifest


def _asset_api(assets, uploads, renames):
    def http(url, *, method="GET", data=None, headers=None):
        from urllib.parse import parse_qs, urlsplit

        if "/releases/tags/" in url:
            return 200, json.dumps({"upload_url": "https://upload.invalid", "assets": [
                {k: v for k, v in item.items() if k != "body"} for item in assets
            ]}).encode(), {}
        if method == "POST":
            name = parse_qs(urlsplit(url).query)["name"][0]
            uploads.append(name)
            identity = max(item["id"] for item in assets) + 1
            asset = {"id": identity, "name": name, "url": f"https://asset.invalid/{identity}"}
            assets.append(dict(asset, body=data))
            return 201, json.dumps(asset).encode(), {}
        item = next(asset for asset in assets if asset["id"] == int(url.rsplit("/", 1)[-1]))
        if method == "DELETE":
            assets.remove(item)
            return 204, b"", {}
        if method == "PATCH":
            item["name"] = json.loads(data)["name"]
            renames.append((item["id"], item["name"]))
            return 200, b"{}", {}
        return 200, item["body"], {}

    return http


@pytest.mark.parametrize("case", [
    "complete", "missing-wheel", "damaged-wheel", "changed-manifest", "staged", "wrong-backup-id", "nightly",
])
def test_previous_stable_distribution_recovery(monkeypatch, tmp_path, case):
    module = _module()
    track = "nightly" if case == "nightly" else "stable"
    version = "0.5.5.5+g1234567" if track == "nightly" else "0.5.5.5"
    write_artifacts(tmp_path, version)
    remote, body = _complete_assets(module, "0.5.4", canonical=False, distribution="retired")
    backup = remote[-1]
    monkeypatch.setattr(module, "PREVIOUS_STABLE_MANIFEST_SHA256", hashlib.sha256(body).hexdigest())
    if case == "missing-wheel":
        remote.pop(0)
    if case == "damaged-wheel":
        remote[0]["body"] += b"changed"
    if case == "changed-manifest":
        backup["body"] = b"\n".join(reversed(body.splitlines())) + b"\n"
    if case == "staged":
        backup["name"] = "SHA256SUMS.0.5.4"
    if case == "wrong-backup-id":
        backup["name"] = "SHA256SUMS.previous-11"
    for item in remote:
        item["url"] = f"https://api.invalid/assets/{item['id']}"
    renames = []
    uploads = []
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path, track, version)])
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    monkeypatch.setattr(module, "_http", _asset_api(remote, uploads, renames))
    result = module.main()
    if case == "complete":
        assert result == 0
        assert renames[0] == (backup["id"], "SHA256SUMS")
        assert {obj["name"]: obj["body"] for obj in remote} == {
            path.name: path.read_bytes() for path in tmp_path.iterdir()
        }
    else:
        assert result == 4
        assert not renames and not uploads


def test_main_reuses_exact_local_artifacts_on_retry(monkeypatch, tmp_path):
    module = _module()
    write_artifacts(tmp_path, "0.5.5.5")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path)])
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    assets = [
        {"id": 99, "name": "SHA256SUMS", "body": b"previous", "url": "https://asset.invalid/99"},
        {"id": 98, "name": "SHA256SUMS.0.4.0", "body": b"stale", "url": "https://asset.invalid/98"},
    ]
    uploads = []

    monkeypatch.setattr(module, "_http", _asset_api(assets, uploads, []))
    assert module.main() == 0
    assert "SHA256SUMS.0.4.0" not in {item["name"] for item in assets}
    assets.append({"id": 200, "name": "SHA256SUMS.0.4.1", "body": b"retry", "url": "https://asset.invalid/200"})
    assert module.main() == 0
    assert len(uploads) == 6
    assert {obj["name"]: obj["body"] for obj in assets} == {
        path.name: path.read_bytes() for path in tmp_path.iterdir()
    }


TITLE_REPO = "owner/mobe"
TITLE_SHA = "1234567" + "0" * 33
TITLE_VERSION = "0.5.5.5+g1234567"
TITLE_NAME = f"internal @ {TITLE_SHA[:8]}"
OTHER_BUILD_NAME = "internal @ " + TITLE_SHA[:7] + ("9" if TITLE_SHA[7] != "9" else "8")


def _release_api(assets, *, title, answer=200):
    """The asset stand-in plus the release endpoints a rename needs.

    The release of whichever tag is asked for has id 77, the given ``title``
    and ``assets``. Every PATCH to the release itself is recorded by its
    payload in ``edits`` and answers with ``answer``; only 200 renames.
    """

    edits = []
    inner = _asset_api(assets, [], [])
    state = {"title": title}

    def http(url, *, method="GET", data=None, headers=None):
        if "/releases/tags/" in url and method == "GET":
            listed = [{k: v for k, v in item.items() if k != "body"} for item in assets]
            return 200, json.dumps({"id": 77, "name": state["title"], "tag_name": url.rsplit("/", 1)[-1],
                                    "upload_url": "https://upload.invalid", "assets": listed}).encode(), {}
        if url.endswith("/releases/77"):
            edits.append(json.loads(data or b"{}"))
            if answer == 200:
                state["title"] = json.loads(data)["name"]
            return answer, b"{}", {}
        return inner(url, method=method, data=data, headers=headers)

    return http, edits, state


def _older_build():
    """The Release while an older build is selected: five retired wheels under a manifest."""

    wheels = [{"id": 90 + index, "name": f"retired-0.5.4-{index}.whl", "body": b"old",
               "url": f"https://asset.invalid/{90 + index}"} for index in range(5)]
    return [*wheels, {"id": 99, "name": "SHA256SUMS", "body": b"previous", "url": "https://asset.invalid/99"}]


def _this_build(directory):
    """The Release once this very build is selected: the bytes of ``directory``, with a fresh id each."""

    rows = [{"id": 90 + index, "name": path.name, "body": path.read_bytes(),
             "url": f"https://asset.invalid/{90 + index}"}
            for index, path in enumerate(sorted(directory.glob("*.whl")))]
    return [*rows, {"id": 99, "name": "SHA256SUMS", "body": (directory / "SHA256SUMS").read_bytes(),
                    "url": "https://asset.invalid/99"}]


def _attach(monkeypatch, tmp_path, *, track="internal", version=TITLE_VERSION, sha=TITLE_SHA, title, assets, answer=200):
    """Run ``main`` once on a valid wheel set against the release stand-in; return (exit, edits, state).

    ``assets`` is the asset list of the stand-in Release, or a function of the wheel
    directory that returns it. A function is called after the wheels are written: a
    wheel is a zip archive, and its bytes carry the time of writing, so bytes read
    before the write are those of another build whenever the clock steps in between.
    """

    module = _module()
    write_artifacts(tmp_path, version, commit=sha)
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--tag", track, "--source-sha", sha, "--version", version,
        "--directory", str(tmp_path), "--github-repo", TITLE_REPO,
    ])
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    http, edits, state = _release_api(assets(tmp_path) if callable(assets) else assets, title=title, answer=answer)
    monkeypatch.setattr(module, "_http", http)
    return module.main(), edits, state


@pytest.mark.parametrize("title", ["internal", OTHER_BUILD_NAME])
def test_the_internal_release_is_named_for_the_build_once_its_manifest_is_swapped_in(monkeypatch, tmp_path, title) -> None:
    """After the pointer swap the name carries the build SHA: the tag rolls, so the name is the
    only thing on the Releases page that says which build is published."""

    code, edits, state = _attach(monkeypatch, tmp_path, title=title, assets=_older_build())
    assert code == 0
    assert state["title"] == TITLE_NAME
    assert edits == [{"name": TITLE_NAME}]


def test_the_internal_release_is_named_for_the_build_when_it_was_already_selected(monkeypatch, tmp_path) -> None:
    """A rerun of a publication whose wheels are all in place still brings the name up to date."""

    code, edits, state = _attach(monkeypatch, tmp_path, title="internal", assets=_this_build)
    assert code == 0
    assert state["title"] == TITLE_NAME
    assert edits == [{"name": TITLE_NAME}]


def test_the_internal_release_name_keeps_the_eighth_character(monkeypatch, tmp_path) -> None:
    """Two builds whose SHAs share their first seven characters must not share a name."""

    sha = "1234567a" + "b" * 32
    code, edits, state = _attach(monkeypatch, tmp_path, sha=sha, title="internal", assets=_older_build())
    assert code == 0
    assert state["title"] == "internal @ 1234567a"


def test_an_internal_release_already_bearing_its_name_is_not_patched(monkeypatch, tmp_path) -> None:
    code, edits, state = _attach(monkeypatch, tmp_path, title=TITLE_NAME, assets=_this_build)
    assert code == 0
    assert state["title"] == TITLE_NAME
    assert edits == []


@pytest.mark.parametrize("track,version,title", [
    ("stable", "0.5.5.5", "stable (v0.5.5.5)"),
    ("nightly", "0.5.5.5+g1234567", "mobe nightly (rolling)"),
])
def test_stable_and_nightly_release_names_are_never_changed(monkeypatch, tmp_path, track, version, title) -> None:
    code, edits, state = _attach(monkeypatch, tmp_path, track=track, version=version, title=title, assets=_this_build)
    assert code == 0
    assert state["title"] == title
    assert edits == []


def test_a_release_that_refuses_the_new_name_fails_the_run_and_keeps_every_asset(monkeypatch, tmp_path) -> None:
    """The wheels are published by then: the refusal is reported, not retried and not undone."""

    assets = _older_build()
    code, edits, state = _attach(monkeypatch, tmp_path, title="internal", assets=assets, answer=500)
    assert code != 0
    assert edits == [{"name": TITLE_NAME}]
    assert state["title"] == "internal"
    assert len(assets) == 6 and [item["name"] for item in assets].count("SHA256SUMS") == 1


def _dry_run(monkeypatch, tmp_path, *, track, version):
    module = _module()
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--tag", track, "--source-sha", TITLE_SHA, "--version", version,
        "--directory", str(tmp_path), "--github-repo", TITLE_REPO, "--dry-run",
    ])
    write_artifacts(tmp_path, version)
    monkeypatch.setattr(module, "_http", lambda *a, **kw: pytest.fail("GitHub called from a dry run"))
    return module.main()


def test_a_dry_run_prints_the_name_it_would_set_and_calls_no_one(monkeypatch, tmp_path, capsys) -> None:
    """No credential, no GitHub call: the name follows from ``--source-sha`` alone."""

    assert _dry_run(monkeypatch, tmp_path, track="internal", version=TITLE_VERSION) == 0
    assert f'would name the internal release "{TITLE_NAME}"' in capsys.readouterr().out


@pytest.mark.parametrize("track,version", [("stable", "0.5.5.5"), ("nightly", "0.5.5.5+g1234567")])
def test_a_dry_run_names_no_stable_or_nightly_release(monkeypatch, tmp_path, capsys, track, version) -> None:
    assert _dry_run(monkeypatch, tmp_path, track=track, version=version) == 0
    assert "would name" not in capsys.readouterr().out


UPLOAD_URL = "https://uploads.github.com/repos/owner/repo/releases/7/assets{?name,label}"
WHEEL = b"wheel bytes"


class _ReleaseServer:
    """A release whose uploads answer from a script: status, and what is stored on the server."""

    def __init__(self, *answers, lookups=(), digest=True, page=()):
        self.answers, self.lookups, self.digest = list(answers), list(lookups), digest
        self.assets, self.calls, self.waits = list(page), [], []

    def store(self, body, state="uploaded"):
        asset = {"id": 900 + len(self.assets), "name": "one.whl", "state": state, "size": len(body),
                 "url": "https://api.github.com/asset", "body": body}
        if self.digest:
            asset["digest"] = f"sha256:{hashlib.sha256(body).hexdigest()}"
        self.assets.append(asset)
        return asset

    def __call__(self, url, *, method="GET", data=None, headers=None):
        self.calls.append(method if method != "GET" else "bytes" if url.endswith("/asset") else "list")
        if method == "POST":
            status, stored = self.answers.pop(0)
            asset = None if stored is None else self.store(*stored)
            return status, json.dumps(asset, default=str).encode(), {}
        if method == "DELETE":
            self.assets = [item for item in self.assets if not url.endswith(f"/{item['id']}")]
            return 204, b"", {}
        if url.endswith("/asset"):
            return 200, self.assets[-1]["body"], {}
        assert url.startswith("https://api.github.com/repos/owner/repo/releases/7/assets?per_page=100&page=")
        status = self.lookups.pop(0) if self.lookups else 200
        start = (int(url.rsplit("=", 1)[1]) - 1) * 100
        return status, json.dumps(self.assets[start:start + 100], default=str).encode(), {}

    def upload(self, monkeypatch):
        module = _module()
        monkeypatch.setattr(module, "_http", self)
        return module._upload("owner/repo", 7, UPLOAD_URL, "token", WHEEL, "one.whl",
                              dry_run=False, sleep=self.waits.append)


@pytest.mark.parametrize("status", [0, 429, 500, 502, 503])
def test_an_upload_without_a_usable_answer_is_looked_up_then_sent_again(monkeypatch, status) -> None:
    server = _ReleaseServer((status, None), (201, (WHEEL,)))
    assert server.upload(monkeypatch)["name"] == "one.whl"
    assert server.calls == ["POST", "list", "POST"]
    assert server.waits == [10.0]


@pytest.mark.parametrize("digest", [True, False])
def test_an_upload_that_arrived_without_its_answer_is_not_sent_again(monkeypatch, digest) -> None:
    server = _ReleaseServer((0, (WHEEL,)), digest=digest)
    assert server.upload(monkeypatch)["id"] == 900
    assert server.calls.count("POST") == 1
    assert ("bytes" in server.calls) is not digest


def test_an_upload_found_only_on_the_second_page_is_not_sent_again(monkeypatch) -> None:
    others = [{"id": number, "name": f"other-{number}"} for number in range(100)]
    server = _ReleaseServer((0, (WHEEL,)), page=others)
    assert server.upload(monkeypatch)["name"] == "one.whl"
    assert server.calls == ["POST", "list", "list"]


@pytest.mark.parametrize("other", [b"other bytes", b"short"])
def test_an_uploaded_file_with_other_content_is_refused_and_left_alone(monkeypatch, capsys, other) -> None:
    server = _ReleaseServer((0, (other,)))
    assert server.upload(monkeypatch) is None
    assert server.calls == ["POST", "list"] and len(server.assets) == 1
    assert "unexpected bytes" in capsys.readouterr().err


def test_the_unfinished_remains_of_an_upload_are_removed_before_the_next_try(monkeypatch) -> None:
    server = _ReleaseServer((502, (b"", "starter")), (201, (WHEEL,)))
    assert server.upload(monkeypatch)["state"] == "uploaded"
    assert server.calls == ["POST", "list", "DELETE", "POST"]
    assert len(server.assets) == 1


def test_uploads_stop_after_three_tries_and_leave_nothing_unfinished(monkeypatch, capsys) -> None:
    server = _ReleaseServer((0, None), (503, None), (502, (b"", "starter")))
    assert server.upload(monkeypatch) is None
    assert server.calls.count("POST") == 3 and server.calls[-2:] == ["list", "DELETE"]
    assert server.waits == [10.0, 30.0] and server.assets == []
    assert "uploading one.whl returned 502" in capsys.readouterr().err


def test_the_last_try_counts_when_only_its_answer_was_lost(monkeypatch) -> None:
    server = _ReleaseServer((0, None), (0, None), (0, (WHEEL,)))
    assert server.upload(monkeypatch)["name"] == "one.whl"


def test_nothing_is_sent_again_while_the_release_cannot_be_read(monkeypatch) -> None:
    server = _ReleaseServer((0, (WHEEL,)), lookups=[0, 503])
    assert server.upload(monkeypatch)["name"] == "one.whl"
    assert server.calls == ["POST", "list", "list", "list"]

    unreadable = _ReleaseServer((0, None), lookups=[0, 0, 0])
    assert unreadable.upload(monkeypatch) is None
    assert unreadable.calls.count("POST") == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_a_refused_upload_is_never_retried(monkeypatch, status) -> None:
    server = _ReleaseServer((status, None))
    assert server.upload(monkeypatch) is None
    assert server.calls == ["POST"] and server.waits == []


def test_a_repeat_refused_because_the_first_upload_finished_late_uses_that_upload(monkeypatch) -> None:
    server = _ReleaseServer((0, None), (422, (WHEEL,)))
    assert server.upload(monkeypatch)["name"] == "one.whl"
    assert server.calls == ["POST", "list", "POST", "list"]


@pytest.mark.parametrize("arrived", [False, True])
def test_one_lost_connection_during_the_uploads_does_not_stop_the_publication(monkeypatch, tmp_path, arrived) -> None:
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    module = _module()
    write_artifacts(tmp_path, "0.5.5.5")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path)])
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    assets = [{"id": 99, "name": "SHA256SUMS", "body": b"previous", "url": "https://asset.invalid/99"}]
    uploads, lost = [], []
    answer = _asset_api(assets, uploads, [])

    def http(url, *, method="GET", data=None, headers=None):
        if "/assets?per_page=" in url:
            listed = [dict({k: v for k, v in item.items() if k != "body"}, size=len(item["body"])) for item in assets]
            return 200, json.dumps(listed).encode(), {}
        if method == "POST" and len(uploads) == 3 and not lost:
            lost.append(url)
            if arrived:
                answer(url, method=method, data=data, headers=headers)
            return 0, b"no answer", {}
        return answer(url, method=method, data=data, headers=headers)

    monkeypatch.setattr(module, "_http", http)
    assert module.main() == 0
    assert len(lost) == 1 and len(uploads) == len(set(uploads)) == 6
    assert {item["name"]: item["body"] for item in assets} == {
        path.name: path.read_bytes() for path in tmp_path.iterdir()
    }


def test_attach_selects_wheels_and_v2_manifest_by_name_never_uploading_v2(monkeypatch, tmp_path) -> None:
    module = _module()
    write_artifacts(tmp_path, "0.5.6.3")
    complete = (tmp_path / "SHA256SUMS").read_bytes()
    real_wheel_objects = module.wheel_objects

    def split_objects(directory, track, source_sha):
        items = list(real_wheel_objects(directory, track, source_sha))
        return [
            type(obj)(obj.key, b"different-legacy-bytes\n", obj.content_type)
            if obj.key.endswith("/SHA256SUMS")
            else obj
            for obj in items
        ]

    monkeypatch.setattr(module, "wheel_objects", split_objects)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path, version="0.5.6.3")])
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    assets: list[dict[str, object]] = [
        {"id": 99, "name": "SHA256SUMS", "body": b"previous", "url": "https://asset.invalid/99"},
    ]
    uploads: list[str] = []
    monkeypatch.setattr(module, "_http", _asset_api(assets, uploads, []))
    assert module.main() == 0
    uploaded_by_name = {str(item["name"]): item["body"] for item in assets}
    assert "SHA256SUMS.v2" not in uploaded_by_name
    assert len(uploaded_by_name) == 6
    assert uploaded_by_name["SHA256SUMS"] == complete


def test_attach_writes_complete_unfrozen_manifest_to_github_release_while_freeze_is_active(
    monkeypatch, tmp_path
) -> None:
    module = _module()
    write_artifacts(tmp_path, "0.5.6.3")
    complete = (tmp_path / "SHA256SUMS").read_bytes()
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_args(tmp_path, version="0.5.6.3")])
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(module, "require_current_track", lambda *args: None)
    assets: list[dict[str, object]] = [
        {"id": 99, "name": "SHA256SUMS", "body": b"previous", "url": "https://asset.invalid/99"},
    ]
    uploads: list[str] = []
    monkeypatch.setattr(module, "_http", _asset_api(assets, uploads, []))
    assert module.main() == 0
    uploaded_by_name = {str(item["name"]): item["body"] for item in assets}
    assert "SHA256SUMS.v2" not in uploaded_by_name
    assert len(uploaded_by_name) == 6
    assert uploaded_by_name["SHA256SUMS"] == complete
    assert b"mobe-0.5.6.3-cp312-abi3-win_amd64.whl" in uploaded_by_name["SHA256SUMS"]
    assert b"mobe-0.5.5.7-cp312-abi3-win_amd64.whl" not in uploaded_by_name["SHA256SUMS"]
