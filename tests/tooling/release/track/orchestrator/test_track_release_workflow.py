"""Shape of track-release.yml and of the manifest binding in wheel-release.yml.

Rulings (2026-12-21, #1605): one daily internal schedule, nightly started by the
promoter, manual dispatches dry by default; a registered
actions: write exception for exactly this shape; wheel-release's publish job is
the only R2 writer, verifying the binding before mirroring desktop assets,
updating the wheels, and writing the manifest and pointer last.
"""
from __future__ import annotations

import copy
import re


from tests.support.ci.ci_workflow_policy import unpinned_uses_offenders_in
from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

WORKFLOWS = policy.gate_path().parent
TRACK_RELEASE = "track-release.yml"


def load(name: str) -> dict:
    return policy.load((WORKFLOWS / name).read_text(encoding="utf-8"))


def steps_of(document: dict, job: str) -> list[dict]:
    return policy.jobs_of(document)[job]["steps"]


FALLBACK = {"${{ inputs.track || 'internal' }}": "internal", "${{ inputs.dry_run || false }}": "false"}


def test_the_only_schedule_is_daily_and_releases_internal_for_real() -> None:
    document = load(TRACK_RELEASE)
    assert [row["cron"] for row in scope.triggers(document)["schedule"]] == ["50 15 * * *"]
    build = next(step for step in steps_of(document, "build") if step.get("id") == "build")
    commit = steps_of(document, "commit")[-1]
    assert FALLBACK[build["env"]["TRACK"]] == FALLBACK[commit["env"]["TRACK"]] == "internal"
    assert FALLBACK[build["env"]["DRY_RUN"]] == "false"
    text = (WORKFLOWS / TRACK_RELEASE).read_text(encoding="utf-8")
    assert "${{ inputs.track }}" not in text and "${{ inputs.dry_run }}" not in text
    crons = [path.name for path in WORKFLOWS.glob("*.yml") if '- cron: "50 15 * * *"' in path.read_text(encoding="utf-8")]
    assert crons == [TRACK_RELEASE]


def test_manual_runs_choose_internal_or_nightly_and_are_dry_by_default() -> None:
    document = load(TRACK_RELEASE)
    assert scope.trigger_names(document) == {"schedule", "workflow_dispatch"}
    inputs = scope.triggers(document)["workflow_dispatch"]["inputs"]
    assert inputs["track"]["options"] == ["internal", "nightly"]
    assert inputs["dry_run"]["default"] is True
    assert set(inputs) == {"track", "dry_run", "resume_run_id"}
    assert document["permissions"] == {"contents": "read"}
    assert document["concurrency"]["cancel-in-progress"] is False
    assert not any(scope.SECRET_CONTEXT.search(text) for text in scope.strings_of(document))
    assert unpinned_uses_offenders_in((WORKFLOWS / TRACK_RELEASE).read_text(encoding="utf-8")) == []


def test_the_manifest_is_uploaded_even_when_build_fails_and_commit_needs_a_complete_build() -> None:
    document = load(TRACK_RELEASE)
    jobs = policy.jobs_of(document)
    upload = next(step for step in jobs["build"]["steps"] if step.get("id") == "bundle")
    assert upload["if"] == "always() && steps.build.outputs.manifest == 'written'"
    name = upload["with"]["name"].replace("${{ inputs.track || 'internal' }}", "internal").replace("${{ github.run_attempt }}", "3")
    assert re.fullmatch(r"release-manifest-(internal|nightly)-([1-9][0-9]*)", name)
    assert jobs["commit"]["needs"] == "build"
    assert "needs.build.outputs.status == 'complete'" in jobs["commit"]["if"]
    assert "!inputs.dry_run" in jobs["commit"]["if"]


def test_the_registered_exception_holds_for_this_shape_only() -> None:
    document = load(TRACK_RELEASE)
    assert scope.job_permission_offenders(document, TRACK_RELEASE) == []
    mutations = {
        "push-added": lambda d: scope.triggers(d).update(push={}),
        "schedule-removed": lambda d: scope.triggers(d).pop("schedule"),
        "build-guard-widened": lambda d: d["jobs"]["build"].update({"if": "always()"}),
        "commit-guard-widened": lambda d: d["jobs"]["commit"].update({"if": "github.ref == 'refs/heads/dev'"}),
        "secret-referenced": lambda d: d["jobs"]["build"]["steps"][-1].update(env={"X": "${{ secrets.R2_BUCKET }}"}),
        "top-level-write": lambda d: d.update(permissions={"contents": "write"}),
        "other-job": lambda d: d["jobs"].update(publish=d["jobs"].pop("commit")),
    }
    for case, mutate in mutations.items():
        changed = copy.deepcopy(document)
        mutate(changed)
        assert scope.job_permission_offenders(changed, TRACK_RELEASE), case
    assert scope.job_permission_offenders(document, "other.yml")


def test_wheel_release_verifies_the_binding_before_its_first_write_and_publishes_it_last() -> None:
    document = load("wheel-release.yml")
    assert "release_manifest" in scope.triggers(document)["workflow_dispatch"]["inputs"]
    steps = steps_of(document, "publish")
    names = [step.get("name", "") for step in steps]
    verify = names.index("Verify the bound release manifest before any write")
    desktop = names.index("Publish and read back R2 desktop assets")
    wheels = names.index("Publish and read back R2 wheels")
    attach = names.index("Recheck track and attach the same bytes to GitHub Release")
    manifest = names.index("Publish the release manifest, then the track pointer")
    assert verify + 1 == desktop == wheels - 1
    assert wheels < attach < manifest == len(names) - 1
    for index in (verify, desktop, manifest):
        assert steps[index]["if"] == "inputs.release_manifest != ''"
        assert steps[index]["env"]["STAGED_ARTIFACT_ID"] == "${{ needs.admit.outputs.artifact_id }}"
    assert "if" not in steps[wheels]
    assert not steps[desktop].get("continue-on-error")
    assert "R2_SECRET_ACCESS_KEY" not in steps[verify]["env"]
    assert steps[desktop]["env"] == steps[verify]["env"] | steps[wheels]["env"]
    assert steps[desktop]["run"].endswith("python scripts/ci/track_desktop.py")
