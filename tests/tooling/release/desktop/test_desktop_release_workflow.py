"""Pin the release-desktop workflow and its token/release-scope policy.

The three jobs mirror admit, dispatch, and publish in desktop_release.py. Only
admit runs for the default dry run. A supplied clients run id bypasses a new
packaging dispatch, and an empty run id makes publish a successful no-op before
checkout. These guards live in steps because the release policy pins job ifs.
"""
from __future__ import annotations

import ast
import copy
import os
from pathlib import Path
import subprocess

import pytest

from tests.support.ci.ci_workflow_policy import unpinned_uses_offenders_in
from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

WORKFLOW = "release-desktop.yml"
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV = "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d"
GUARD = "github.ref == 'refs/heads/dev'"
WRITE_GUARD = GUARD + " && !inputs.dry_run"


def workflow_path() -> Path:
    return policy.gate_path().parent / WORKFLOW


def document() -> dict:
    return policy.load(workflow_path().read_text(encoding="utf-8"))


def jobs() -> dict:
    return policy.jobs_of(document())


def step_named(job_name: str, name: str) -> dict:
    (step,) = [step for step in jobs()[job_name]["steps"] if step.get("name") == name]
    return step


def test_dispatch_only_inputs_run_name_permissions_and_concurrency() -> None:
    workflow = document()
    assert workflow["run-name"] == "release-desktop ${{ inputs.tag }} dry_run=${{ inputs.dry_run }}"
    assert scope.trigger_names(workflow) == {"workflow_dispatch"}
    expected_inputs = {
        "tag": {"description": "Published version tag, for example v0.5.6", "required": True, "type": "string"},
        "dry_run": {"description": "Run admission checks only", "required": True, "type": "boolean", "default": True},
        "macos_signing": {
            "description": "macOS DMG signing (candidate is ad-hoc and not notarized)",
            "required": True,
            "type": "choice",
            "default": "formal",
            "options": ["formal", "candidate"],
        },
        "clients_run_id": {
            "description": "Existing package-clients run to verify and attach; skip a new dispatch",
            "required": False,
            "type": "string",
            "default": "",
        },
        "mirror_only": {
            "description": "Resume from the attached version Release; do not dispatch packaging or attach assets",
            "required": False,
            "type": "boolean",
            "default": False,
        },
    }
    for key, description in (
        ("clients_run_attempt", "Exact run attempt for clients_run_id"),
        ("clients_artifact_id", "Exact bundle artifact ID for clients_run_id"),
    ):
        expected_inputs[key] = {"description": description, "required": False, "type": "string", "default": ""}
    assert scope.triggers(workflow)["workflow_dispatch"]["inputs"] == expected_inputs
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {"group": "release-desktop", "cancel-in-progress": False, "queue": "max"}


def test_exact_job_guards_needs_and_permissions() -> None:
    current = jobs()
    assert set(current) == {"admit", "dispatch", "publish"}
    expected = {
        "admit": (GUARD, {"contents": "read", "actions": "read"}, []),
        "dispatch": (WRITE_GUARD, {"contents": "read", "actions": "write"}, ["admit"]),
        "publish": (WRITE_GUARD, {"contents": "write", "actions": "read"}, ["admit", "dispatch"]),
    }
    for name, (condition, permissions, needs) in expected.items():
        assert current[name]["if"] == condition
        assert current[name]["permissions"] == permissions
        assert current[name].get("needs", []) == needs
        assert current[name]["runs-on"] == "ubuntu-24.04"
    assert current["publish"]["timeout-minutes"] == 360
    assert current["admit"]["outputs"] == {
        "source_sha": "${{ steps.admit.outputs.source_sha }}",
        "short_sha": "${{ steps.admit.outputs.short_sha }}",
        "version": "${{ steps.admit.outputs.version }}",
    }
    assert current["dispatch"]["outputs"] == {"run_id": "${{ steps.dispatch.outputs.run_id }}"}


@pytest.mark.parametrize(
    "mutation",
    ["dispatch-guard", "publish-needs-guard", "attach-name", "admit-write", "publish-actions-write", "push-trigger"],
)
def test_release_permission_policy_rejects_every_escape(mutation: str) -> None:
    changed = copy.deepcopy(document())
    if mutation == "dispatch-guard":
        changed["jobs"]["dispatch"]["if"] = GUARD
    elif mutation == "publish-needs-guard":
        changed["jobs"]["publish"]["if"] = WRITE_GUARD + " && needs.dispatch.outputs.run_id != ''"
    elif mutation == "attach-name":
        changed["jobs"]["attach"] = changed["jobs"].pop("publish")
    elif mutation == "admit-write":
        changed["jobs"]["admit"]["permissions"]["contents"] = "write"
    elif mutation == "publish-actions-write":
        changed["jobs"]["publish"]["permissions"]["actions"] = "write"
    else:
        changed["on"] = {"push": {}}
    assert scope.job_permission_offenders(changed, WORKFLOW), mutation


def test_real_tree_policy_action_pins_and_run_script_shape() -> None:
    text = workflow_path().read_text(encoding="utf-8")
    assert scope.gate_scope_offenders(scope.tree_documents()) == []
    assert unpinned_uses_offenders_in(text, WORKFLOW) == []
    uses = [step["uses"] for job in jobs().values() for step in job["steps"] if "uses" in step]
    assert uses
    assert set(uses) == {CHECKOUT, SETUP_UV}
    for job in jobs().values():
        for step in job["steps"]:
            if isinstance(step.get("run"), str):
                assert "${{" not in step["run"]
                assert step["run"].startswith("set -euo pipefail\n")
            if step.get("uses") == CHECKOUT:
                assert step["with"] == {"fetch-depth": 0, "persist-credentials": False}


def _execute(script: str, tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "step.sh"
    path.write_text(script, encoding="utf-8")
    output = tmp_path / "output.txt"
    complete = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(output), **env}
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(path)],
        env=complete,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_history_is_checked_during_read_only_admission() -> None:
    step = step_named("admit", "Check published changelog history before packaging")
    assert "--check-history" in step["run"] and "if" not in step
    assert step["env"]["SOURCE_SHA"] == "${{ steps.admit.outputs.source_sha }}"
    assert "secrets." not in str(step)


def test_publish_empty_run_gate_exits_successfully_before_checkout(tmp_path: Path) -> None:
    gate = step_named("publish", "Select the existing or newly dispatched clients run")
    publish = jobs()["publish"]
    assert publish["steps"][0] == gate
    assert "uses" not in gate
    result = _execute(gate["run"], tmp_path, {"CLIENTS_RUN_ID": "", "DISPATCH_RUN_ID": "", "MIRROR_ONLY": "false"})
    assert result.returncode == 0, result.stderr
    assert "nothing to attach" in result.stdout
    assert (tmp_path / "output.txt").read_text(encoding="utf-8") == "run_id=\nmirror=no\n"
    for step in publish["steps"][1:]:
        condition = "steps.gate.outputs.run_id != ''" if "desktop_release.py" in step.get("run", "") else (
            "steps.gate.outputs.mirror == 'yes'"
        )
        assert step.get("if") == condition


def test_publish_gate_prefers_an_existing_clients_run_id(tmp_path: Path) -> None:
    gate = step_named("publish", "Select the existing or newly dispatched clients run")
    result = _execute(gate["run"], tmp_path, {"CLIENTS_RUN_ID": "765", "DISPATCH_RUN_ID": "999", "MIRROR_ONLY": "false"})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text(encoding="utf-8") == "run_id=765\nmirror=yes\n"


def test_dispatch_resume_gate_does_not_invoke_the_script(tmp_path: Path) -> None:
    gate = step_named("dispatch", "Skip dispatch when resuming existing release evidence")
    dispatch = jobs()["dispatch"]
    assert dispatch["steps"][0] == gate
    result = _execute(gate["run"], tmp_path, {"CLIENTS_RUN_ID": "765", "MIRROR_ONLY": "false"})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text(encoding="utf-8") == "new_run=no\n"
    assert "already supplied" in result.stdout
    for step in dispatch["steps"][1:]:
        assert step.get("if") == "steps.gate.outputs.new_run == 'yes'"


def test_explicit_macos_signing_is_forwarded_to_all_release_checks() -> None:
    for job_name, command in (("admit", "admit"), ("dispatch", "dispatch"), ("publish", "publish")):
        (step,) = [step for step in jobs()[job_name]["steps"] if "desktop_release.py" in step.get("run", "")]
        assert step["env"]["MACOS_SIGNING"] == "${{ inputs.macos_signing }}"
        assert f"{command} " in step["run"] or f"args=({command} " in step["run"]
        assert '--macos-signing "${MACOS_SIGNING}"' in step["run"]


def test_mirror_is_last_after_attach_and_only_it_receives_r2_secrets() -> None:
    steps = jobs()["publish"]["steps"]
    attach = step_named("publish", "Verify packaging evidence and attach immutable release assets")
    mirror = step_named("publish", "Mirror verified stable desktop assets and manifests")
    assert steps.index(attach) < steps.index(mirror) == len(steps) - 1
    assert "always()" not in mirror["if"]
    assert "desktop_mirror.py" in mirror["run"]
    assert {key for key in mirror["env"] if key.startswith("R2_")} == {
        "R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
    }
    assert all("secrets." not in str(step) for job in jobs().values() for step in job["steps"] if step != mirror)


def test_mirror_only_skips_packaging_and_attachment(tmp_path: Path) -> None:
    dispatch = step_named("dispatch", "Skip dispatch when resuming existing release evidence")
    result = _execute(dispatch["run"], tmp_path, {"CLIENTS_RUN_ID": "", "MIRROR_ONLY": "true"})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text(encoding="utf-8") == "new_run=no\n"
    gate = step_named("publish", "Select the existing or newly dispatched clients run")
    result = _execute(gate["run"], tmp_path, {"CLIENTS_RUN_ID": "", "DISPATCH_RUN_ID": "", "MIRROR_ONLY": "true"})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output.txt").read_text(encoding="utf-8").endswith("run_id=\nmirror=yes\n")
    assert step_named("publish", "Verify packaging evidence and attach immutable release assets")["if"] == (
        "steps.gate.outputs.run_id != ''"
    )


def test_packaging_wait_runs_before_the_shared_publication_lock() -> None:
    dispatch = step_named("dispatch", "Dispatch stable desktop packaging")
    assert '--wait' in dispatch["run"]
    assert "concurrency" not in jobs()["dispatch"]
    assert jobs()["publish"]["concurrency"] == {
        "group": "mobe-r2-publication", "cancel-in-progress": False, "queue": "max",
    }
    source = workflow_path().parents[2] / "scripts" / "ci" / "desktop_release.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    constants = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert jobs()["dispatch"]["timeout-minutes"] * 60 == constants["ACTIVE_MAX_POLLS"] * constants["POLL_SECONDS"]
    assert '--macos-signing "${MACOS_SIGNING}"' in step_named(
        "publish", "Mirror verified stable desktop assets and manifests",
    )["run"]


def test_resume_requires_the_exact_attempt_and_artifact_id(tmp_path: Path) -> None:
    admit = step_named("admit", "Verify version, stable wheels, and release admission")
    assert admit["env"]["CLIENTS_RUN_ATTEMPT"] == "${{ inputs.clients_run_attempt }}"
    assert admit["env"]["CLIENTS_ARTIFACT_ID"] == "${{ inputs.clients_artifact_id }}"
    env = {"TAG": "v0.5.6", "DRY_RUN": "false", "MACOS_SIGNING": "formal", "MIRROR_ONLY": "false",
           "CLIENTS_RUN_ID": "765", "CLIENTS_RUN_ATTEMPT": "", "CLIENTS_ARTIFACT_ID": "456"}
    result = _execute(admit["run"], tmp_path, env)
    assert result.returncode == 1
    assert "exact packaging receipt" in result.stderr
    attach = step_named("publish", "Verify packaging evidence and attach immutable release assets")
    assert '--run-attempt "${CLIENTS_RUN_ATTEMPT}"' in attach["run"]
    assert '--artifact-id "${CLIENTS_ARTIFACT_ID}"' in attach["run"]


def test_desktop_publisher_does_not_read_a_packaging_release() -> None:
    source = (Path(__file__).resolve().parents[4] / "scripts/ci/desktop_release.py").read_text(encoding="utf-8")
    assert "download_client_bundle" in source
    assert "clients-stable-" not in source
