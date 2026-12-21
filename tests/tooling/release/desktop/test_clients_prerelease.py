"""Run package-clients' prerelease step against a fake gh and pin its no-overwrite rule.

Decision record (five-platform design P2, #1605): the clients-<track>-<sha7>
prerelease is never rewritten. These tests extract the real step from the
workflow and run it with bash against a fake ``gh`` that keeps one release on
disk, so they check behaviour rather than the script's spelling: identical
assets are skipped, different bytes fail before any upload, missing assets are
added, a non-prerelease tag is refused, and a new tag is created once.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github/workflows/package-clients.yml"
STEP = "Publish prerelease to GitHub Releases"
TAG = "clients-internal-1234567"

FAKE_GH = r'''
import json, os, shutil, sys
from pathlib import Path

state = Path(os.environ["FAKE_GH_STATE"])
assets = state / "assets"
with (state / "calls.jsonl").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
if args[:1] != ["release"] or len(args) < 3:
    sys.exit(f"unexpected gh call {args}")
verb, tag, rest = args[1], args[2], args[3:]
exists = assets.is_dir()
if verb == "view":
    if not exists or tag != os.environ["FAKE_GH_TAG"]:
        sys.exit("release not found")
    if not rest:
        sys.exit(0)
    query = rest[rest.index("--jq") + 1]
    if query == ".isPrerelease":
        print("true" if (state / "prerelease").exists() else "false")
    elif query == ".assets[].name":
        for path in sorted(assets.iterdir()):
            print(path.name)
    else:
        for path in sorted(assets.iterdir()):
            print(f"{path.name}\t{path.stat().st_size}")
elif verb == "download":
    name = rest[rest.index("--pattern") + 1]
    target = Path(rest[rest.index("--dir") + 1])
    shutil.copyfile(assets / name, target / name)
elif verb == "upload":
    if "--clobber" in rest:
        sys.exit("upload --clobber is forbidden")
    for item in rest:
        if (assets / Path(item).name).exists():
            sys.exit(f"asset already exists: {Path(item).name}")
    for item in rest:
        shutil.copyfile(item, assets / Path(item).name)
elif verb == "create":
    if exists:
        sys.exit("release already exists")
    assets.mkdir(parents=True)
    (state / "prerelease").touch()
    for item in [a for a in rest if Path(a).is_file() and Path(a).parent.name == "release-bundle"]:
        shutil.copyfile(item, assets / Path(item).name)
else:
    sys.exit(f"gh release {verb} is not allowed in this step")
'''


def _step_script() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = [step for step in workflow["jobs"]["release"]["steps"] if step.get("name") == STEP]
    assert len(steps) == 1
    return steps[0]["run"]


def _bench(tmp_path: Path, bundle: dict[str, bytes], existing: dict[str, bytes] | None, *, prerelease: bool = True):
    runner_temp = tmp_path / "runner"
    release_bundle = runner_temp / "release-bundle"
    release_bundle.mkdir(parents=True)
    for name, body in bundle.items():
        (release_bundle / name).write_bytes(body)
    state = tmp_path / "gh-state"
    state.mkdir()
    if existing is not None:
        (state / "assets").mkdir()
        for name, body in existing.items():
            (state / "assets" / name).write_bytes(body)
        if prerelease:
            (state / "prerelease").touch()
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
    (tools / "gh").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tools / "fake_gh.py"}" "$@"\n', encoding="utf-8")
    (tools / "uv").write_text('#!/bin/sh\nfor last; do :; done\nprintf "notes\\n" > "$last"\n', encoding="utf-8")
    for tool in ("gh", "uv"):
        (tools / tool).chmod(0o755)
    env = {
        "PATH": f"{tools}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "RUNNER_TEMP": str(runner_temp),
        "MOBE_RELEASE_TRACK": "internal",
        "SHORT_SHA": "1234567",
        "SOURCE_SHA": "1234567" + "0" * 33,
        "SIGNING_MODE": "formal",
        "FAKE_GH_STATE": str(state),
        "FAKE_GH_TAG": TAG,
    }
    return env, state


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", _step_script()],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )


def _calls(state: Path) -> list[list[str]]:
    return [json.loads(line) for line in (state / "calls.jsonl").read_text().splitlines()]


def _held(state: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted((state / "assets").iterdir())}


class TestClientsPrerelease:
    def test_a_new_tag_is_created_once_with_every_asset(self, tmp_path: Path) -> None:
        bundle = {"mobe.apk": b"apk", "SHA256SUMS": b"sums"}
        env, state = _bench(tmp_path, bundle, None)
        result = _run(env)
        assert result.returncode == 0, result.stderr
        assert _held(state) == bundle
        assert [call[1] for call in _calls(state) if call[1] in {"create", "upload"}] == ["create"]

    def test_identical_assets_are_skipped_and_nothing_is_uploaded(self, tmp_path: Path) -> None:
        bundle = {"mobe.apk": b"apk", "SHA256SUMS": b"sums"}
        env, state = _bench(tmp_path, bundle, dict(bundle))
        result = _run(env)
        assert result.returncode == 0, result.stderr
        assert _held(state) == bundle
        assert not [call for call in _calls(state) if call[1] in {"upload", "create", "edit", "delete"}]

    def test_only_missing_assets_are_added(self, tmp_path: Path) -> None:
        bundle = {"mobe.apk": b"apk", "mobe.dmg": b"dmg", "SHA256SUMS": b"sums"}
        env, state = _bench(tmp_path, bundle, {"mobe.apk": b"apk"})
        result = _run(env)
        assert result.returncode == 0, result.stderr
        assert _held(state) == bundle
        uploads = [call for call in _calls(state) if call[1] == "upload"]
        assert len(uploads) == 1
        assert sorted(Path(item).name for item in uploads[0][3:]) == ["SHA256SUMS", "mobe.dmg"]

    def test_different_bytes_fail_before_any_upload(self, tmp_path: Path) -> None:
        bundle = {"mobe.apk": b"rebuilt apk", "mobe.dmg": b"dmg", "SHA256SUMS": b"sums"}
        held = {"mobe.apk": b"first apk", "SHA256SUMS": b"sums"}
        env, state = _bench(tmp_path, bundle, held)
        result = _run(env)
        assert result.returncode != 0
        assert "different bytes for mobe.apk" in result.stderr
        assert _held(state) == held
        assert not [call for call in _calls(state) if call[1] in {"upload", "create", "edit", "delete"}]

    def test_a_tag_that_is_not_a_prerelease_is_refused(self, tmp_path: Path) -> None:
        bundle = {"mobe.apk": b"apk"}
        env, state = _bench(tmp_path, bundle, {}, prerelease=False)
        result = _run(env)
        assert result.returncode != 0
        assert "non-prerelease" in result.stderr
        assert not [call for call in _calls(state) if call[1] in {"upload", "create"}]


def test_the_step_never_clobbers_or_rewrites_the_release() -> None:
    script = _step_script()
    assert "--clobber" not in script
    assert "gh release edit" not in script
    assert "gh release delete" not in script
