"""The internal track mover, ``scripts/ci/internal_track.py``.

Behaviour runs against the real script and real Git, on the isolated
local-only remote of ``test_release_tracks.py``; nothing here reaches a
production remote or a credential.  ``internal`` is the only tag the mover
writes, it only ever fast-forwards, and a late run of an older dev commit
must not move the track back.

Policy rulings (owner 2026-10-26; mover restored 2026-12-07): the release
script writes stable and nightly, and the internal mover is a separate script
on the dev-gate side.  The source-text and workflow assertions pin that
split; ``test_stable_track_pointer.py`` keeps the other half.
"""
from __future__ import annotations

import pytest
import yaml

from tests.support.ci_download.gate_scope_policy import job_permission_offenders

from .test_release_tracks import ROOT, SCRIPTS, move, remote, run
from .test_release_tracks import repo as repo

SCRIPT = "internal_track.py"
MOVER = SCRIPTS / SCRIPT
WORKFLOW = ROOT / ".github/workflows/internal-track.yml"
CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV_SHA = "1db35dd8eee11c5894872e0b383ae6c406cf738d"
APP_TOKEN_SHA = "f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"


def mover(repo, *args):
    return run(repo, SCRIPT, *args)


def advance_dev(repo, count=2):
    """Commit ``count`` more versions on dev and push; return the SHAs, oldest first."""

    shas = []
    for step in range(count):
        (repo[0] / "VERSION").write_text(f"0.6.{step}\n")
        repo[1]("add", "VERSION")
        repo[1]("commit", "-qm", f"dev {step}")
        shas.append(repo[1]("rev-parse", "HEAD"))
    repo[1]("push", "-q", "origin", "HEAD:refs/heads/dev")
    return shas


def side_commit(repo):
    """A commit that forks from the first dev commit; the checkout ends back on dev."""

    work, git, commits = repo
    branch = git("branch", "--show-current")
    git("checkout", "-q", "-b", "side", commits[0])
    (work / "SIDE").write_text("side\n")
    git("add", "SIDE")
    git("commit", "-qm", "side")
    sha = git("rev-parse", "HEAD")
    git("checkout", "-q", branch)
    return sha


def tracks_in(repo, monkeypatch):
    """The real Tracks, built in the fixture repository, and the mover that drives it.

    The mover is a module function that takes the instance, so patching
    ``tracks.move`` on this instance is exactly the seam a racing competitor uses.
    """

    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(repo[0])
    import internal_track
    import release_tracks

    return release_tracks.Tracks(), internal_track, release_tracks.TrackError


def test_green_dev_push_fast_forwards_internal_and_reports_promoted(repo, monkeypatch, tmp_path):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    tip = advance_dev(repo)[1]
    result = mover(repo, tip)
    assert result.returncode == 0, result.stderr
    assert remote(repo, "internal") == tip
    assert output.read_text() == f"promoted={tip}\n"


def test_a_candidate_already_at_internal_is_not_promoted(repo, monkeypatch, tmp_path):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    result = mover(repo, repo[2][2])
    assert result.returncode == 0, result.stderr
    assert f"NO-PROMOTE: internal already at {repo[2][2]}" in result.stdout
    assert "pushed refs/tags/internal" not in result.stdout
    assert not output.exists()


def test_a_candidate_behind_internal_cannot_move_the_track_back(repo):
    result = mover(repo, repo[2][1])
    assert result.returncode == 0, result.stderr
    assert f"NO-PROMOTE: candidate {repo[2][1]} is behind/diverges from {repo[2][2]}" in result.stdout
    assert remote(repo, "internal") == repo[2][2]


def test_a_candidate_that_diverges_from_internal_cannot_move_the_track(repo):
    """A dev candidate and an internal parked on a side line share no ancestry."""

    divergent = side_commit(repo)
    move(repo, "internal", divergent)
    result = mover(repo, repo[2][2])
    assert result.returncode == 0, result.stderr
    assert f"NO-PROMOTE: candidate {repo[2][2]} is behind/diverges from {divergent}" in result.stdout
    assert remote(repo, "internal") == divergent


def test_a_commit_outside_dev_history_is_refused(repo):
    """The commit is on the remote (a feature branch holds it) but not below the dev head."""

    outside = side_commit(repo)
    repo[1]("push", "-q", "origin", f"{outside}:refs/heads/feature")
    result = mover(repo, outside)
    assert result.returncode != 0
    assert "dev history" in result.stderr
    assert remote(repo, "internal") == repo[2][2]


def test_a_commit_the_remote_does_not_have_is_refused(repo):
    result = mover(repo, "40" * 20)
    assert result.returncode != 0
    assert "release-tracks" in result.stderr
    assert remote(repo, "internal") == repo[2][2]


@pytest.mark.parametrize(
    "candidate",
    ["", "0.5.5", "HEAD", "refs/heads/dev", "12345678901234567890123456789012345678901234", "40" * 19],
)
def test_a_malformed_candidate_is_refused(repo, candidate):
    result = mover(repo, candidate)
    assert result.returncode != 0
    assert "full commit SHA" in result.stderr
    assert remote(repo, "internal") == repo[2][2]


def test_an_uppercase_candidate_is_refused(repo):
    result = mover(repo, repo[2][2].upper())
    assert result.returncode != 0
    assert "full commit SHA" in result.stderr
    assert remote(repo, "internal") == repo[2][2]


def test_internal_is_created_when_missing(repo):
    repo[1]("push", "origin", ":refs/tags/internal")
    tip = advance_dev(repo)[1]
    result = mover(repo, tip)
    assert result.returncode == 0, result.stderr
    assert remote(repo, "internal") == tip


def test_stable_and_nightly_are_never_written(repo, monkeypatch):
    before = {name: remote(repo, name) for name in ("stable", "nightly")}
    result = mover(repo, advance_dev(repo)[1])
    assert result.returncode == 0, result.stderr
    assert {name: remote(repo, name) for name in before} == before


def test_a_lost_lease_moves_forward_from_the_competitors_position(repo, monkeypatch):
    """The competitor is behind the candidate: the move is recomputed and still lands on it."""

    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    original = tracks.move
    raced = False

    def race(tag, intended, previous):
        nonlocal raced
        if not raced:
            raced = True
            move(repo, "internal", repo[2][1])
        return original(tag, intended, previous)

    monkeypatch.setattr(tracks, "move", race)
    mover_module.internal(tracks, tip)
    assert raced
    assert remote(repo, "internal") == tip


def test_a_competitor_ahead_of_the_candidate_is_not_rolled_back(repo, monkeypatch):
    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    first, second = advance_dev(repo)
    original = tracks.move
    raced = False

    def race(tag, intended, previous):
        nonlocal raced
        if not raced:
            raced = True
            move(repo, "internal", second)
        return original(tag, intended, previous)

    monkeypatch.setattr(tracks, "move", race)
    mover_module.internal(tracks, first)
    assert raced
    assert remote(repo, "internal") == second


def test_a_lost_lease_to_a_divergent_internal_leaves_it_alone(repo, monkeypatch):
    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    divergent = side_commit(repo)
    original = tracks.move
    raced = False

    def race(tag, intended, previous):
        nonlocal raced
        raced = True
        move(repo, "internal", divergent)
        return original(tag, intended, previous)

    monkeypatch.setattr(tracks, "move", race)
    mover_module.internal(tracks, tip)
    assert raced
    assert remote(repo, "internal") == divergent


def test_a_push_failure_with_an_unchanged_internal_is_raised(repo, monkeypatch):
    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    seen = []

    def refuse(tag, intended, previous):
        seen.append((tag, intended, previous))
        raise RuntimeError("simulated transport failure")

    monkeypatch.setattr(tracks, "move", refuse)
    with pytest.raises(RuntimeError, match="simulated transport failure"):
        mover_module.internal(tracks, tip)
    assert seen == [("internal", tip, repo[2][2])]


def test_a_rejected_lease_on_an_unchanged_internal_is_raised_as_is(repo, monkeypatch):
    """A push the remote refused while internal stayed put is a failure, never a green run.

    This is the shape of a missing ruleset bypass, an expired App token or a
    rejected lease that was not a race: the error must come out once, unaltered,
    and nothing may report a promotion.
    """

    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    calls = []
    failure = track_error("push of refs/tags/internal failed after 1 attempt(s):\nGH008")

    def refuse(tag, intended, previous):
        calls.append((tag, intended, previous))
        raise failure

    monkeypatch.setattr(tracks, "move", refuse)
    with pytest.raises(track_error) as raised:
        mover_module.internal(tracks, tip)
    assert raised.value is failure
    assert calls == [("internal", tip, repo[2][2])]
    assert remote(repo, "internal") == repo[2][2]


def test_a_rejected_lease_reports_nothing_to_github_output(repo, monkeypatch, tmp_path):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)

    def refuse(tag, intended, previous):
        raise track_error("push of refs/tags/internal failed after 1 attempt(s):\nGH008")

    monkeypatch.setattr(tracks, "move", refuse)
    with pytest.raises(track_error):
        mover_module.internal(tracks, advance_dev(repo)[1])
    assert not output.exists()


def test_a_tag_object_is_refused_as_a_candidate(repo):
    """An annotated tag has a 40-hex object id of its own that is not a commit."""

    tag_object = repo[1]("rev-parse", "v0.5.6")
    assert repo[1]("rev-parse", "v0.5.6^{commit}") != tag_object
    result = mover(repo, tag_object)
    assert result.returncode != 0
    assert "is not a commit" in result.stderr
    assert remote(repo, "internal") == repo[2][2]


def test_a_tree_object_is_refused_as_a_candidate(repo):
    """Refused as a mover error, not for any other failure of the run.

    Git itself rejects ``<tree>^{commit}`` ("expected commit type"); the mover
    turns that into a TrackError, so the refusal is reported the way every other
    refused candidate is.
    """

    result = mover(repo, repo[1]("rev-parse", "HEAD^{tree}"))
    assert result.returncode == 1
    assert "release-tracks: " in result.stderr
    assert remote(repo, "internal") == repo[2][2]


@pytest.mark.parametrize(
    "rows",
    [
        "",
        "d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0\tdummy",
        f"{'ab' * 20}\trefs/heads/developer",
    ],
)
def test_an_unreadable_dev_head_is_refused(repo, monkeypatch, rows):
    """Nothing, a short id, or another branch's head must not be taken for the dev head."""

    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    real_network = tracks.network

    def dev_head_read_only(*args):
        if args == ("ls-remote", "origin", "refs/heads/dev"):
            return rows
        return real_network(*args)

    monkeypatch.setattr(tracks, "network", dev_head_read_only)
    with pytest.raises(track_error, match="could not read one dev head"):
        mover_module.internal(tracks, tip)
    assert remote(repo, "internal") == repo[2][2]


def test_three_lost_leases_in_a_row_end_in_a_track_error(repo, monkeypatch):
    tracks, mover_module, track_error = tracks_in(repo, monkeypatch)
    tip = advance_dev(repo)[1]
    original = tracks.move

    def always_raced(tag, intended, previous):
        move(repo, "internal", repo[2][1] if remote(repo, "internal") != repo[2][1] else repo[2][0])
        return original(tag, intended, previous)

    monkeypatch.setattr(tracks, "move", always_raced)
    with pytest.raises(track_error, match="did not converge"):
        mover_module.internal(tracks, tip)
    assert remote(repo, "internal") in {repo[2][0], repo[2][1]}


def test_no_promote_writes_nothing_to_github_output(repo, monkeypatch, tmp_path):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert mover(repo, repo[2][1]).returncode == 0
    assert mover(repo, repo[2][2]).returncode == 0
    assert not output.exists()


def test_the_cli_takes_the_candidate_as_one_positional_argument(repo):
    missing = run(repo, SCRIPT)
    extra = run(repo, SCRIPT, repo[2][2], repo[2][1])
    assert missing.returncode == 2 and "candidate" in missing.stderr
    assert extra.returncode == 2 and "unrecognized arguments" in extra.stderr
    assert "usage:" in missing.stderr and "usage:" in extra.stderr
    assert remote(repo, "internal") == repo[2][2]


def test_the_mover_writes_only_internal_through_the_shared_leased_push():
    text = MOVER.read_text(encoding="utf-8")
    assert text.count('tracks.move("internal", candidate, previous)') == 1
    assert "tracks.move(" not in text.replace('tracks.move("internal", candidate, previous)', "")
    assert 'move("stable"' not in text
    assert 'move("nightly"' not in text
    assert '"--delete"' not in text and '"tag", "-d"' not in text
    assert "push_tag_with_retry" not in text and '"push"' not in text
    retry = (SCRIPTS / "github_publish_policy/push.py").read_text(encoding="utf-8")
    assert '--force-with-lease={ref}:{previous}' in retry
    assert 'f"{intended}:{ref}"' in retry


def test_the_release_script_still_never_writes_internal():
    text = (SCRIPTS / "release_tracks.py").read_text(encoding="utf-8")
    assert 'self.move("internal"' not in text
    assert "--internal" not in text


def workflow():
    assert WORKFLOW.is_file(), "internal-track.yml is missing"
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_workflow_starts_only_after_a_completed_gate_run():
    flow = workflow()
    assert flow[True] == {"workflow_run": {"workflows": ["gate"], "types": ["completed"]}}


def test_the_job_runs_only_for_a_successful_dev_push_of_this_repository():
    condition = workflow()["jobs"]["move"]["if"]
    for required in (
        "github.event.workflow_run.conclusion == 'success'",
        "github.event.workflow_run.event == 'push'",
        "github.event.workflow_run.head_branch == 'dev'",
        "github.event.workflow_run.head_repository.full_name == github.repository",
    ):
        assert required in condition, required
    assert all(op not in condition for op in ("||", "!"))


def test_the_workflow_holds_a_read_only_token_and_never_cancels_a_move():
    flow = workflow()
    assert flow["permissions"] == {"contents": "read"}
    assert flow["concurrency"]["group"] == "internal-track"
    assert flow["concurrency"]["cancel-in-progress"] is False
    assert "permissions" not in flow["jobs"]["move"]
    assert job_permission_offenders(flow, "internal-track.yml") == []


def test_the_app_key_is_minted_into_a_step_and_the_head_sha_travels_by_env():
    steps = workflow()["jobs"]["move"]["steps"]
    token = [step for step in steps if str(step.get("uses", "")).startswith("actions/create-github-app-token@")]
    assert len(token) == 1
    assert token[0]["uses"] == f"actions/create-github-app-token@{APP_TOKEN_SHA}"
    assert token[0]["with"] == {
        "client-id": "${{ secrets.RELEASE_APP_CLIENT_ID }}",
        "private-key": "${{ secrets.RELEASE_APP_PRIVATE_KEY }}",
        "permission-contents": "write",
    }
    checkout = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
    setup = [step for step in steps if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")]
    assert len(checkout) == 1 and checkout[0]["uses"] == f"actions/checkout@{CHECKOUT_SHA}"
    assert checkout[0]["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert len(setup) == 1 and setup[0]["uses"] == f"astral-sh/setup-uv@{SETUP_UV_SHA}"
    assert setup[0]["with"] == {"version": "0.11.7"}
    run_steps = [step for step in steps if "run" in step]
    assert len(run_steps) == 1
    script = run_steps[0]["run"]
    assert "${{" not in script
    assert 'python scripts/ci/internal_track.py "$HEAD_SHA"' in script
    assert "release_tracks.py" not in script
    assert run_steps[0]["env"]["HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert steps.index(token[0]) < steps.index(run_steps[0])


def test_the_runner_and_timeout_follow_the_release_workflows():
    job = workflow()["jobs"]["move"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert isinstance(job["timeout-minutes"], int) and 0 < job["timeout-minutes"] <= 15


def test_the_merge_gate_still_touches_no_secret():
    gate = (ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    assert "secrets." not in gate
    assert "create-github-app-token" not in gate
    assert "RELEASE_APP" not in gate
