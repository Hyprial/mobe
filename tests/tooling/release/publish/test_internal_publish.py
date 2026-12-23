"""The daily internal wheel publication, ``scripts/ci/internal_publish.py``.

The orchestrator runs against stand-ins: ``gh`` is a recorder answering from a
scripted list of runs, the public R2 manifest comes from a dictionary, and the
track is read by the real ``git ls-remote`` on an isolated local-only bare
remote. Nothing here reaches a production remote, a credential or the public
network.

Policy (owner 2026-12-07, KP-256 step 2): publish at most once a day, from the
last internal SHA of the day. A stage that outlives the track is restaged on the
newer track, at most three stages per run. The track is never moved back, the
mover is never stopped and ``require_current_track`` is never bypassed: it stays
in ``publish_wheels.py`` and in wheel-release's publish job, untouched.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import zipfile

import pytest

from tests.tooling.release.track.test_release_tracks import SCRIPTS, move, remote
from tests.tooling.release.track.test_release_tracks import repo as repo

PUBLIC_BASE = "https://dl.invalid"
REPO = "owner/mobe"
VERSION = "0.5.5.5"
PLATFORMS = (
    "macosx_13_0_arm64",
    "macosx_13_0_x86_64",
    "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "win_amd64",
)
TOKEN = "stand-in-not-a-secret"
CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV_SHA = "1db35dd8eee11c5894872e0b383ae6c406cf738d"
WORKFLOW = SCRIPTS.parents[1] / ".github/workflows/internal-publish.yml"


def manifest_bytes(sha: str, *, seventh: str | None = None) -> bytes:
    """The five-line SHA256SUMS a stage of ``sha`` records, one wheel per platform."""

    return "".join(
        f"{hashlib.sha256(f'{sha}:{platform}'.encode()).hexdigest()}  "
        f"mobe-{VERSION}+g{seventh or sha[:7]}-cp312-abi3-{platform}.whl\n"
        for platform in PLATFORMS
    ).encode("ascii")


def wheel_run(run_id: int, sha: str, *, dry: bool, conclusion: str = "success", attempt: int = 1) -> dict:
    """A run record shaped like ``gh api repos/<repo>/actions/runs/<id>`` returns."""

    return {
        "id": run_id,
        "path": ".github/workflows/wheel-release.yml",
        "head_branch": "dev",
        "head_sha": "d" * 40,
        "event": "workflow_dispatch",
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": conclusion,
        "run_attempt": attempt,
        "display_title": f"wheel-release internal {sha} dry_run={str(dry).lower()}",
    }


class GitHub:
    """The ``gh`` seam: every call is recorded, answers come from a script of runs.

    A dispatched run is created by ``dispatch`` and concludes as ``conclusions``
    says (success unless a test says otherwise). ``on_dispatch`` runs once the
    run exists and may move the track or edit the run, which is how a racing
    mover is simulated.
    """

    def __init__(self, runs=()):
        self.runs: dict[int, dict] = {run["id"]: dict(run) for run in runs}
        self.dispatches: list[dict] = []
        self.downloads: list[int] = []
        self.manifests: dict[int, bytes] = {}
        self.next_id = 500
        self.conclusions: dict[str, str] = {"stage": "success", "publish": "success"}
        self.on_dispatch = None
        self.calls: list[list[str]] = []
        self.extra_artifacts: list[dict] = []
        self.artifact_edits: dict = {}

    def dispatch(self, workflow: str, fields: dict) -> int:
        self.dispatches.append({"workflow": workflow, **fields})
        self.next_id += 1
        kind = "stage" if fields["inputs[dry_run]"] == "true" else "publish"
        sha = fields["inputs[sha]"]
        run = wheel_run(self.next_id, sha, dry=kind == "stage", conclusion=self.conclusions[kind])
        self.runs[run["id"]] = run
        if kind == "stage":
            self.manifests[run["id"]] = manifest_bytes(sha)
        created = run["id"]
        self.dispatches[-1]["run_id"] = created
        if self.on_dispatch is not None:
            self.on_dispatch(kind, created)
        return created


@pytest.fixture
def hub(repo, monkeypatch, tmp_path):
    """The real module with gh, the manifest, sleep and the public base replaced.

    Returns ``(module, github, repo, files, state)``. ``files`` holds the two
    paths the orchestrator may write (``GITHUB_STEP_SUMMARY``, ``GITHUB_OUTPUT``);
    ``state["manifest"]`` is what the public R2 manifest answers.
    """

    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(repo[0])
    import internal_publish as module

    github = GitHub()
    files = {"summary": tmp_path / "summary.md", "output": tmp_path / "output.txt"}
    state = {"manifest": manifest_bytes(repo[2][2])}

    for key, value in {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_STEP_SUMMARY": str(files["summary"]),
        "GITHUB_OUTPUT": str(files["output"]),
        "GH_TOKEN": TOKEN,
    }.items():
        monkeypatch.setenv(key, value)

    def endpoint_of(argv: list[str]) -> str:
        """The one ``repos/…`` argument of a ``gh api`` call; the script passes flags and it."""

        return next(arg for arg in argv if arg.startswith("repos/"))

    def gh(*argv: str) -> str:
        """Answer the text ``gh api`` shapes by endpoint content, never by position."""

        argv = list(argv)
        github.calls.append(argv)
        endpoint = endpoint_of(argv)
        if "/dispatches" in endpoint:
            fields = dict(arg.split("=", 1) for arg in argv if arg.startswith(("ref=", "inputs[")))
            assert "-F" in argv and argv[argv.index("-F") + 1] == "return_run_details=true"
            workflow = endpoint.split("/workflows/")[1].split("/")[0]
            return json.dumps({"workflow_run_id": github.dispatch(workflow, fields)})
        if endpoint.endswith("/artifacts"):
            run_id = int(endpoint.split("/runs/")[1].split("/")[0])
            run = github.runs[run_id]
            if "dry_run=true" in run["display_title"]:
                sha = run["display_title"].split()[2]
                artifact = {"id": 900 + run_id, "name": f"mobe-wheels-internal-{sha}-{run['run_attempt']}",
                            "expired": False, **github.artifact_edits}
                return json.dumps({"artifacts": [*github.extra_artifacts, artifact]})
            return json.dumps({"artifacts": [{"id": 950 + run_id, "name": "wheel-part-linux-amd64", "expired": False}]})
        if endpoint.startswith(f"repos/{REPO}/actions/runs/"):
            return json.dumps(github.runs[int(endpoint.rsplit("/", 1)[-1])])
        raise AssertionError(f"unexpected gh call: {argv}")

    def gh_bytes(*argv: str) -> bytes:
        argv = list(argv)
        github.calls.append(argv)
        assert endpoint_of(argv).endswith("/zip"), argv
        artifact_id = int(endpoint_of(argv).split("/artifacts/")[1].split("/")[0])
        github.downloads.append(artifact_id)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("SHA256SUMS", github.manifests[artifact_id - 900])
        return buffer.getvalue()

    def public(url: str) -> bytes:
        v2 = f"{PUBLIC_BASE}/wheel/internal/SHA256SUMS.v2"
        legacy = f"{PUBLIC_BASE}/wheel/internal/SHA256SUMS"
        assert url in (v2, legacy), url
        target = state["manifest"] if url == v2 else state.get("legacy", FileNotFoundError(legacy))
        if isinstance(target, Exception):
            raise target
        return target

    monkeypatch.setattr(module, "gh", gh)
    monkeypatch.setattr(module, "gh_bytes", gh_bytes)
    monkeypatch.setattr(module, "public_manifest", public)
    monkeypatch.setattr(module, "sleep", lambda seconds: None)
    monkeypatch.setattr(module, "PUBLIC_BASE", PUBLIC_BASE)
    monkeypatch.setattr(
        module.Tracks, "move",
        lambda *args, **kwargs: pytest.fail("the daily publication must never write a track tag"),
    )
    return module, github, repo, files, state


def unpublished(hub):
    """Make the public manifest answer 404 so the orchestrator has work to do."""

    hub[4]["manifest"] = FileNotFoundError()
    return hub


def stages(github) -> list[dict]:
    return [call for call in github.dispatches if call["inputs[dry_run]"] == "true"]


def publishes(github) -> list[dict]:
    return [call for call in github.dispatches if call["inputs[dry_run]"] == "false"]




def test_already_published_prints_no_publish_and_dispatches_nothing(hub, capsys):
    module, github, repo, files, _state = hub
    assert module.main() == 0
    sha = repo[2][2]
    assert capsys.readouterr().out.splitlines() == [f"NO-PUBLISH: internal wheels already at {sha}"]
    assert github.calls == []
    assert not files["output"].exists()




def test_happy_path_stages_then_publishes_with_each_staged_input(hub):
    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]
    assert module.main() == 0
    stage, = stages(github)
    publish, = publishes(github)
    stage_run, publish_run = stage.pop("run_id"), publish.pop("run_id")
    assert stage_run != publish_run
    assert stage == {"workflow": "wheel-release.yml", "ref": "dev", "inputs[track]": "internal",
                     "inputs[sha]": sha, "inputs[dry_run]": "true"}
    artifact_id = 900 + stage_run
    assert publish == {"workflow": "wheel-release.yml", "ref": "dev", "inputs[track]": "internal",
                       "inputs[sha]": sha, "inputs[dry_run]": "false",
                       "inputs[staged_run_id]": str(stage_run), "inputs[staged_run_attempt]": "1",
                       "inputs[staged_artifact_id]": str(artifact_id),
                       "inputs[staged_manifest_sha256]": hashlib.sha256(manifest_bytes(sha)).hexdigest()}
    assert github.downloads == [artifact_id]
    assert files["output"].read_text() == f"published={sha}\n"
    summary = files["summary"].read_text()
    for expected in (sha, str(stage_run), str(publish_run), str(artifact_id),
                     hashlib.sha256(manifest_bytes(sha)).hexdigest()):
        assert expected in summary, expected


def test_the_manifest_digest_is_taken_from_the_downloaded_file_bytes(hub):
    """The digest is of the ZIP member's bytes, never of captured shell text.

    A manifest whose last line has no trailing newline would change under
    ``$(...)`` capture, so the digest pinned here has to equal the digest of
    the exact bytes in the archive.
    """

    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]
    body = manifest_bytes(sha).rstrip(b"\n")
    github.on_dispatch = lambda kind, run_id: github.manifests.__setitem__(run_id, body) if kind == "stage" else None
    assert module.main() == 0
    publish, = publishes(github)
    assert publish["inputs[staged_manifest_sha256]"] == hashlib.sha256(body).hexdigest()
    assert publish["inputs[staged_manifest_sha256]"] != hashlib.sha256(body + b"\n").hexdigest()
    assert github.downloads == [1401]


def test_the_token_is_never_passed_to_gh_or_printed(hub, capsys):
    module, github, repo, files, _state = unpublished(hub)
    assert module.main() == 0
    assert github.calls
    for call in github.calls:
        assert TOKEN not in call
    assert TOKEN not in capsys.readouterr().out
    assert TOKEN not in files["summary"].read_text()
    assert TOKEN not in files["output"].read_text()




def advance_internal(repo):
    """Commit one more change on dev, push, and move internal to it; return the new SHA.

    The new content carries the number of commits so far: a second call with
    the same content has nothing to commit, and git refuses it.
    """

    work, git, _ = repo
    number = int(git("rev-list", "--count", "HEAD"))
    (work / "VERSION").write_text(f"0.6.{number}\n")
    git("add", "VERSION")
    git("commit", "-qm", f"dev {number}")
    git("push", "-q", "origin", "HEAD:refs/heads/dev")
    tip = git("rev-parse", "HEAD")
    move(repo, "internal", tip)
    return tip


def retreat_internal(repo):
    move(repo, "internal", repo[2][1])


def fork_internal(repo):
    """Move internal onto a commit that forks from the first dev commit; return that SHA."""

    work, git, commits = repo
    branch = git("branch", "--show-current")
    git("checkout", "-q", "-b", "side", commits[0])
    (work / "SIDE").write_text("side\n")
    git("add", "SIDE")
    git("commit", "-qm", "side")
    side = git("rev-parse", "HEAD")
    git("checkout", "-q", branch)
    move(repo, "internal", side)
    return side


def test_a_track_that_advanced_during_stage_is_restaged_on_the_new_sha(hub):
    module, github, repo, files, _state = unpublished(hub)
    old = repo[2][2]
    seen = []

    def mover(kind, run_id):
        if kind == "stage" and not seen:
            seen.append(run_id)
            advance_internal(repo)

    github.on_dispatch = mover
    assert module.main() == 0
    new = remote(repo, "internal")
    assert new != old
    first, second = stages(github)
    assert [call["inputs[sha]"] for call in (first, second)] == [old, new]
    publish, = publishes(github)
    assert publish["inputs[sha]"] == new
    assert first["run_id"] != second["run_id"]
    assert publish["inputs[staged_run_id]"] == str(second["run_id"])
    assert publish["inputs[staged_artifact_id]"] == str(900 + second["run_id"])
    assert publish["inputs[staged_manifest_sha256]"] == hashlib.sha256(manifest_bytes(new)).hexdigest()
    assert files["output"].read_text() == f"published={new}\n"


def test_a_stale_publish_whose_track_advanced_is_restaged(hub):
    """The publish run itself went stale: require_current_track aborted it before upload.

    The mover advances once, while the first publish runs. The new SHA is
    staged and published; the failed publish is never retried as it was.
    """

    module, github, repo, files, _state = unpublished(hub)
    old = repo[2][2]
    moved = []

    def mover(kind, run_id):
        if kind == "publish" and not moved:
            github.runs[run_id]["conclusion"] = "failure"
            moved.append(advance_internal(repo))

    github.on_dispatch = mover
    assert module.main() == 0
    new, = moved
    assert remote(repo, "internal") == new and new != old
    first, second = stages(github)
    stale, good = publishes(github)
    assert [call["inputs[sha]"] for call in (first, second)] == [old, new]
    assert [call["inputs[sha]"] for call in (stale, good)] == [old, new]
    assert good["inputs[staged_run_id]"] == str(second["run_id"])
    assert files["output"].read_text() == f"published={new}\n"


def test_more_than_three_stages_fail_and_never_publish(hub, capsys):
    """The mover wins every race in this run: three stages, then a red run for the next day.

    The mover advances once after each stage, the third included. The tag is
    then one step past the last SHA that was staged, and still its descendant:
    it only ever went forward, and the script never wrote it (the fixture
    fails the test on any ``Tracks.move``). Each stage's manifest is read and
    digested before the track is read again, so three downloads, none used.
    """

    module, github, repo, files, _state = unpublished(hub)
    before = remote(repo, "internal")
    moved = []
    github.on_dispatch = lambda kind, run_id: moved.append(advance_internal(repo)) if kind == "stage" else None
    assert module.main() != 0
    assert len(moved) == 3
    staged = stages(github)
    shas = [call["inputs[sha]"] for call in staged]
    assert shas == [before, moved[0], moved[1]] and len(set(shas)) == 3
    assert publishes(github) == []
    assert github.downloads == [900 + call["run_id"] for call in staged]
    assert not files["output"].exists()
    assert remote(repo, "internal") == moved[2]
    assert module.Tracks().ancestor(shas[-1], remote(repo, "internal"))
    assert "giving up until the next day" in capsys.readouterr().err


def test_a_third_stage_that_survives_is_published(hub):
    """Three stages is the bound itself, not one past it: the third one may still publish."""

    module, github, repo, files, _state = unpublished(hub)
    raced = []

    def mover(kind, run_id):
        if kind == "stage" and len(raced) < 2:
            raced.append(run_id)
            advance_internal(repo)

    github.on_dispatch = mover
    assert module.main() == 0
    assert len(stages(github)) == 3
    assert len(publishes(github)) == 1
    assert files["output"].read_text() == f"published={remote(repo, 'internal')}\n"


@pytest.mark.parametrize("how", [retreat_internal, fork_internal])
def test_a_track_that_moved_back_or_forked_fails_instead_of_restaging(hub, how):
    module, github, repo, files, _state = unpublished(hub)
    github.on_dispatch = lambda kind, run_id: how(repo) if kind == "stage" else None
    assert module.main() != 0
    assert len(stages(github)) == 1
    assert publishes(github) == []
    assert not files["output"].exists()




def test_a_failed_stage_never_dispatches_a_publish(hub):
    module, github, repo, files, _state = unpublished(hub)
    github.conclusions["stage"] = "failure"
    assert module.main() != 0
    assert len(stages(github)) == 1
    assert publishes(github) == []
    assert github.downloads == []


def test_a_failed_publish_with_an_unchanged_track_fails(hub, capsys):
    module, github, repo, files, _state = unpublished(hub)
    github.conclusions["publish"] = "failure"
    assert module.main() != 0
    assert len(stages(github)) == len(publishes(github)) == 1
    assert not files["output"].exists()
    assert "unchanged" in capsys.readouterr().err


@pytest.mark.parametrize("how", [retreat_internal, fork_internal])
def test_a_failed_publish_whose_track_moved_back_or_forked_fails(hub, how, capsys):
    """A failed publish is retried only when the tag went forward.

    A tag that moved back or forked while the publish ran is not a race the
    next stage can resolve: the run fails, names the move, and stages nothing
    from the tag's new position.
    """

    module, github, repo, files, _state = unpublished(hub)

    def mover(kind, run_id):
        if kind == "publish":
            github.runs[run_id]["conclusion"] = "failure"
            how(repo)

    github.on_dispatch = mover
    assert module.main() != 0
    assert len(stages(github)) == len(publishes(github)) == 1
    assert not files["output"].exists()
    assert "not ahead of it" in capsys.readouterr().err





def test_the_dispatch_asks_for_and_uses_the_run_id_the_api_returns(hub):
    """``return_run_details=true`` hands back the run id; the orchestrator then verifies that run."""

    module, github, repo, files, _state = unpublished(hub)
    assert module.main() == 0
    dispatches = [call for call in github.calls if any("/dispatches" in arg for arg in call)]
    assert len(dispatches) == 2
    for call in dispatches:
        assert call[:5] == ["--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28",
                            f"repos/{REPO}/actions/workflows/wheel-release.yml/dispatches"]
        flags = [(call[index], call[index + 1]) for index in range(5, len(call), 2)]
        assert len(call) % 2 == 1, "every flag carries exactly one value"
        assert [value for flag, value in flags if flag == "-F"] == ["return_run_details=true"]
        assert all(flag == "-f" for flag, value in flags if value.startswith(("inputs[", "ref=")))
    stage_run = stages(github)[0]["run_id"]
    endpoints = [next(arg for arg in call if arg.startswith("repos/")) for call in github.calls]
    assert endpoints[:3] == [
        f"repos/{REPO}/actions/workflows/wheel-release.yml/dispatches",
        f"repos/{REPO}/actions/runs/{stage_run}",
        f"repos/{REPO}/actions/runs/{stage_run}/artifacts",
    ]
    assert not any("?" in endpoint for endpoint in endpoints), "the run is never searched for by a list call"


def test_an_older_run_of_the_same_sha_is_never_used_for_the_stage(hub):
    """A previous stage of the same SHA exists with other bytes; the API's id wins."""

    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]
    github.runs[7] = wheel_run(7, sha, dry=True)
    github.manifests[7] = manifest_bytes("f" * 40)
    assert module.main() == 0
    assert github.downloads == [1401]
    publish, = publishes(github)
    assert publish["inputs[staged_run_id]"] == "501"
    assert publish["inputs[staged_artifact_id]"] == "1401"
    assert publish["inputs[staged_manifest_sha256]"] == hashlib.sha256(manifest_bytes(sha)).hexdigest()


@pytest.mark.parametrize(
    "field,value",
    [
        ("display_title", f"wheel-release internal {'e' * 40} dry_run=true"),
        ("display_title", f"wheel-release nightly {'a' * 40} dry_run=true"),
        ("display_title", f"wheel-release internal {'a' * 40} dry_run=false"),
        ("event", "push"),
        ("head_branch", "main"),
        ("head_sha", "not-a-commit"),
        ("head_sha", "D" * 40),
        ("head_sha", None),
        ("id", 499),
        ("path", ".github/workflows/release-tag.yml"),
        ("head_repository", {"full_name": "fork/mobe"}),
        ("head_repository", None),
    ],
)
def test_a_run_that_is_not_the_expected_stage_is_refused(hub, field, value):
    """The API's id is trusted only after the run it names is verified, field by field.

    The fields are the ones wheel-release's admit checks on a staged run, so
    that a run this script accepts is one admit will accept too.
    """

    module, github, repo, files, _state = unpublished(hub)

    def swap(kind, run_id):
        if kind == "stage":
            github.runs[run_id][field] = value

    github.on_dispatch = swap
    assert module.main() != 0
    assert github.downloads == []
    assert publishes(github) == []


def test_an_artifact_of_another_attempt_is_not_downloaded(hub):
    """The run is on its second attempt, and only the first attempt's artifact is left.

    Re-running a failed job uploads the artifact again, so bytes of two attempts
    can be alive at once. admit binds the publish to the attempt the run is on
    now; an artifact of an earlier attempt has other bytes or an unknown history.
    """

    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]

    def reattempt(kind, run_id):
        if kind == "stage":
            github.runs[run_id]["run_attempt"] = 2
            github.artifact_edits["name"] = f"mobe-wheels-internal-{sha}-1"
            github.artifact_edits["id"] = 800

    github.on_dispatch = reattempt
    assert module.main() != 0
    assert github.downloads == []
    assert publishes(github) == []


def test_two_artifacts_of_the_staged_name_are_refused(hub):
    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]

    def duplicate(kind, run_id):
        if kind == "stage":
            github.extra_artifacts.append(
                {"id": 800, "name": f"mobe-wheels-internal-{sha}-1", "expired": False})

    github.on_dispatch = duplicate
    assert module.main() != 0
    assert github.downloads == []
    assert publishes(github) == []


def test_an_expired_artifact_is_refused(hub):
    module, github, repo, files, _state = unpublished(hub)

    def expire(kind, run_id):
        if kind == "stage":
            github.artifact_edits["expired"] = True

    github.on_dispatch = expire
    assert module.main() != 0
    assert github.downloads == []
    assert publishes(github) == []




def test_a_stage_that_never_completes_fails_after_bounded_polling(hub):
    """The run stays in progress: the wait is bounded and nothing is published."""

    module, github, repo, files, _state = unpublished(hub)
    reads = []

    def stall(kind, run_id):
        if kind == "stage":
            github.runs[run_id].update(status="in_progress", conclusion=None)

    github.on_dispatch = stall
    original = module.gh

    def counting(*argv):
        endpoint = next((arg for arg in argv if arg.startswith("repos/")), "")
        if endpoint == f"repos/{REPO}/actions/runs/501":
            reads.append(endpoint)
        return original(*argv)

    module.gh = counting
    assert module.main() != 0
    assert len(reads) == module.MAX_POLLS
    assert publishes(github) == []
    assert github.downloads == []




def test_a_public_manifest_that_answers_404_leads_to_a_publication(hub):
    module, github, repo, files, state = hub
    state["manifest"] = FileNotFoundError()
    assert module.main() == 0
    assert len(stages(github)) == len(publishes(github)) == 1


def test_the_published_sha_is_read_from_every_wheel_name(hub, capsys):
    """The five names all carry the same stamp; it is compared with the track's first seven.

    The manifest is one whole generation older than the track, so the wheels
    are not current and the run stages. This is the case that must NOT print
    NO-PUBLISH: the stamp compared is the one in the wheel names, not the tag.
    """

    module, github, repo, files, state = hub
    older = manifest_bytes(repo[2][1], seventh=repo[2][1][:7])
    assert older != state["manifest"]
    assert repo[2][1][:7] != repo[2][2][:7]
    state["manifest"] = older
    assert module.main() == 0
    assert len(stages(github)) == 1
    assert "NO-PUBLISH" not in capsys.readouterr().out


@pytest.mark.parametrize("error", [PermissionError("denied"), TimeoutError("slow"), OSError("reset")])
def test_any_other_manifest_read_error_fails_before_dispatching(hub, error):
    """A manifest that cannot be read is not known to be current, so nothing is published over it.

    The error that surfaces must be the read error itself (``raise ... from``),
    not some other OSError a broken implementation raises on the way down.
    """

    module, github, repo, files, state = hub
    state["manifest"] = error
    with pytest.raises(Exception) as raised:
        module.main()
    assert raised.value is error or raised.value.__cause__ is error or raised.value.__context__ is error
    assert github.calls == []


def test_a_malformed_public_manifest_fails_closed(hub):
    module, github, repo, files, state = hub
    state["manifest"] = b"not a manifest at all\n"
    with pytest.raises(ValueError, match="manifest"):
        module.main()
    assert github.calls == []


def with_stamp(sha: str, stamp: str, *, index: int = 3) -> bytes:
    """``manifest_bytes(sha)`` with the stamp of wheel ``index`` replaced by ``stamp``.

    The replacement is whole: the original seven characters go, whatever the
    length of the new stamp, so nothing is left of the old one to be matched.
    """

    lines = manifest_bytes(sha).splitlines(keepends=True)
    original = f"+g{sha[:7]}-".encode()
    assert lines[index].count(original) == 1
    lines[index] = lines[index].replace(original, f"+g{stamp}-".encode())
    return b"".join(lines)


@pytest.mark.parametrize("fourth", ["bbbbbbb", "ccccccc"])
def test_five_wheel_names_that_disagree_on_the_sha7_fail(hub, fourth, capsys):
    """One wheel of another build: the two stamps are both named in the error."""

    module, github, repo, files, state = hub
    sha = repo[2][2]
    assert fourth != sha[:7]
    state["manifest"] = with_stamp(sha, fourth)
    with pytest.raises(ValueError, match="sha7") as raised:
        module.main()
    assert sha[:7] in str(raised.value) and fourth in str(raised.value)
    assert github.calls == []
    assert "NO-PUBLISH" not in capsys.readouterr().out


@pytest.mark.parametrize("extra", ["0", "00", "00000"])
def test_a_stamp_that_is_not_seven_characters_is_never_cut_to_seven(hub, extra, capsys):
    """The dangerous input: a longer stamp whose first seven ARE the track's seven.

    A parser that cut the stamp to seven characters would read this manifest as
    current and print NO-PUBLISH for wheels that are not the published ones.
    """

    module, github, repo, files, state = hub
    sha = repo[2][2]
    state["manifest"] = with_stamp(sha, sha[:7] + extra)
    assert state["manifest"] != manifest_bytes(sha)
    with pytest.raises(ValueError, match="seven lowercase hexadecimal"):
        module.main()
    assert github.calls == []
    assert "NO-PUBLISH" not in capsys.readouterr().out


@pytest.mark.parametrize("stamp", ["12345", "123456", "1234567A", "ABCDEF0"])
def test_a_stamp_that_is_not_seven_lowercase_hexadecimal_is_refused(hub, stamp):
    """Too short, or seven characters in the wrong case: named in the error, nothing dispatched.

    Uppercase is refused rather than folded: the stamp is compared with the
    first seven of a lowercase commit SHA, and folding would be a second way
    to make two different names read alike.
    """

    module, github, repo, files, state = hub
    assert repo[2][2][:7].lower() != stamp.lower()
    state["manifest"] = with_stamp(repo[2][2], stamp)
    with pytest.raises(ValueError, match="seven lowercase hexadecimal") as raised:
        module.main()
    assert stamp in str(raised.value)
    assert github.calls == []


def test_a_name_that_is_not_a_wheel_at_all_is_refused(hub):
    module, github, repo, files, state = hub
    sha = repo[2][2]
    state["manifest"] = with_stamp(sha, sha[:7]).replace(b"-cp312-abi3-", b"-cp313-abi3-", 1)
    with pytest.raises(ValueError, match="unexpected wheel"):
        module.main()
    assert github.calls == []


@pytest.mark.parametrize("count", [4, 6])
def test_a_public_manifest_without_exactly_five_wheels_fails(hub, count):
    module, github, repo, files, state = hub
    lines = manifest_bytes(repo[2][2]).splitlines(keepends=True)
    state["manifest"] = b"".join(lines[:count]) if count == 4 else b"".join([*lines, lines[0]])
    with pytest.raises(ValueError, match="five"):
        module.main()
    assert github.calls == []


def test_the_manifest_is_read_from_the_public_base_over_https_without_credentials(hub):
    module, github, repo, files, state = hub
    seen = []

    def public(url):
        seen.append(url)
        return manifest_bytes(repo[2][2])

    module.public_manifest = public
    assert module.main() == 0
    assert seen == [f"{PUBLIC_BASE}/wheel/internal/SHA256SUMS.v2"]


def test_split_v2_and_held_windows_legacy_admits_next_internal_release(hub):
    module, github, repo, files, state = hub
    older = repo[2][0]
    state["manifest"] = manifest_bytes(older)
    state["legacy"] = manifest_bytes(older).replace(
        f"mobe-{VERSION}+g{older[:7]}-cp312-abi3-win_amd64.whl".encode(),
        b"mobe-0.5.5.7-cp312-abi3-win_amd64.whl",
    )
    assert module.main() == 0
    assert len(stages(github)) == 1 and len(publishes(github)) == 1
    assert files["output"].read_text(encoding="utf-8") == f"published={repo[2][2]}\n"




@pytest.mark.parametrize("name,value", [
    ("MOBE_RELEASE_TRACK", "stable"), ("TRACK", "nightly"), ("INPUTS_TRACK", "stable"),
    ("WHEEL_RELEASE_TRACK", "stable"), ("MOBE_TRACK", "stable"), ("RELEASE_TRACK", "nightly"),
])
def test_no_environment_variable_can_move_the_publication_off_the_internal_track(hub, monkeypatch, name, value):
    """Owner 2026-12-07: the orchestrator dispatches track=internal and takes no override.

    The job's token may dispatch any track of wheel-release, so the only thing
    standing between this workflow and a stable or nightly publication is the
    script itself. Every dispatch it makes names internal.
    """

    module, github, repo, files, _state = unpublished(hub)
    monkeypatch.setenv(name, value)
    assert module.main() == 0
    assert stages(github) and publishes(github)
    for call in [*stages(github), *publishes(github)]:
        assert call["inputs[track]"] == "internal"


def test_the_script_takes_no_command_line_arguments(hub, monkeypatch, capsys):
    """It reads no argument, so an extra one changes nothing: nothing is written and no
    dispatch names another track. The track is fixed in the source, not parsed."""

    module, github, repo, files, _state = unpublished(hub)
    sha = repo[2][2]
    monkeypatch.setattr("sys.argv", ["internal_publish.py", "--track", "stable", "--sha", "e" * 40])
    assert module.main() == 0
    assert [call["inputs[track]"] for call in [*stages(github), *publishes(github)]] == ["internal"] * 2
    assert {call["inputs[sha]"] for call in github.dispatches} == {sha}
    assert files["output"].read_text() == f"published={sha}\n"


def test_the_source_pins_the_track_and_the_workflow_it_dispatches():
    """The track and the workflow are literals in the source: no argument, no environment variable.

    The job's token may dispatch any track of wheel-release. The one place a
    track can be named is the dispatch, so its name is a literal and nothing
    else in the file names another one.
    """

    text = (SCRIPTS / "internal_publish.py").read_text(encoding="utf-8")
    assert re.search(r'^TRACK = "internal"$', text, re.M)
    assert re.search(r'^WORKFLOW = "wheel-release\.yml"$', text, re.M)
    for track in ("stable", "nightly"):
        assert f'"{track}"' not in text and f"'{track}'" not in text
    assert "argparse" not in text and "sys.argv" not in text
    for other in ("release-tag", "pypi", "env.track", "GITHUB_INPUTS"):
        assert other not in text


def script_tree():
    return ast.parse((SCRIPTS / "internal_publish.py").read_text(encoding="utf-8"))


def workflow():
    import yaml

    path = WORKFLOW
    assert path.is_file(), "internal-publish.yml is missing"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_the_script_dispatches_and_reads_but_never_publishes_by_itself():
    """Its imports are git reads, one public read and gh: nothing that can upload or write.

    What writes R2 and the Release stays wheel-release's publish job. A later
    edit that imports a publisher here would move that write behind a timer.
    """

    imported = set()
    for node in ast.walk(script_tree()):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {
        "__future__", "hashlib", "io", "json", "os", "pathlib", "re", "subprocess", "sys",
        "tempfile", "time", "zipfile", "release_tracks", "r2_upload",
    }


def test_the_script_starts_only_gh_and_no_git_command_of_its_own():
    """The one program it starts is ``gh api``; every git read goes through release-tracks.

    release-tracks reads with ls-remote and fetch and writes only in
    ``Tracks.move``, which the fixture fails on: no path from this script can
    write a tag.
    """

    started = [
        node for node in ast.walk(script_tree())
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "check_output"
    ]
    assert len(started) == 2
    for call in started:
        argv = call.args[0]
        assert isinstance(argv, ast.List)
        assert [item.value for item in argv.elts[:2]] == ["gh", "api"]
        assert len(argv.elts) == 3 and isinstance(argv.elts[2], ast.Starred)
        assert not call.args[1:], "everything after the argument list is a keyword"
    attributes = {
        node.func.attr for node in ast.walk(script_tree())
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not {"run", "Popen", "system", "move"} & attributes
    words = {
        node.value for node in ast.walk(script_tree())
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert not {"push", "update-ref"} & words





def test_the_workflow_is_triggered_by_hand_only():
    """track-release.yml owns the daily internal publication since 2026-12-21."""

    flow = workflow()
    assert set(flow[True]) == {"workflow_dispatch"}
    assert flow[True]["workflow_dispatch"] in (None, {})


def test_the_job_runs_only_on_dev_and_holds_the_least_token_that_can_dispatch():
    from tests.support.ci_download.gate_scope_policy import job_permission_offenders

    flow = workflow()
    assert list(flow["jobs"]) == ["publish"]
    job = flow["jobs"]["publish"]
    assert job["if"] == "github.ref == 'refs/heads/dev'"
    assert flow["permissions"] == {"contents": "read"}
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert job_permission_offenders(flow, "internal-publish.yml") == []


def test_one_publication_runs_at_a_time_and_is_never_cancelled():
    flow = workflow()
    assert flow["concurrency"] == {"group": "internal-publish", "cancel-in-progress": False, "queue": "max"}


def test_the_actions_are_pinned_and_the_script_gets_its_inputs_by_env():
    flow = workflow()
    steps = flow["jobs"]["publish"]["steps"]
    used = [step["uses"] for step in steps if "uses" in step]
    assert used == [
        f"actions/checkout@{CHECKOUT_SHA}",
        f"astral-sh/setup-uv@{SETUP_UV_SHA}",
    ]
    checkout = next(step for step in steps if "checkout" in step.get("uses", ""))
    setup = next(step for step in steps if "setup-uv" in step.get("uses", ""))
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert setup["with"] == {"version": "0.11.7"}
    assert all(len(step["uses"].rsplit("@", 1)[1]) == 40 for step in steps if "uses" in step)
    run_steps = [step for step in steps if "run" in step]
    assert len(run_steps) == 1
    script = run_steps[0]["run"]
    assert "${{" not in script
    assert "internal_publish.py" in script
    assert run_steps[0]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert set(run_steps[0]["env"]) == {"GH_TOKEN"}


def test_the_checkout_carries_the_history_the_ancestry_check_needs():
    """An advanced tag is told from a forked one by merge-base on both commits.

    A depth-1 checkout has no history to answer that, so the workflow takes the
    full history exactly as internal-track.yml does for the same reason.
    """

    checkout = next(step for step in workflow()["jobs"]["publish"]["steps"] if "checkout" in step.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0
    assert "persist-credentials" in checkout["with"] and checkout["with"]["persist-credentials"] is False
    assert "persist-credentials" not in workflow().get("env", {})


def test_the_workflow_reads_no_secret():
    path = WORKFLOW
    text = path.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "create-github-app-token" not in text
    assert "R2_" not in text


def test_the_job_timeout_is_the_platform_maximum_and_outlast_one_bounded_wait():
    """wheel-release caps a stage at 8+90+15 minutes and a publish at 8+45.

    One job cannot run longer than 360 minutes, so three capped rounds (498)
    cannot fit and no honest timeout "covers" them. What must hold: the job
    outlasts two complete waits of the script (MAX_POLLS x POLL_SECONDS), so a
    restaged stage and its publish are both reported by the script and not
    killed, and the job takes the platform maximum.
    """

    text = (SCRIPTS / "internal_publish.py").read_text(encoding="utf-8")
    polls = int(re.search(r"^MAX_POLLS = (\d+)$", text, re.M).group(1))
    seconds = int(re.search(r"^POLL_SECONDS = (\d+)$", text, re.M).group(1))
    wait_minutes = polls * seconds / 60
    job = workflow()["jobs"]["publish"]
    assert job["timeout-minutes"] == 360
    assert 8 + 90 + 15 <= wait_minutes, "one capped stage must finish inside one wait"
    assert wait_minutes * 2 < job["timeout-minutes"], "one restaged stage and its publish must fit"
