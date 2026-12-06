from tests.support.ci.ci_workflow_policy import WORKFLOW_DIR, workflow_text
from tests.support.ci_download.github_gate_policy import load, trigger_names, triggers


WORKFLOW = WORKFLOW_DIR / "release-install-scripts.yml"
PUBLISH_COMMAND = "uv run --no-project --python 3.12 python scripts/ci/publish_installers.py"
APPLY_CONDITION = "github.event_name == 'workflow_dispatch' && github.event.inputs.dry_run == 'false'"


def test_installer_workflow_is_manual_with_boolean_dry_run_default():
    workflow = load(workflow_text(WORKFLOW))
    assert trigger_names(workflow) == {"workflow_dispatch"}
    dry_run = triggers(workflow)["workflow_dispatch"]["inputs"]["dry_run"]
    assert dry_run["type"] == "boolean"
    assert dry_run["default"] is True


def test_installer_workflow_requires_explicit_apply_from_dev():
    job = load(workflow_text(WORKFLOW))["jobs"]["installers"]
    assert job["if"] == "github.ref == 'refs/heads/dev'"

    publisher_steps = [
        (line.strip().removeprefix(PUBLISH_COMMAND).strip(), step.get("if"))
        for step in job["steps"]
        for line in step.get("run", "").splitlines()
        if line.strip().startswith(PUBLISH_COMMAND)
    ]
    assert publisher_steps == [
        ("--dry-run", None),
        ("", APPLY_CONDITION),
        ("--check", f"always() && {APPLY_CONDITION}"),
    ]
