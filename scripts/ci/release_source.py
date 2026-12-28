"""Admit only the reviewed stable release head from a signed dev cut and exact backports."""
from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from release_tracks import TrackError, Tracks

SHA = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2,}")
QUERY = """query($owner: String!, $name: String!, $oid: GitObjectID!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    object(oid: $oid) {
      __typename oid
      ... on Commit { signature { wasSignedByGitHub isValid state verifiedAt } }
    }
  }
}"""


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise TrackError(f"release source: {reason}")


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate field")
    return result


def _fields(value: object, keys: str) -> None:
    _require(isinstance(value, dict) and set(value) == set(keys.split()), "unexpected or missing fields")


def _sha(value: object) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise TrackError("release source: expected a full commit SHA")
    return value


def _evidence(*ids: int) -> None:
    _require(all(type(item) is int and item > 0 for item in ids), "missing review or check reference")


def _timestamp(value: str) -> None:
    _require(isinstance(value, str) and value.endswith("Z"), "expected a UTC timestamp")
    datetime.fromisoformat(value)


def _signature(value: dict) -> None:
    _fields(value, "wasSignedByGitHub isValid state verifiedAt")
    _require(value["wasSignedByGitHub"] is True and value["isValid"] is True and value["state"] == "VALID",
             "cut must have a valid GitHub signature")
    if value["verifiedAt"] is not None:
        _timestamp(value["verifiedAt"])


def _check_signature(repo: str, cut: str, expected: dict) -> None:
    _signature(expected)
    token = os.environ.get("RELEASE_SOURCE_TOKEN", os.environ.get("GH_TOKEN", ""))
    _require(bool(token), "missing read identity")
    owner, name = repo.split("/")
    env = {key: os.environ[key] for key in ("PATH", "HOME", "HTTPS_PROXY", "NO_PROXY") if key in os.environ}
    reply = subprocess.run(
        ["gh", "api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"oid={cut}"],
        env={**env, "GH_TOKEN": token}, timeout=30, capture_output=True, check=True,
    )
    data = json.loads(reply.stdout, object_pairs_hook=_unique)
    _require("errors" not in data, "incomplete signature response")
    repository = data["data"]["repository"]
    obj = repository["object"]
    _require(repository["nameWithOwner"] == repo and obj["__typename"] == "Commit" and obj["oid"] == cut,
             "signature response belongs to a different commit")
    _signature(obj["signature"])
    _require(obj["signature"] == expected, "signature differs from review")
    print(f"GitHub signed cut {cut} verified at {datetime.now(UTC).isoformat()}")


def _record(tracks: Tracks, tag: str, witnesses: tuple[str, ...]) -> dict:
    path = f".github/release-candidates/{tag}.json"
    blobs = {tracks.git("rev-parse", f"{_sha(dev)}:{path}") for dev in witnesses}
    _require(len(blobs) == 1, "original and current workflow records differ")
    blob = blobs.pop()
    _require(tracks.git("cat-file", "-t", blob) == "blob", "expected a reviewed record")
    print(f"Release review {blob} at dev {' '.join(witnesses)}")
    record = json.loads(tracks.git("cat-file", "blob", blob), object_pairs_hook=_unique)
    _fields(record, "repository tag cut candidate signature checkedAt checksRunId reviewCommentId picks")
    _timestamp(record["checkedAt"])
    _evidence(record["checksRunId"], record["reviewCommentId"])
    return record


def _mainline(tracks: Tracks, cut: str, dev: str) -> set[str]:
    commits = tracks.git("rev-list", "--first-parent", "--reverse", f"{cut}..{dev}").splitlines()
    if cut != dev:
        _require(bool(commits) and tracks.git("rev-parse", f"{commits[0]}^1") == cut,
                 "cut is not on the workflow's dev first-parent chain")
    return set(commits)


def _replay(previous: str, source: str, expected_tree: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index"), "GIT_NO_REPLACE_OBJECTS": "1"}

        def git(*args: str, data: bytes | None = None) -> bytes:
            return subprocess.run(
                ["git", "-c", f"core.hooksPath={os.devnull}", *args], env=env, input=data,
                timeout=60, capture_output=True, check=True,
            ).stdout

        patch = git("diff-tree", "--no-commit-id", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                    "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "-p", f"{source}^1", source)
        _require(bool(patch), "empty source change")
        git("read-tree", previous)
        git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        _require(git("write-tree").decode("ascii").strip() == expected_tree, "backport tree differs from replay")


def _verify_picks(tracks: Tracks, cut: str, candidate: str, picks: list, sources: set[str]) -> None:
    _require(isinstance(picks, list), "expected a list of backports")
    previous = cut
    for pick in picks:
        _fields(pick, "source commit pullRequest approvalCommentId")
        _evidence(pick["pullRequest"], pick["approvalCommentId"])
        source, commit = _sha(pick["source"]), _sha(pick["commit"])
        _require(source in sources, "duplicate or unreviewed dev source")
        sources.remove(source)
        _require(len(tracks.git("show", "-s", "--format=%P", source).split()) in (1, 2), "unsupported source parents")
        _require(tracks.git("rev-parse", f"{commit}^{{commit}}") == commit
                 and tracks.git("show", "-s", "--format=%P", commit) == previous, "nonlinear or missing backport")
        message = tracks.git("show", "-s", "--format=%B", commit)
        trailer = f"(cherry picked from commit {source})"
        _require(message.count("(cherry picked from commit ") == 1 and message.splitlines()[-1] == trailer,
                 "expected one matching cherry-pick -x trailer")
        tree = tracks.git("rev-parse", f"{commit}^{{tree}}")
        _require(tree != tracks.git("rev-parse", f"{previous}^{{tree}}"), "empty backport")
        _replay(previous, source, tree)
        previous = commit
    _require(previous == candidate, "record does not cover the complete release history")


def require_tip(tracks: Tracks, tag: str, sha: str) -> None:
    ref = f"refs/heads/release/{tag}"
    rows = tracks.network("ls-remote", "--refs", "origin", ref).splitlines()
    _require(rows == [f"{sha}\t{ref}"], "candidate must be the exact remote release branch head")


def require_release_source(tracks: Tracks, tag: str, sha: str, dev: str, *, stage: str | None = None,
                           stable: str | None = None) -> None:
    """Always require a record for this exception, even when cut and head coincide."""
    try:
        _require(bool(TAG.fullmatch(tag)), "invalid stable tag")
        _require(os.environ.get("GITHUB_REF") == "refs/heads/dev"
                 and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "expected a dev dispatch")
        repo = os.environ["GITHUB_REPOSITORY"]
        witnesses = (dev,) if stage is None else (stage, dev)
        record = _record(tracks, tag, witnesses)
        cut = _sha(record["cut"])
        _require(record["repository"] == repo and record["tag"] == tag and record["candidate"] == _sha(sha),
                 "record identity mismatch")
        _require(tracks.git("show", f"{sha}:VERSION") == tag[1:] == tracks.git("show", f"{cut}:VERSION"),
                 "release VERSION differs from tag")
        require_tip(tracks, tag, sha)
        sources = set.intersection(*(_mainline(tracks, cut, witness) for witness in witnesses))
        current = tracks.tag("stable")[1] if stable is None else stable
        if current == sha:
            _require(tracks.tag(tag)[1] == sha, "stable recovery requires the immutable version tag")
        else:
            _require(bool(current) and tracks.ancestor(current, cut), "stable must be an ancestor of the cut")
        _check_signature(repo, cut, record["signature"])
        _verify_picks(tracks, cut, sha, record["picks"], sources)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise TrackError("release source: cannot verify the reviewed candidate") from exc
