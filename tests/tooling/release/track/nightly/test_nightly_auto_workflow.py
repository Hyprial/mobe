"""Verify the only nightly timer, its token boundary and downstream bindings."""
import copy
import os
import subprocess

import pytest

from tests.support.ci_download import gate_scope_policy as policy
from tests.tooling.release.track.test_release_tracks import repo as repo

AUTO = "nightly-auto.yml"
FULL = "nightly-full.yml"
PROMOTE = "release-nightly-promote.yml"


def test_one_timer_manual_dry_run_and_no_promotion_secrets_in_coordinator():
    tree = policy.tree_documents()
    flow = tree[AUTO]
    triggers = policy.triggers(flow)
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert triggers["schedule"] == [{"cron": "37 16 * * *"}]
    assert set(policy.triggers(tree[FULL])) == {"workflow_dispatch"}
    assert set(policy.triggers(tree[PROMOTE])) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"dry_run"} and inputs["dry_run"]["default"] is True
    assert inputs["dry_run"]["type"] == "boolean" and inputs["dry_run"]["required"] is True
    assert flow["permissions"] == {"contents": "read"}
    assert flow["concurrency"] == {"group": "nightly-auto", "cancel-in-progress": False, "queue": "max"}
    assert set(flow["jobs"]) == {"orchestrate"}
    job = flow["jobs"]["orchestrate"]
    assert job["if"] == "github.ref == 'refs/heads/dev'"
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert job["timeout-minutes"] == 360
    assert not policy.job_permission_offenders(flow, AUTO)
    checkout, setup, expiry, run = job["steps"]
    assert expiry["run"] == "uv run --no-project --python 3.12 python scripts/ci/check_signing_cert_expiry.py expiry" and "env" not in expiry
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert setup["uses"].startswith("astral-sh/setup-uv@")
    assert run["env"] == {"GH_TOKEN": "${{ github.token }}", "DRY_RUN": "${{ inputs.dry_run }}"}
    assert "python scripts/ci/nightly_auto.py" in run["run"] and "${{" not in run["run"]


@pytest.mark.parametrize("mutation", [
    lambda doc: policy.triggers(doc).update(push={}),
    lambda doc: policy.triggers(doc).pop("schedule"),
    lambda doc: doc["jobs"]["orchestrate"].update({"if": "always()"}),
    lambda doc: doc.update(env={"KEY": "${{ toJSON(secrets) }}"}),
    lambda doc: doc["jobs"].update(other=doc["jobs"].pop("orchestrate")),
    lambda doc: doc["jobs"]["orchestrate"]["permissions"].update(contents="write"),
    lambda doc: doc["permissions"].update(contents="write"),
])
def test_exception_rejects_any_other_authority(mutation):
    flow = copy.deepcopy(policy.tree_documents()[AUTO])
    assert policy.job_permission_offenders(flow, "untrusted.yml")
    mutation(flow)
    assert policy.job_permission_offenders(flow, AUTO)


def test_full_checks_the_sha_in_static_and_every_shard_and_binds_promoter():
    tree = policy.tree_documents()
    full = tree[FULL]
    assert full["run-name"] == "nightly-full ${{ inputs.sha || github.sha }}"
    assert policy.triggers(full)["workflow_dispatch"]["inputs"]["sha"]["required"] is False
    for name in ("nightly-static", "nightly-pytest", "nightly-conformance"):
        checkout, check = full["jobs"][name]["steps"][:2]
        assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
        assert check["env"]["REQUESTED_SHA"] == "${{ inputs.sha }}"
        for command in ("git merge-base --is-ancestor", "origin/dev", "git checkout --detach",
                        "git rev-parse HEAD", "^[0-9a-f]{40}$"):
            assert command in check["run"]
    promoter = tree[PROMOTE]
    assert promoter["run-name"] == "release-nightly-promote ${{ inputs.sha }} dry_run=${{ inputs.dry_run }}"
    assert policy.triggers(promoter)["workflow_dispatch"]["inputs"]["evidence"]["required"] is False
    admit = promoter["jobs"]["admit"]["steps"][-1]
    assert admit["env"]["EVIDENCE"] == "${{ inputs.evidence }}"
    assert '--evidence "$EVIDENCE"' in admit["run"]


@pytest.mark.parametrize("job", ["nightly-static", "nightly-pytest", "nightly-conformance"])
def test_full_checkout_runs_at_pinned_dev_sha_and_rejects_invalid_input(repo, job):
    work, git, commits = repo
    check = policy.tree_documents()[FULL]["jobs"][job]["steps"][1]

    def checkout(sha, ref="refs/heads/dev"):
        return subprocess.run(
            ["bash", "-c", check["run"]], cwd=work, capture_output=True, timeout=20,
            env=dict(os.environ, GITHUB_REF=ref, GITHUB_SHA=commits[-1], REQUESTED_SHA=sha),
        ).returncode

    assert checkout("", "refs/tags/v0.5.6") == 0
    assert checkout(commits[1], "refs/heads/other") != 0
    assert checkout(commits[1][:7]) != 0
    assert checkout("0" * 40) != 0
    assert checkout(commits[1]) == 0
    assert git("rev-parse", "HEAD") == commits[1]
