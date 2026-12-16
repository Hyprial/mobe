"""The nightly promoter, ``scripts/ci/nightly_promote.py``.

Behaviour runs against stand-ins: ``gh`` is a recorder answering evidence
listings and dispatched runs, the public manifest comes from a dictionary,
and the track lives on the isolated local-only bare remote of
``test_release_tracks.py``.  Nothing reaches a production remote, a
credential or the public network.

Policy (plan Gap 1, D4-D8/D13): four evidence items must PASS before nightly
moves — nightly-full on the candidate, the latest covering dev-push verdict,
E2E-004 and the macOS isolated E2E on the exact candidate.  The only write
is one ``Tracks.nightly(candidate)``; publication dispatches the unchanged
wheel-release twice at the read-back nightly SHA, never at the candidate.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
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
E2E = ("e2e-lark-credentialed.yml", "e2e-macos-isolated.yml")


def manifest_bytes(sha: str) -> bytes:
    return "".join(
        f"{hashlib.sha256(f'{sha}:{platform}'.encode()).hexdigest()}  "
        f"mobe-{VERSION}+g{sha[:7]}-cp312-abi3-{platform}.whl\n"
        for platform in PLATFORMS
    ).encode("ascii")


def wheel_run(run_id: int, sha: str, *, dry: bool, conclusion: str = "success") -> dict:
    return {
        "id": run_id,
        "path": ".github/workflows/wheel-release.yml",
        "head_branch": "dev",
        "head_sha": "d" * 40,
        "event": "workflow_dispatch",
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": conclusion,
        "run_attempt": 1,
        "display_title": f"wheel-release nightly {sha} dry_run={str(dry).lower()}",
    }


def evidence_run(run_id: int, workflow: str, sha: str, *, event: str, title: str = "",
                 conclusion: str = "success", branch: str = "dev", status: str = "completed",
                 repository: str = REPO) -> dict:
    return {
        "id": run_id,
        "path": f".github/workflows/{workflow}",
        "head_branch": branch,
        "head_sha": sha,
        "event": event,
        "head_repository": {"full_name": repository},
        "status": status,
        "conclusion": conclusion,
        "display_title": title,
        "run_attempt": 1,
    }


def good_evidence(candidate: str, gate_head: str) -> dict[str, list[dict]]:
    return {
        "nightly-full.yml": [evidence_run(101, "nightly-full.yml", candidate, event="schedule")],
        "gate.yml": [evidence_run(102, "gate.yml", gate_head, event="push")],
        E2E[0]: [evidence_run(103, E2E[0], candidate, event="workflow_dispatch",
                              title=f"E2E Lark credentialed {candidate}")],
        E2E[1]: [evidence_run(104, E2E[1], candidate, event="workflow_dispatch",
                              title=f"E2E macOS isolated {candidate}")],
    }


class GitHub:
    def __init__(self):
        self.runs: dict[int, dict] = {}
        self.listings: dict[str, list[dict]] = {}
        self.dispatches: list[dict] = []
        self.downloads: list[int] = []
        self.manifests: dict[int, bytes] = {}
        self.next_id = 500
        self.conclusions: dict[str, str] = {"stage": "success", "publish": "success"}
        self.on_dispatch = None
        self.calls: list[list[str]] = []

    def dispatch(self, fields: dict) -> int:
        self.dispatches.append(dict(fields))
        self.next_id += 1
        kind = "stage" if fields["inputs[dry_run]"] == "true" else "publish"
        sha = fields["inputs[sha]"]
        run = wheel_run(self.next_id, sha, dry=kind == "stage", conclusion=self.conclusions[kind])
        self.runs[run["id"]] = run
        if kind == "stage":
            self.manifests[run["id"]] = manifest_bytes(sha)
        self.dispatches[-1]["run_id"] = run["id"]
        if self.on_dispatch is not None:
            self.on_dispatch(kind, run["id"])
        return run["id"]


@pytest.fixture
def hub(repo, monkeypatch, tmp_path):
    """The real module with gh, the manifest and sleep replaced.

    ``(module, github, repo, files, state)``: ``state['manifest']`` is the
    public nightly SHA256SUMS answer.  Any track write fails the test unless
    it is the one nightly move of the promote tests.
    """

    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(repo[0])
    import internal_publish as base
    import nightly_promote as module

    github = GitHub()
    files = {"summary": tmp_path / "summary.md", "output": tmp_path / "output.txt"}
    state = {"manifest": FileNotFoundError()}
    for key, value in {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_STEP_SUMMARY": str(files["summary"]),
        "GITHUB_OUTPUT": str(files["output"]),
        "GH_TOKEN": TOKEN,
    }.items():
        monkeypatch.setenv(key, value)

    def endpoint_of(argv: list[str]) -> str:
        return next(arg for arg in argv if arg.startswith("repos/"))

    def gh(*argv: str) -> str:
        argv = list(argv)
        github.calls.append(argv)
        endpoint = endpoint_of(argv)
        if "/dispatches" in endpoint:
            assert endpoint.endswith("wheel-release.yml/dispatches"), endpoint
            fields = dict(arg.split("=", 1) for arg in argv if arg.startswith(("ref=", "inputs[")))
            assert "-F" in argv and argv[argv.index("-F") + 1] == "return_run_details=true"
            return json.dumps({"workflow_run_id": github.dispatch(fields)})
        if endpoint.endswith("/jobs"):
            return json.dumps({"total_count": 1, "jobs": [{"conclusion": "failure"}]})
        if endpoint.endswith("/artifacts"):
            run_id = int(endpoint.split("/runs/")[1].split("/")[0])
            run = github.runs[run_id]
            sha = run["display_title"].split()[2]
            artifact = {"id": 900 + run_id, "expired": False,
                        "name": f"mobe-wheels-nightly-{sha}-{run['run_attempt']}"}
            return json.dumps({"artifacts": [artifact]})
        if endpoint.endswith("/runs"):
            workflow = endpoint.split("/workflows/")[1].split("/")[0]
            return json.dumps({"workflow_runs": github.listings.get(workflow, [])})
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
        assert url == f"{PUBLIC_BASE}/wheel/nightly/SHA256SUMS", url
        if isinstance(state["manifest"], Exception):
            raise state["manifest"]
        return state["manifest"]

    for mod in (base, module):
        monkeypatch.setattr(mod, "gh", gh)
        monkeypatch.setattr(mod, "public_manifest", public)
    monkeypatch.setattr(base, "gh_bytes", gh_bytes)
    monkeypatch.setattr(base, "sleep", lambda seconds: None)
    monkeypatch.setattr(module, "PUBLIC_BASE", PUBLIC_BASE)

    original_move = module.Tracks.move

    def guarded_move(self, tag, intended, previous):
        if tag != "nightly" or not getattr(self, "_allow_nightly_move", False):
            pytest.fail(f"unexpected track write: {tag} -> {intended}")
        return original_move(self, tag, intended, previous)

    monkeypatch.setattr(module.Tracks, "move", guarded_move)
    monkeypatch.setattr(base.Tracks, "move", guarded_move)
    return module, github, repo, files, state


def output_of(files) -> str:
    return files["output"].read_text() if files["output"].exists() else ""


def summary_of(files) -> str:
    return files["summary"].read_text() if files["summary"].exists() else ""


def stages(github) -> list[dict]:
    return [call for call in github.dispatches if call["inputs[dry_run]"] == "true"]


def publishes(github) -> list[dict]:
    return [call for call in github.dispatches if call["inputs[dry_run]"] == "false"]


def allow_move(module, repo):
    module.Tracks._allow_nightly_move = True


def test_admit_ready_when_all_four_evidence_pass(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    assert module.main(["admit", candidate]) == 0
    assert "ready=true" in output_of(files)
    summary = summary_of(files)
    for run_id in ("101", "102", "103", "104"):
        assert run_id in summary
    assert summary.count("PASS") == 4
    assert github.dispatches == []


def test_evidence_run_listing_is_an_explicit_get(hub):
    module, github, *_ = hub
    assert module._runs("nightly-full.yml") == []
    (call,) = github.calls
    assert call[call.index("--method") + 1] == "GET"
    assert call[call.index("-f") + 1] == "per_page=100"


@pytest.mark.parametrize("failed_workflow", ["nightly-full.yml", "gate.yml", *E2E])
def test_an_evidence_read_error_is_not_ready_without_a_traceback(hub, failed_workflow, monkeypatch, capsys):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    original_gh = module.gh
    attempted_listings = []

    def sometimes_failing_gh(*argv):
        attempted_listings.extend(arg for arg in argv if "/workflows/" in arg and arg.endswith("/runs"))
        if any(arg.endswith(f"/workflows/{failed_workflow}/runs") for arg in argv):
            raise module.PublishError("HTTP 405: evidence listing refused")
        return original_gh(*argv)

    monkeypatch.setattr(module, "gh", sometimes_failing_gh)
    assert module.main(["admit", candidate]) == 0
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out + captured.err
    assert "NOT-READY" in captured.out
    assert "ready=false" in output_of(files)
    summary = summary_of(files)
    assert f"ERROR `{failed_workflow}`" in summary
    assert "evidence read failed" in summary
    assert summary.count("HTTP 405: evidence listing refused") == 1
    assert len(attempted_listings) == 4
    assert github.dispatches == []
    assert remote(repo, "nightly") == repo[2][0]


@pytest.mark.parametrize("missing", ["nightly-full.yml", "gate.yml", *E2E])
def test_any_missing_evidence_is_not_ready_and_moves_nothing(hub, missing):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    github.listings[missing] = []
    assert module.main(["admit", candidate]) == 0
    assert "ready=false" in output_of(files)
    assert "MISSING" in summary_of(files)
    assert github.dispatches == []
    assert remote(repo, "nightly") == repo[2][0]


def test_latest_completed_gate_red_is_not_ready_even_with_older_green(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    github.listings["gate.yml"] = [
        evidence_run(110, "gate.yml", candidate, event="push", conclusion="failure"),
        *github.listings["gate.yml"],
    ]
    assert module.main(["admit", candidate]) == 0
    assert "ready=false" in output_of(files)
    assert "RED" in summary_of(files)


def test_latest_completed_green_gate_not_covering_the_candidate_is_not_covered(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, repo[2][0])
    assert module.main(["admit", candidate]) == 0
    summary = summary_of(files)
    assert "ready=false" in output_of(files)
    assert "NOT-COVERED `gate.yml`" in summary
    assert "no dev-push gate verdict covers the candidate" in summary
    assert "- RED `gate.yml`" not in summary


def test_a_green_gate_with_an_unreadable_head_is_an_error_not_red(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    github.listings["gate.yml"][0]["head_sha"] = "not-a-full-sha"
    assert module.main(["admit", candidate]) == 0
    summary = summary_of(files)
    assert "ready=false" in output_of(files)
    assert "ERROR `gate.yml`" in summary
    assert "names no full head commit" in summary
    assert "- RED `gate.yml`" not in summary


def test_e2e_title_for_another_sha_is_not_evidence(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    github.listings[E2E[0]] = [evidence_run(
        120, E2E[0], candidate, event="workflow_dispatch", title=f"E2E Lark credentialed {repo[2][0]}")]
    assert module.main(["admit", candidate]) == 0
    assert "ready=false" in output_of(files)


@pytest.mark.parametrize("field,value", [
    ("event", "schedule"),
    ("branch", "main"),
    ("repository", "owner/other"),
    ("status", "in_progress"),
])
def test_e2e_run_with_wrong_fields_is_not_evidence(hub, field, value):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    kwargs = {field: value}
    fields = {"event": "workflow_dispatch", **kwargs}
    github.listings[E2E[1]] = [evidence_run(
        121, E2E[1], candidate, title=f"E2E macOS isolated {candidate}", **fields)]
    assert module.main(["admit", candidate]) == 0
    assert "ready=false" in output_of(files)


def test_a_completed_but_failed_e2e_run_is_red(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    github.listings[E2E[0]] = [evidence_run(
        122, E2E[0], candidate, event="workflow_dispatch",
        title=f"E2E Lark credentialed {candidate}", conclusion="failure")]
    assert module.main(["admit", candidate]) == 0
    assert "ready=false" in output_of(files)
    assert "RED" in summary_of(files)


@pytest.mark.parametrize("bad", ["abc", "Z" * 40, "0" * 39])
def test_admit_rejects_a_malformed_candidate(hub, bad):
    module, github, repo, files, _ = hub
    assert module.main(["admit", bad]) != 0
    assert output_of(files) == ""


def test_admit_rejects_a_non_commit_and_a_commit_outside_dev(hub):
    module, github, repo, files, _ = hub
    assert module.main(["admit", "a" * 40]) != 0
    work, git, commits = repo
    git("checkout", "-q", "-b", "side", commits[0])
    (work / "SIDE").write_text("side\n")
    git("add", "SIDE")
    git("commit", "-qm", "side")
    side = git("rev-parse", "HEAD")
    git("checkout", "-q", "-")
    assert module.main(["admit", side]) != 0
    assert remote(repo, "nightly") == repo[2][0]


def test_admit_writes_no_nightly_output(hub):
    module, github, repo, files, _ = hub
    candidate = repo[2][2]
    github.listings = good_evidence(candidate, candidate)
    assert module.main(["admit", candidate]) == 0
    assert "nightly=" not in output_of(files).replace("ready=", "")


def test_promote_moves_nightly_and_reports_the_readback(hub):
    module, github, repo, files, _ = hub
    allow_move(module, repo)
    candidate = repo[2][2]
    assert module.main(["promote", candidate]) == 0
    assert remote(repo, "nightly") == candidate
    output = output_of(files)
    assert f"nightly={candidate}" in output
    assert f"promoted={candidate}" in output
    summary = summary_of(files)
    assert candidate in summary


def test_promote_already_at_candidate_reports_no_promoted(hub):
    module, github, repo, files, _ = hub
    allow_move(module, repo)
    candidate = repo[2][2]
    move(repo, "nightly", candidate)
    assert module.main(["promote", candidate]) == 0
    output = output_of(files)
    assert f"nightly={candidate}" in output
    assert "promoted=" not in output


def test_promote_a_candidate_behind_nightly_does_not_move_back(hub, capsys):
    module, github, repo, files, _ = hub
    allow_move(module, repo)
    move(repo, "nightly", repo[2][2])
    assert module.main(["promote", repo[2][1]]) == 0
    assert remote(repo, "nightly") == repo[2][2]
    assert "NO-PROMOTE" in capsys.readouterr().out
    assert f"nightly={repo[2][2]}" in output_of(files)


def test_stable_floor_promoted_sha_is_what_publish_would_use(hub):
    module, github, repo, files, _ = hub
    allow_move(module, repo)
    move(repo, "stable", repo[2][1])
    candidate = repo[2][0]
    assert module.main(["promote", candidate]) == 0
    output = output_of(files)
    assert f"nightly={repo[2][1]}" in output
    assert f"promoted={repo[2][1]}" in output
    summary = summary_of(files)
    assert candidate in summary and repo[2][1] in summary


def test_promote_reads_no_evidence(hub):
    module, github, repo, files, _ = hub
    allow_move(module, repo)
    assert module.main(["promote", repo[2][2]]) == 0
    assert all("/runs" not in call[-1] or "/dispatches" in call[-1] for call in github.calls)
    assert github.listings == {}


def test_publish_stages_then_publishes_at_the_readback_nightly(hub):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    assert module.main(["publish", sha]) == 0
    stage, = stages(github)
    publish, = publishes(github)
    assert stage["inputs[track]"] == "nightly"
    assert publish["inputs[track]"] == "nightly"
    assert stage["inputs[sha]"] == sha
    assert publish["inputs[sha]"] == sha
    assert publish["inputs[staged_run_id]"] == str(stage["run_id"])
    assert publish["inputs[staged_manifest_sha256]"] == hashlib.sha256(manifest_bytes(sha)).hexdigest()
    assert f"published={sha}" in output_of(files)


def test_compensation_publish_runs_even_when_the_tag_already_moved(hub):
    """A previous run moved nightly but failed to publish: publish still dispatches."""

    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    hub[4]["manifest"] = manifest_bytes(repo[2][0])
    assert module.main(["publish", sha]) == 0
    assert len(publishes(github)) == 1
    assert f"published={sha}" in output_of(files)


def test_already_published_sha7_is_no_publish(hub, capsys):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    hub[4]["manifest"] = manifest_bytes(sha)
    assert module.main(["publish", sha]) == 0
    assert "NO-PUBLISH" in capsys.readouterr().out
    assert github.dispatches == []


def test_a_failed_stage_never_dispatches_the_publish(hub):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    github.conclusions["stage"] = "failure"
    assert module.main(["publish", sha]) != 0
    assert publishes(github) == []


def test_a_failed_publish_with_an_unchanged_track_fails(hub):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    github.conclusions["publish"] = "failure"
    assert module.main(["publish", sha]) != 0


def advance_nightly(repo):
    work, git, _ = repo
    number = int(git("rev-list", "--count", "HEAD"))
    (work / "VERSION").write_text(f"0.6.{number}\n")
    git("add", "VERSION")
    git("commit", "-qm", f"dev {number}")
    git("push", "-q", "origin", "HEAD:refs/heads/dev")
    tip = git("rev-parse", "HEAD")
    move(repo, "nightly", tip)
    return tip


def test_nightly_advancing_during_stage_restages_on_the_new_sha(hub):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    new = {}

    def raced(kind, run_id):
        if kind == "stage" and not new:
            new["sha"] = advance_nightly(repo)

    github.on_dispatch = raced
    assert module.main(["publish", sha]) == 0
    assert [call["inputs[sha]"] for call in stages(github)] == [sha, new["sha"]]
    publish, = publishes(github)
    assert publish["inputs[sha]"] == new["sha"]
    assert f"published={new['sha']}" in output_of(files)


def test_nightly_moving_back_during_stage_fails(hub):
    module, github, repo, files, _ = hub
    sha = repo[2][2]
    move(repo, "nightly", sha)
    github.on_dispatch = lambda kind, run_id: move(repo, "nightly", repo[2][0]) if kind == "stage" else None
    assert module.main(["publish", sha]) != 0
    assert publishes(github) == []


@pytest.mark.parametrize("name", ["TRACK", "MOBE_RELEASE_TRACK", "MOBE_TRACK", "RELEASE_TRACK"])
def test_no_environment_variable_can_change_the_dispatch_track(hub, name, monkeypatch):
    module, github, repo, files, _ = hub
    monkeypatch.setenv(name, "stable")
    sha = repo[2][2]
    move(repo, "nightly", sha)
    assert module.main(["publish", sha]) == 0
    assert github.dispatches
    for call in github.dispatches:
        assert call["inputs[track]"] == "nightly"


def test_publish_needs_no_dev_history_and_moves_no_ref(hub):
    module, github, repo, files, _ = hub
    work, git, commits = repo
    git("checkout", "-q", "-b", "side2", commits[0])
    (work / "SIDE2").write_text("side\n")
    git("add", "SIDE2")
    git("commit", "-qm", "side")
    side = git("rev-parse", "HEAD")
    git("checkout", "-q", "-")
    move(repo, "nightly", side)
    assert module.main(["publish", side]) == 0
    assert len(publishes(github)) == 1


@pytest.mark.parametrize("argv", [
    [], ["admit"], ["promote"], ["publish"], ["admit", "a" * 40, "extra"],
    ["promote", "a" * 40, "extra"], ["publish", "a" * 40, "extra"], ["frobnicate", "a" * 40],
])
def test_the_cli_accepts_only_one_positional_sha_per_subcommand(hub, argv):
    module, *_ = hub
    with pytest.raises(SystemExit) as error:
        module.main(argv)
    assert error.value.code == 2


def test_source_pins_the_track_and_forbids_other_write_paths():
    tree = ast.parse((SCRIPTS / "nightly_promote.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            imported.add(node.module.split(".")[0])
    assert imported == {
        "__future__", "argparse", "json", "sys",
        "internal_publish", "internal_track", "release_tracks", "r2_upload",
    }
    calls = [
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(tree) if isinstance(node, ast.Call)
    ]
    for forbidden in ("run", "Popen", "system", "move", "check_output"):
        assert forbidden not in calls, forbidden
    strings = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert "nightly" in strings
    for forbidden in ("stable", "internal", "update-ref", "--delete"):
        assert forbidden not in strings, forbidden
    # The one "push" literal is the dev-gate evidence filter (event == push),
    # never a git write: the only tag write is Tracks.nightly inside release_tracks.
    assert strings.count("push") == 1
