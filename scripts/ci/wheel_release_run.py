"""Validate candidate selection, staged workflow provenance and native wheel digests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[2]
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
POSITIVE_ID = re.compile(r"[1-9][0-9]*")
TRACKS = {"stable", "nightly", "internal"}


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def require_source(track: str, sha: str, *, stage: str | None = None) -> None:
    dev = os.environ["GITHUB_SHA"]
    if stage is not None:
        git("merge-base", "--is-ancestor", stage, dev)
    try:
        git("merge-base", "--is-ancestor", sha, stage if stage is not None else dev)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1 or track != "stable":
            raise
        from release_source import require_release_source
        from release_tracks import Tracks

        tag = "v" + git("show", f"{sha}:VERSION")
        require_release_source(Tracks(), tag, sha, dev, stage=stage)


def staged_attempt(run: dict, run_id: int, repo: str, track: str, sha: str) -> int:
    expected = {
        "id": run_id,
        "path": ".github/workflows/wheel-release.yml",
        "head_branch": "dev",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "display_title": f"wheel-release {track} {sha} dry_run=true",
    }
    for key, value in expected.items():
        if run.get(key) != value:
            raise ValueError(f"staged run {run_id} has unexpected {key}")
    if (run.get("head_repository") or {}).get("full_name") != repo:
        raise ValueError("staged run belongs to another repository")
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("missing staged attempt")
    if not SHA.fullmatch(str(run.get("head_sha"))):
        raise ValueError("invalid staged workflow commit")
    return attempt


def staged_artifact(track: str, sha: str, run_id: str, attempt: str, digest: str, artifact_id: str) -> int:
    if not POSITIVE_ID.fullmatch(run_id) or not POSITIVE_ID.fullmatch(attempt) or not DIGEST.fullmatch(digest):
        raise ValueError("expected staged_run_id, staged_run_attempt and a lowercase staged_manifest_sha256")
    repo = os.environ["GITHUB_REPOSITORY"]
    endpoint = f"repos/{repo}/actions/runs/{run_id}"
    run = json.loads(subprocess.check_output(["gh", "api", endpoint]))
    if staged_attempt(run, int(run_id), repo, track, sha) != int(attempt):
        raise ValueError(f"staged run {run_id} has unexpected run_attempt")
    require_source(track, sha, stage=run["head_sha"])
    name = f"mobe-wheels-{track}-{sha}-{attempt}"
    response = subprocess.check_output([
        "gh", "api", f"{endpoint}/artifacts", "--method", "GET", "-f", f"name={name}",
    ])
    matches = [row for row in json.loads(response)["artifacts"] if row["name"] == name]
    if len(matches) != 1 or matches[0]["expired"] is not False:
        raise ValueError(f"expected one unexpired staged artifact named {name}")
    selected = matches[0]["id"]
    if type(selected) is not int or selected < 1 or (artifact_id and str(selected) != artifact_id):
        raise ValueError("staged artifact ID differs from the release binding")
    return selected


def admit(*, rehearsal_tag: str | None = None) -> None:
    dry = os.environ["DRY_RUN"] == "true"
    if rehearsal_tag is not None and not dry:
        raise ValueError("the PyPI candidate target requires dry_run=true")
    sha = os.environ["SOURCE_SHA"]
    track = os.environ["MOBE_RELEASE_TRACK"]
    if not SHA.fullmatch(sha) or track not in TRACKS:
        raise ValueError("expected a full candidate commit and a supported track")
    if git("rev-parse", f"{sha}^{{commit}}") != sha:
        raise ValueError("candidate must identify a commit")
    require_source(track, sha)
    base = git("show", f"{sha}:VERSION")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", base):
        raise ValueError("invalid candidate VERSION")
    version = base if track == "stable" else f"{base}+g{sha[:7]}"
    binding = tuple(os.environ.get(key, "") for key in (
        "STAGED_RUN_ID", "STAGED_RUN_ATTEMPT", "STAGED_MANIFEST_SHA256", "STAGED_ARTIFACT_ID",
    ))
    if rehearsal_tag is not None:
        if track != "stable" or rehearsal_tag != f"v{base}":
            raise ValueError("the candidate tag must match the committed stable VERSION")
    elif dry and any(binding):
        raise ValueError("wheel build dry runs take no staged artifact inputs")
    if os.environ.get("RELEASE_MANIFEST") and (dry or rehearsal_tag is not None or track == "stable"):
        raise ValueError("release_manifest binds only an internal or nightly publication")
    outputs = [f"version={version}", f"base_version={base}"]
    if rehearsal_tag is not None or not dry:
        outputs.append(f"artifact_id={staged_artifact(track, sha, *binding)}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as target:
        print(*outputs, sep="\n", file=target)


def manifest(directory: Path, create: bool, *, expected_digest: str | None = None) -> None:
    sha = os.environ["SOURCE_SHA"]
    version = os.environ["MOBE_TAILCAT_WHEEL_VERSION"]
    verifier = runpy.run_path(str(ROOT / "scripts/ci/verify_tailcat_wheels.py"))
    native = runpy.run_path(str(ROOT / "src/mobe/cli/packaging/native_engine.py"))
    entries = []
    for target, (platform, tailcat, *_rest) in verifier["TARGETS"].items():
        name = f"mobe-{version}-cp312-abi3-{platform}.whl"
        path = directory / name
        with zipfile.ZipFile(path) as archive:
            release = json.loads(archive.read("mobe/_gui/release.json"))
            if release.get("sourceCommit") != sha:
                raise ValueError(f"{name}: sourceCommit differs from candidate")
            if target.startswith("linux/"):
                for member in ("mobe/_core/actors.abi3.so", tailcat):
                    needed, floor = native["elf_dependencies"](archive.read(member))
                    if any(lib.startswith("libpython") for lib in needed):
                        raise ValueError(f"{member} links libpython")
                    native["platform_tag_for_floor"](platform, floor, environ={})
                    print(f"{name}: {member}: GLIBC {floor}, NEEDED {needed}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        entries.append((name, digest))
    sums = directory / "SHA256SUMS"
    allowed = {name for name, _ in entries}
    if not create:
        allowed.add(sums.name)
    if {p.name for p in directory.iterdir()} != allowed:
        raise ValueError("wheel directory contains unexpected files")
    expected = "".join(f"{digest}  {name}\n" for name, digest in sorted(entries)).encode("ascii")
    if create:
        sums.write_bytes(expected)
    elif sums.read_bytes() != expected:
        raise ValueError("staged SHA256SUMS differs from wheel bytes")
    elif expected_digest is not None and hashlib.sha256(expected).hexdigest() != expected_digest:
        raise ValueError("staged manifest SHA-256 differs from the release binding")


if __name__ == "__main__":
    if sys.argv[1:] == ["admit"]:
        admit()
    elif sys.argv[1:] == ["admit-candidate"]:
        admit(rehearsal_tag=os.environ["TAG"])
    elif len(sys.argv) == 3 and sys.argv[1] in ("make-manifest", "check-bound-manifest"):
        create = sys.argv[1] == "make-manifest"
        manifest(Path(sys.argv[2]), create, expected_digest=None if create else os.environ["STAGED_MANIFEST_SHA256"])
    else:
        raise SystemExit("usage: wheel_release_run.py {admit,admit-candidate} | {make-manifest,check-bound-manifest} DIR")
