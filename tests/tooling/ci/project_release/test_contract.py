"""Verify the product inventory and release-only trigger independently of product results."""

from hashlib import sha256
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github/workflows/project-release.yml"
INVENTORY = ROOT / "contract/e2e/product-cases.json"


def test_product_tests_are_daily_or_explicit_and_read_only():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"schedule", "workflow_dispatch"}
    assert workflow["on"]["schedule"] == [{"cron": "0 0 * * *"}]
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"sha", "suite", "manifest"}
    assert inputs["suite"]["default"] == "all"
    assert inputs["suite"]["options"] == ["all", *map(str, range(3175, 3183))]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    for job in workflow["jobs"].values():
        assert "refs/heads/dev" in job["if"] and "Hyprial/mobe" in job["if"]
        assert "permissions" not in job and "environment" not in job
    assert "secrets." not in WORKFLOW.read_text()
    assert "project-release" not in (WORKFLOW.parent / "gate.yml").read_text()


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
    daily_ids = {code for row in inventory["daily"] for code in row["ids"]}
    for group in inventory["groups"]:
        group_ids = {c["id"] for s in group["sections"] for c in s["cases"]}
        assert daily_ids & group_ids
        assert daily_ids.isdisjoint(group["deferred"])
    for row in inventory["daily"][:-1]:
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
