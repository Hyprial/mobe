"""The ``release-nightly-promote.yml`` workflow shape and its policy grants.

The three jobs mirror the plan (Gap 1, section 2.4): ``admit`` reads evidence
with ``actions: read``, ``promote`` moves the tag with a step-minted release
App token and no elevated job permissions, ``publish`` dispatches wheel-release
with ``actions: write``.  The publish gate is the read-back ``nightly`` output,
never ``promoted``, and it lives in the job's first step because the policy
guard string forbids any extra clause in the job's ``if``.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess

import pytest
import yaml

from tests.support.ci_download.gate_scope_policy import job_permission_offenders
from tests.tooling.release.track.test_release_tracks import ROOT

WORKFLOW = ROOT / ".github/workflows/release-nightly-promote.yml"
CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV_SHA = "1db35dd8eee11c5894872e0b383ae6c406cf738d"
APP_TOKEN_SHA = "f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
DEV_GUARD = "github.ref == 'refs/heads/dev'"


@pytest.fixture
def flow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def jobs(flow) -> dict:
    return flow["jobs"]


def test_trigger_is_manual_only_with_required_sha_and_dry_run_default(flow):
    on = flow.get("on", flow.get(True))
    assert set(on) == {"workflow_dispatch"}
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["sha"]["required"] is True
    assert inputs["dry_run"]["default"] is True


def test_top_level_permissions_and_concurrency(flow):
    assert flow["permissions"] == {"contents": "read"}
    assert flow["concurrency"]["group"] == "nightly-promote"
    assert flow["concurrency"]["cancel-in-progress"] is False
    assert flow["concurrency"]["queue"] == "max"


def test_job_guards_runners_timeouts_and_needs(flow):
    admit, promote, publish = jobs(flow)["admit"], jobs(flow)["promote"], jobs(flow)["publish"]
    assert admit["if"] == DEV_GUARD
    assert promote["if"] == (
        f"{DEV_GUARD} && needs.admit.outputs.ready == 'true' && !inputs.dry_run"
    )
    assert publish["if"] == f"{DEV_GUARD} && !inputs.dry_run"
    assert "always()" not in publish["if"]
    assert "needs" not in admit
    assert promote["needs"] == ["admit"]
    assert publish["needs"] == ["promote"]
    for name, timeout in (("admit", 10), ("promote", 15), ("publish", 360)):
        assert jobs(flow)[name]["runs-on"] == "ubuntu-24.04"
        assert jobs(flow)[name]["timeout-minutes"] == timeout


def test_job_permissions_are_the_registered_grants(flow):
    assert jobs(flow)["admit"]["permissions"] == {"contents": "read", "actions": "read"}
    assert "permissions" not in jobs(flow)["promote"]
    assert jobs(flow)["publish"]["permissions"] == {
        "contents": "read", "actions": "write", "checks": "read",
    }
    assert job_permission_offenders(flow, "release-nightly-promote.yml") == []


def _mutate_publish_if_extra(flow):
    jobs(flow)["publish"]["if"] += " && needs.promote.outputs.promoted != ''"


def _mutate_publish_if_no_dry_run(flow):
    jobs(flow)["publish"]["if"] = DEV_GUARD


def _mutate_rename_publish(flow):
    jobs(flow)["dispatch-wheels"] = jobs(flow).pop("publish")


def _mutate_promote_contents_write(flow):
    jobs(flow)["promote"]["permissions"] = {"contents": "write"}


def _mutate_admit_actions_write(flow):
    jobs(flow)["admit"]["permissions"]["actions"] = "write"


def _mutate_admit_if_extra(flow):
    jobs(flow)["admit"]["if"] += " && !inputs.dry_run"


@pytest.mark.parametrize("mutator", [
    _mutate_publish_if_extra,
    _mutate_publish_if_no_dry_run,
    _mutate_rename_publish,
    _mutate_promote_contents_write,
    _mutate_admit_actions_write,
    _mutate_admit_if_extra,
    lambda flow: jobs(flow)["publish"]["permissions"].update(checks="write"),
    lambda flow: jobs(flow)["admit"]["permissions"].update(checks="read"),
])
def test_permission_grant_mutations_are_reported(flow, mutator):
    mutated = copy.deepcopy(flow)
    mutator(mutated)
    assert job_permission_offenders(mutated, "release-nightly-promote.yml"), mutator.__name__


def test_checkouts_are_full_history_without_credentials(flow):
    for name, job in jobs(flow).items():
        checkouts = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
        assert len(checkouts) == 1, name
        checkout = checkouts[0]
        assert checkout["uses"] == f"actions/checkout@{CHECKOUT_SHA}"
        assert checkout["with"]["fetch-depth"] == 0
        assert checkout["with"]["persist-credentials"] is False


def test_actions_are_pinned_and_the_app_token_matches_internal_track(flow):
    for name, job in jobs(flow).items():
        for step in job["steps"]:
            uses = step.get("uses", "")
            if uses.startswith("astral-sh/setup-uv@"):
                assert uses == f"astral-sh/setup-uv@{SETUP_UV_SHA}"
    promote_steps = jobs(flow)["promote"]["steps"]
    app = [step for step in promote_steps if "create-github-app-token" in step.get("uses", "")]
    assert len(app) == 1
    assert app[0]["uses"] == f"actions/create-github-app-token@{APP_TOKEN_SHA}"
    assert app[0]["with"] == {
        "client-id": "${{ secrets.RELEASE_APP_CLIENT_ID }}",
        "private-key": "${{ secrets.RELEASE_APP_PRIVATE_KEY }}",
        "permission-contents": "write",
    }
    promote_script = next(
        index for index, step in enumerate(promote_steps)
        if "nightly_promote.py" in str(step.get("run", ""))
    )
    assert promote_steps.index(app[0]) < promote_script
    for name in ("admit", "publish"):
        assert all(
            "create-github-app-token" not in step.get("uses", "")
            for step in jobs(flow)[name]["steps"]
        ), name


def test_run_blocks_interpolate_no_expressions_and_sha_arrives_by_env(flow):
    for name, job in jobs(flow).items():
        for step in job["steps"]:
            run = step.get("run")
            if not isinstance(run, str):
                continue
            assert "${{" not in run, (name, run)
            if "nightly_promote.py" in run:
                env = step.get("env", {})
                assert any(str(value).endswith("inputs.sha }}") or
                           str(value).endswith("needs.promote.outputs.nightly }}")
                           for value in env.values()), (name, env)


def test_script_invocations_and_outputs(flow):
    admit_step = next(step for step in jobs(flow)["admit"]["steps"] if "nightly_promote.py" in str(step.get("run", "")))
    assert 'admit "$CANDIDATE_SHA"' in admit_step["run"]
    assert admit_step["id"] == "admit"
    assert jobs(flow)["admit"]["outputs"]["ready"] == "${{ steps.admit.outputs.ready }}"
    promote_step = next(step for step in jobs(flow)["promote"]["steps"] if "nightly_promote.py" in str(step.get("run", "")))
    assert 'promote "$CANDIDATE_SHA"' in promote_step["run"]
    assert promote_step["id"] == "promote"
    outputs = jobs(flow)["promote"]["outputs"]
    assert outputs["nightly"] == "${{ steps.promote.outputs.nightly }}"
    assert outputs["promoted"] == "${{ steps.promote.outputs.promoted }}"
    publish_steps = jobs(flow)["publish"]["steps"]
    script_steps = [step for step in publish_steps if "nightly_promote.py" in str(step.get("run", ""))]
    assert len(script_steps) == 1
    assert 'publish "$NIGHTLY_SHA"' in script_steps[0]["run"]


def test_publish_first_step_gates_on_readback_nightly_before_any_checkout(flow):
    steps = jobs(flow)["publish"]["steps"]
    first = steps[0]
    assert first["id"] == "gate"
    assert first["env"]["NIGHTLY_SHA"] == "${{ needs.promote.outputs.nightly }}"
    assert "promoted" not in first["run"]
    for step in steps[1:]:
        assert step.get("if") == "steps.gate.outputs.target != ''", step


def _run_gate_step(flow, nightly: str, tmp_path: Path) -> subprocess.CompletedProcess:
    script = jobs(flow)["publish"]["steps"][0]["run"]
    output = tmp_path / "output.txt"
    output.write_text("")
    return subprocess.run(
        ["bash", "-eo", "pipefail"], input=script, text=True, capture_output=True,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "NIGHTLY_SHA": nightly,
             "GITHUB_OUTPUT": str(output)},
        check=False,
    )


def test_gate_step_with_an_empty_nightly_exits_zero_without_a_target(flow, tmp_path):
    result = _run_gate_step(flow, "", tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text().strip() == "target="


def test_gate_step_with_a_nightly_emits_the_target(flow, tmp_path):
    sha = "a" * 40
    result = _run_gate_step(flow, sha, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text().strip() == f"target={sha}"


def test_the_workflow_has_no_duplicate_yaml_keys():
    """GitHub Actions rejects a workflow whose mappings repeat a key.

    PyYAML silently keeps the last value, so the shape tests above cannot see
    a duplicated ``actions:`` scope; this loader fails on any repeated key.
    """

    class UniqueKeyLoader(yaml.SafeLoader):
        pass

    def no_duplicates(loader, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=True)
            if key in mapping:
                raise AssertionError(f"duplicate YAML key {key!r} in {WORKFLOW.name}")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, no_duplicates
    )
    parsed = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    assert isinstance(parsed, dict)
