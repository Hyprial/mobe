"""The packaging workflow uploads an attempt-bound artifact as its final output."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github/workflows/package-clients.yml"


def test_package_clients_has_no_github_release_writer() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert "release" not in workflow["jobs"]
    assert workflow["permissions"] == {"contents": "read"}
    for job in workflow["jobs"].values():
        assert job.get("permissions", {}).get("contents") != "write"
        assert not any("gh release" in step.get("run", "") for step in job["steps"])


def test_manifest_runs_fixed_dev_code_and_uploads_one_v2_bundle_for_its_attempt() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["jobs"]["admit"]["if"] == "github.ref == 'refs/heads/dev'"
    manifest = workflow["jobs"]["manifest"]
    assert "github.ref == 'refs/heads/dev'" in manifest["if"]
    assert manifest["env"]["SOURCE_SHA"] == "${{ needs.admit.outputs.source_sha }}"
    assert manifest["env"]["MOBE_CLIENT_BUNDLE_V2"] == "1"
    checkout, = [step for step in manifest["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    download, = [step for step in manifest["steps"] if step.get("uses", "").startswith("actions/download-artifact@")]
    assert download["with"]["pattern"] == "client-*"
    assert any("client_packaging_manifest.py combine" in step.get("run", "") for step in manifest["steps"])
    upload, = [step for step in manifest["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload == manifest["steps"][-1]
    assert upload["with"]["name"] == (
        "mobe-clients-${{ needs.admit.outputs.track }}-${{ needs.admit.outputs.short_sha }}-${{ github.run_attempt }}"
    )
    assert upload["with"]["retention-days"] == 14
    assert upload["with"]["if-no-files-found"] == "error"
    assert manifest["outputs"]["artifact_id"] == "${{ steps.upload.outputs.artifact-id }}"
