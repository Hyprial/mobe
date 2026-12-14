"""Policy assertions for .github/workflows/staging-org-network-e2e.yml.

Decision record (E2E-034 org network membership staging acceptance, 2026-12-11):
- Implements policy coverage for docs/design/org-network-staging-handoff-2026-12-11.md
  ("执行位置与证据", "账号形态与已知限制").
- Placed in tests/tooling/ci/execution/staging/ because
  tests/tooling/ci/execution/ is already at the 7-file structural limit.
- Pins manual dispatch only, dev-only staging environment, read-only token,
  dedicated concurrency group, no MOBE_STAGING_IMAP_JSON injection, secret
  scoping to the runner step only, sidecar/labrelay build from the dispatched
  SHA, uncredentialed Node 24 / locked GUI / Playwright Chromium prerequisites,
  and filtered evidence upload.
"""

from __future__ import annotations

from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

WORKFLOW = "staging-org-network-e2e.yml"
ACCOUNT_SECRET = "${{ secrets.MOBE_STAGING_ACCOUNTS_JSON }}"


def test_staging_org_network_workflow_shape_and_secret_scoping() -> None:
    tree = scope.tree_documents()
    assert WORKFLOW in tree
    workflow = tree[WORKFLOW]
    assert policy.triggers(workflow) == "workflow_dispatch"
    assert workflow["permissions"] == {"contents": "read"}
    assert not {"env", "secrets"} & workflow.keys()

    concurrency = workflow.get("concurrency")
    assert isinstance(concurrency, dict)
    assert concurrency.get("group") == "staging-org-network-e2e"
    assert concurrency.get("cancel-in-progress") is False

    (job,) = policy.jobs_of(workflow).values()
    assert job["environment"] == "staging"
    assert job["if"] == "github.ref == 'refs/heads/dev'"
    assert job["runs-on"] == "ubuntu-latest"
    assert not {"permissions", "env", "secrets", "continue-on-error"} & job.keys()

    raw_text = (policy.WORKFLOW_DIR / WORKFLOW).read_text(encoding="utf-8")
    assert "MOBE_STAGING_IMAP_JSON" not in raw_text

    steps = job["steps"]
    assert steps[0]["with"]["persist-credentials"] is False
    assert all("continue-on-error" not in step for step in steps)

    build_steps = [
        step for step in steps
        if isinstance(step.get("run"), str)
        and "./cmd/mobe-tailcat" in step["run"]
        and "./cmd/mobe-tailcat-labrelay" in step["run"]
    ]
    assert len(build_steps) == 1

    runner_indices = [
        idx for idx, step in enumerate(steps)
        if isinstance(step.get("run"), str)
        and "contract/e2e/run-org-network-membership.py" in step["run"]
    ]
    assert len(runner_indices) == 1
    runner_idx = runner_indices[0]
    runner_env = steps[runner_idx].get("env") or {}
    assert runner_env["MOBE_STAGING_ISSUER"] == "${{ vars.MOBE_STAGING_ISSUER }}"
    assert runner_env["MOBE_PROD_ISSUER"] == "${{ vars.MOBE_PROD_ISSUER }}"
    assert runner_env["MOBE_STAGING_ACCOUNTS_JSON"] == ACCOUNT_SECRET
    assert "MOBE_STAGING_IMAP_JSON" not in runner_env
    assert all(
        "secrets." not in str(step)
        for idx, step in enumerate(steps)
        if idx != runner_idx
    )

    node_steps = [
        (idx, step) for idx, step in enumerate(steps)
        if str(step.get("uses") or "").startswith("actions/setup-node@")
    ]
    assert len(node_steps) == 1
    node_idx, node = node_steps[0]
    assert node["uses"] == "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1"
    assert node["with"]["node-version"] == "24"
    assert node["with"]["package-manager-cache"] is False

    gui_install_steps = [
        (idx, step) for idx, step in enumerate(steps)
        if step.get("run") == "npm --prefix gui ci --no-audit --no-fund"
    ]
    assert len(gui_install_steps) == 1
    gui_idx, gui_install = gui_install_steps[0]
    assert isinstance(gui_install.get("timeout-minutes"), int)
    assert 0 < gui_install["timeout-minutes"] <= 10

    chromium_install_steps = [
        (idx, step) for idx, step in enumerate(steps)
        if step.get("run") == "node gui/node_modules/playwright-core/cli.js install --with-deps chromium"
    ]
    assert len(chromium_install_steps) == 1
    chromium_idx, chromium_install = chromium_install_steps[0]
    assert isinstance(chromium_install.get("timeout-minutes"), int)
    assert 0 < chromium_install["timeout-minutes"] <= 15
    gui_build_steps = [
        (idx, step) for idx, step in enumerate(steps)
        if step.get("run") == "npm --prefix gui run build"
    ]
    assert len(gui_build_steps) == 1
    gui_build_idx, gui_build = gui_build_steps[0]
    assert isinstance(gui_build.get("timeout-minutes"), int)
    assert 0 < gui_build["timeout-minutes"] <= 10
    assert node_idx < gui_idx < gui_build_idx < chromium_idx < runner_idx

    upload_steps = [
        step for step in steps
        if str(step.get("uses") or "").startswith("actions/upload-artifact@")
    ]
    assert len(upload_steps) == 1
    upload = upload_steps[0]
    assert upload.get("if") == "always()"
    assert isinstance(upload.get("timeout-minutes"), int) and upload["timeout-minutes"] > 0
    upload_path = str((upload.get("with") or {}).get("path") or "")
    assert "e2e-034-evidence" in upload_path

    assert policy.unpinned_action_offenders(workflow, WORKFLOW) == []
    assert scope.gate_scope_offenders(tree) == []
