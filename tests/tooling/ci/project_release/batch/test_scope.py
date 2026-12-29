"""Release decisions from #3139, independent of adapters and package approvals."""

from collections import Counter
from dataclasses import replace
import json

import pytest

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import catalog, execute, report
from tests.tooling.ci.project_release.devices.samples import receipts, with_adapters


def test_release_scope_by_module():
    cases = catalog.load("all")
    assert Counter(c.scope for c in cases) == {
        "full": 119,
        "partial": 64,
        "deferred": 56,
        "team": 1,
    }
    assert Counter(c.issue for c in cases if c.scope in ("full", "partial")) == {
        3175: 10,
        3176: 30,
        3177: 24,
        3178: 27,
        3179: 26,
        3180: 12,
        3181: 25,
        3182: 29,
    }
    tiers = {c.code: c.scope for c in cases}
    assert tiers["F27.08"] == tiers["F20.06"] == tiers["F01.05"] == "partial"
    assert tiers["F24.04"] == "full" and tiers["F24.05"] == "deferred"


@pytest.mark.parametrize("bad", ["swap", "duplicate", "absent", "other_group", "daily"])
def test_invalid_scope_fails_before_any_suite(tmp_path, bad):
    doc = json.loads(catalog.SOURCE.read_text())
    group = next(g for g in doc["groups"] if g["issue"] == 3181)
    if bad == "swap":
        group["partial"].remove("F27.08")
        group["partial"].append("F24.05")
        group["deferred"].remove("F24.05")
        group["deferred"].append("F27.08")
    elif bad == "duplicate":
        group["partial"].append("F27.08")
    elif bad == "absent":
        group["deferred"].remove("F24.05")
    elif bad == "other_group":
        group["partial"].append("F20.06")
    else:
        doc["daily"][0]["ids"].append("F24.05")
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(doc))
    for suite in ("all", "3175"):
        with pytest.raises(ValueError):
            catalog.load(suite, path)


def test_deferred_ids_never_reach_shared_adapter(tmp_path, monkeypatch):
    selected = []

    def capture(path, cases, sha, batch, work):
        selected.extend(case.code for case in cases)
        return {}

    monkeypatch.setattr(execute, "run_file", capture)
    (tmp_path / "report").mkdir()
    cases = [replace(c, test="common.py") for c in catalog.load("3181")]
    execute.run(cases, "a" * 40, "b" * 64, tmp_path)
    assert len(selected) == 25
    assert "F27.08" in selected and "F24.05" not in selected


@pytest.mark.parametrize("issue,ids", [(2103, ["F05.04"]), (2104, [])])
def test_safety_recheck_stays_separate_from_numbered_cases(tmp_path, issue, ids):
    doc = json.loads(catalog.SOURCE.read_text())
    task = next(t for t in doc["daily"] if t.get("issue") == 2103)
    task.update(issue=issue, ids=ids)
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="standalone daily issue"):
        catalog.load("all", path)


def test_full_run_writes_auditable_scope_and_fails_on_missing_evidence(
    tmp_path, monkeypatch
):
    folder = tmp_path / "report"
    folder.mkdir()
    inventory = json.loads(catalog.SOURCE.read_text())
    cli.save(folder / "product-cases.json", inventory)
    sha = "a" * 40
    info = {
        "suite": "all",
        "version": "0.5.7",
        "track": "stable",
        "sha": sha,
        "gate": 5,
        "batch": "b" * 64,
        "installed": {"source": sha, "file": "a.whl", "sha256": "c" * 64},
        "parts": {
            "clients": {"run": "1/1"},
            "wheels": {"run": "2/1"},
            "ios": {"run": "3/1", "build": "1"},
        },
        "run": "88",
        "attempt": "1",
        "catalog": catalog.digest(catalog.SOURCE),
    }
    cli.save(folder / "identity.json", info)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    cases = with_adapters([replace(c, test="adapter.py") for c in catalog.load("all")])
    info["controller"] = sha
    cli.save(folder / "identity.json", info)
    devices = receipts(cases, info)
    monkeypatch.setattr(catalog, "load", lambda suite: cases)
    requested = []

    def run_file(path, items, sha, batch, work):
        requested.extend(c.code for c in items)
        return {
            c.code: {"status": "PASS", "checks": dict.fromkeys(c.checks, "PASS")}
            for c in items
        }

    monkeypatch.setattr(execute, "run_file", run_file)
    cli.run(tmp_path)
    assert len(requested) == 184 and "team" in requested
    assert cli.summarize(tmp_path, devices=devices) == 0
    data = cli.read(folder / "verdict.json")
    assert len(data["cases"]) == 184 and data["cases"]["F27.08"]["scope"] == "partial"
    assert len(data["deferred"]) == 56 and "F24.05" in data["deferred"]
    assert "F24.05" not in data["cases"]
    assert data["verdict"] == "READY_FOR_MANUAL_TEST"
    summary = (folder / "summary.md").read_text()
    assert "| 合计 | 183 | 183 | 183 | 0 | 0 | 0 | 0 |" in summary
    assert "F24.05" in summary and "56" in summary
    daily = (folder / "daily.md").read_text()
    assert "183 / 183" in daily and "F27.08" in daily and "F20.06" in daily
    assert "F24.05" not in daily and "- [x]" not in daily
    results = cli.read(folder / "results.json")
    for key in ["F27.08", "team"]:
        without = {k: v for k, v in results.items() if k != key}
        missing = report.evaluate(cases, without, info, True, devices=devices)
        assert missing["verdict"] == "BLOCKED" and missing["e2e"] == "BLOCKED"
        assert missing["cases"][key]["status"] == "NOT_RUN"
        assert (
            report.evaluate(
                [c for c in cases if c.code != key],
                without,
                info,
                True,
                devices=devices,
            )["verdict"]
            == "BLOCKED"
        )
    swapped = [
        replace(c, scope="partial")
        if c.code == "F24.05"
        else replace(c, scope="deferred")
        if c.code == "F27.08"
        else c
        for c in cases
    ]
    results["F24.05"] = results.pop("F27.08")
    assert (
        report.evaluate(swapped, results, info, True, devices=devices)["verdict"]
        == "BLOCKED"
    )
