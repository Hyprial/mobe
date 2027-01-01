"""Verify the product inventory and release-only trigger independently of product results."""

from hashlib import sha256
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github/workflows/project-release.yml"
INVENTORY = ROOT / "contract/e2e/product-cases.json"


def test_agent_gateway_is_verified_before_install_and_scoped_to_agent_or_full_runs():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["acceptance"]["steps"]
    [gateway] = [step for step in steps if "magpie.download" in step.get("run", "")]
    [run] = [step for step in steps if "scripts.ci.project_release run" in step.get("run", "")]
    assert steps.index(gateway) < steps.index(run)
    assert gateway["if"] == "inputs.suite == '3179' || inputs.suite == 'all' || github.event_name == 'schedule'"
    script = gateway["run"]
    assert "set -euo pipefail" in script
    assert script.index("curl -fsSL") < script.index("shasum -a 256 -c -") < script.index("install -m 700")


def test_product_tests_are_daily_or_explicit_and_read_only():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"schedule", "workflow_dispatch"}
    assert workflow["on"]["schedule"] == [{"cron": "0 0 * * *"}]
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"sha", "suite", "manifest", "managed_pair"}
    assert inputs["managed_pair"]["default"] == "false"
    assert inputs["suite"]["default"] == "all"
    assert inputs["suite"]["options"] == ["all", *map(str, range(3175, 3183))]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    for job in workflow["jobs"].values():
        assert "refs/heads/dev" in job["if"] and "Hyprial/mobe" in job["if"]
        assert "permissions" not in job and "environment" not in job
    assert "secrets." not in WORKFLOW.read_text()
    assert "project-release" not in (WORKFLOW.parent / "gate.yml").read_text()


def test_two_account_suites_prepare_one_relay_and_pi_even_with_prebuilt_packages():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["acceptance"]["steps"]
    [relay] = [step for step in steps if "mobe-tailcat-labrelay" in step.get("run", "")]
    [pi] = [step for step in steps if "pi-coding-agent@" in step.get("run", "")]
    [run] = [step for step in steps if "scripts.ci.project_release run" in step.get("run", "")]
    [install] = [step for step in steps if "project_release install" in step.get("run", "")]
    planned, existing = [s for s in steps if s.get("uses", "").startswith("actions/setup-go@")]
    assert steps.index(planned) < steps.index(existing) < steps.index(install)
    assert planned["if"] == "steps.plan.outputs.go != ''"
    assert planned["with"]["go-version"] == "${{ steps.plan.outputs.go }}"
    assert existing["with"]["go-version-file"] == "sidecar/mobe-tailcat/go.mod"
    assert existing["if"] == (
        "steps.plan.outputs.build == 'false' && (github.event_name == 'schedule' || "
        "inputs.suite == 'all' || inputs.suite == '3176' || inputs.suite == '3177' || "
        "inputs.suite == '3180' || inputs.suite == '3181')"
    )
    assert "product-release/tools/bin/mobe-tailcat-labrelay" in relay["run"]
    assert "@earendil-works/pi-coding-agent@1.11.0" in pi["run"]
    assert '--prefix "$RUNNER_TEMP/product-release/tools"' in pi["run"]
    assert pi["if"] == relay["if"] + " || inputs.suite == '3175' || inputs.suite == '3180'"
    for step in (relay, pi):
        assert steps.index(install) < steps.index(step) < steps.index(run)
        assert "hashFiles(format('contract/e2e/product/suite_{0}.py', inputs.suite)) != ''" in step["if"]
        assert "inputs.suite == 'all'" in step["if"]
        assert "github.event_name == 'schedule'" in step["if"]


def test_inventory_keeps_every_requirement_in_its_assigned_module():
    catalog = json.loads(INVENTORY.read_text())
    assert catalog["requirements"] == 3114 and catalog["decisions"] == 3139
    assert catalog["version"] == "0.5.7"
    assert catalog["collaboration"]["also"] == ["section-2", "section-7"]
    rows = []
    items = {}
    for group in catalog["groups"]:
        for section in group["sections"]:
            for case in section["cases"]:
                rows.append(f"{group['issue']}|{section['section']}|{case['id']}")
                items[case["id"]] = case
    assert len(rows) == len(items) == 239
    assert sum(len(g["sections"]) for g in catalog["groups"]) == 34
    digest = sha256("\n".join(sorted(rows)).encode()).hexdigest()
    assert digest == "3142d9c374ba69cc34dcf6d6ba705035a004a5f48ab54836c00734da0eb96047"
    assert items["F33.01"]["also"] == ["57.6"]
    assert items["F33.02"]["also"] == ["57.7"]
    assert items["F01.05"]["also"] == ["ios"]
    assert items["G22"]["also"] == ["leave", "remove", "rejoin", "loss-of-org"]


def test_manual_checklist_points_to_real_ids_and_keeps_the_change_review():
    inventory = json.loads(INVENTORY.read_text())
    ids = {
        c["id"] for g in inventory["groups"] for s in g["sections"] for c in s["cases"]
    }
    ids.add(inventory["collaboration"]["id"])
    daily_ids = {code for row in inventory["daily"] for code in row["ids"]}
    for group in inventory["groups"]:
        group_ids = {c["id"] for s in group["sections"] for c in s["cases"]}
        assert daily_ids & group_ids
        assert daily_ids.isdisjoint(group["deferred"])
    for row in inventory["daily"][:-1]:
        if "issue" in row:
            assert row["issue"] == 2103 and not row["ids"]
            continue
        assert row["ids"] and not set(row["ids"]) - ids
    assert inventory["daily"][-1]["ids"] == []


def test_daily_057_uses_confirmed_paths_from_issue_3139():
    daily = json.loads(INVENTORY.read_text())["daily"]
    actions = {code: row["action"] for row in daily for code in row["ids"]}
    assert not {"G03", "F20.02"}.intersection(actions)
    assert "组织所有者建群" in actions["G01"]
    assert "群主直接添加" in actions["G06"]
    for code in ("G22", "F29.02"):
        assert "隐藏群聊" in actions[code]
        assert "仅能看到本次加入后的消息" in actions[code]
    assert "iOS 真机" in actions["F01.05"]
    assert "撤权" in actions["F20.05"]
    assert "在途" in actions["F20.06"]
    assert "下架" in actions["F24.04"] and "F24.05" not in actions
    assert "只有 B 已读" in actions["F27.08"]
    assert actions["F15.05"] != actions["F17.07"]


def test_daily_keeps_the_handoffs_and_safety_checks_from_issue_3200():
    daily = json.loads(INVENTORY.read_text())["daily"]
    actions = {code: row["action"] for row in daily for code in row["ids"]}
    assert "默认停止" in actions["F33.02"] and "手动启动" in actions["F33.02"]
    assert "取消" in actions["F02.06"]
    assert "顶级组织" in actions["F05.04"]
    assert "重新加入" in actions["F08.03"]
    assert "并发" in actions["G07"] and "免刷新" in actions["G08"]
    assert "第 4 条" in actions["G22"]
    assert "三人普通协作" in actions["team"]
    assert "从界面创建" in actions["F17.01"]
    assert [row["issue"] for row in daily if "issue" in row] == [2103]
