"""Regression tests for incomplete, skipped, late and mixed package evidence."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.ci.project_release import catalog, execute, report

from tests.tooling.ci.project_release.devices.samples import (
    metadata,
    receipts,
    with_adapters,
)

SHA = "c" * 40
BATCH = "d" * 64
SAMPLE = catalog.Case(
    3175,
    "F32.01",
    "外观",
    "gui/tests/acceptance/product/appearance.mjs",
    catalog.DEFAULT_CHECKS,
)
JOB = {
    "sha": SHA,
    "batch": BATCH,
    "token": "one",
    "cases": {SAMPLE.code: list(SAMPLE.checks)},
}
GOOD = {"status": "PASS", "checks": dict.fromkeys(SAMPLE.checks, "PASS")}


def test_catalog_and_single_group_are_separate():
    assert len(catalog.load("all")) == 240
    members = catalog.load("3177")
    assert len(members) == 28 and all(c.issue == 3177 for c in members)
    with pytest.raises(ValueError):
        catalog.load("team")


@pytest.mark.parametrize(
    "bad",
    [
        "../a.py",
        "contract/e2e/product/../../x.py",
        "/tmp/file.py",
        "contract/e2e/product/test.py;env",
        "docs/spec.py",
        "gui/tests/acceptance/product/a.mjs",
    ],
)
def test_only_existing_adapters_inside_product_directories(tmp_path, bad):
    with pytest.raises(ValueError):
        catalog.registered(bad, tmp_path)


def test_deletion_or_duplicate_cannot_hide_a_requirement(tmp_path):
    path = tmp_path / "catalog.json"
    doc = json.loads(catalog.SOURCE.read_text())
    cases = doc["groups"][0]["sections"][0]["cases"]
    cases.pop()
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="incomplete"):
        catalog.load("3175", path)
    cases.append(cases[0])
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="duplicate"):
        catalog.load("all", path)


def payload():
    return {
        "token": JOB["token"],
        "sha": SHA,
        "batch": BATCH,
        "results": {SAMPLE.code: GOOD["checks"].copy()},
    }


@pytest.mark.parametrize(
    "change",
    [
        {"token": "old"},
        {"sha": "a" * 40},
        {"batch": "b" * 64},
        {"results": {}},
        {"results": {"F32.01": {"action": "PASS"}}},
        {"results": {"F32.01": {**GOOD["checks"], "action": "SKIP"}}},
        {"results": {"F32.01": {**GOOD["checks"], "action": True}}},
        {"results": {"F32.01": GOOD["checks"], "G01": GOOD["checks"]}},
    ],
)
def test_evidence_matches_invocation_and_all_assertions(tmp_path, change):
    output = tmp_path / "result.json"
    output.write_text(json.dumps({**payload(), **change}))
    with pytest.raises(ValueError):
        execute.decode(output, JOB)


def test_duplicate_json_key_cannot_overwrite_a_failure(tmp_path):
    path = tmp_path / "result.json"
    path.write_text(
        json.dumps(payload()).replace('"action":', '"action":"FAIL","action":')
    )
    with pytest.raises(ValueError, match="duplicate"):
        execute.decode(path, JOB)


def test_failure_cannot_be_hidden_by_a_missing_assertion(tmp_path):
    path = tmp_path / "result.json"
    body = payload()
    body["results"][SAMPLE.code].update(action="FAIL", outcome="BLOCKED")
    path.write_text(json.dumps(body))
    assert execute.decode(path, JOB)[SAMPLE.code]["status"] == "FAIL"


@pytest.mark.parametrize("baseline,expected", [("FAIL", "FAIL"), ("PASS", "BLOCKED")])
def test_unavailable_revocation_preserves_f07_03_history_verdict(tmp_path, baseline, expected):
    case = next(c for c in catalog.load("3178") if c.code == "F07.03")
    job = {**JOB, "cases": {case.code: list(case.checks)}}
    checks = dict.fromkeys(case.checks, "PASS")
    checks["history-before"] = baseline
    for key in ("recovery", "history-kept", "denial", "zero-writes"):
        checks[key] = "BLOCKED"
    path = tmp_path / "result.json"
    path.write_text(json.dumps({**payload(), "results": {case.code: checks}}))

    assert execute.decode(path, job)[case.code] == {"status": expected, "checks": checks}


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("ok", "PASS"),
        ("NOT_RUN", "BLOCKED"),
        ("skipped", "BLOCKED"),
        ("timeout", "BLOCKED"),
        ("exit", "BLOCKED"),
        ("missing", "BLOCKED"),
    ],
)
def test_an_exit_code_or_skip_is_not_evidence(tmp_path, monkeypatch, mode, expected):
    def process(args, *, env, stdout, **kwargs):
        assert (
            "GH_TOKEN" not in env
            and "GITHUB_TOKEN" not in env
            and "GITHUB_OUTPUT" not in env
        )
        assert kwargs.get("shell") is not True
        if mode == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        request = json.loads(env["MOBE_PRODUCT_REQUEST"])
        if mode != "missing":
            Path(env["MOBE_PRODUCT_RESULTS"]).write_text(
                json.dumps({**payload(), "token": request["token"]})
            )
        stdout.write(mode.encode())
        return subprocess.CompletedProcess(args, int(mode == "exit"))

    monkeypatch.setenv("GH_TOKEN", "never-propagate")
    monkeypatch.setattr(execute.subprocess, "run", process)
    assert (
        execute.run_file(SAMPLE.test, [SAMPLE], SHA, BATCH, tmp_path)[SAMPLE.code][
            "status"
        ]
        == expected
    )


def test_real_python_adapter_is_invoked_in_isolation(tmp_path, monkeypatch):
    case = replace(SAMPLE, test="contract/e2e/product/example.py")
    path = tmp_path / case.test
    path.parent.mkdir(parents=True)
    path.write_text("""import os,json,pathlib
request = json.loads(os.environ['MOBE_PRODUCT_REQUEST'])
checks = request.pop('cases')
assert 'GH_TOKEN' not in os.environ
results = {name: dict.fromkeys(keys, 'PASS') for name, keys in checks.items()}
pathlib.Path(os.environ['MOBE_PRODUCT_RESULTS']).write_text(json.dumps({**request,'results':results}))
""")
    monkeypatch.setattr(execute, "ROOT", tmp_path)
    monkeypatch.setattr(execute, "python_executable", lambda: sys.executable)
    assert execute.run_file(case.test, [case], SHA, BATCH, tmp_path) == {
        case.code: GOOD
    }


def complete_suite():
    cases = [replace(c, test=SAMPLE.test) for c in catalog.load("all")]
    results = {
        c.code: {"status": "PASS", "checks": dict.fromkeys(c.checks, "PASS")}
        for c in cases
        if c.scope != "deferred"
    }
    return with_adapters(cases), results


def test_full_verdict_compares_coverage_to_inventory_and_team():
    info = {
        "suite": "all",
        "version": "0.5.7",
        "gate": 9,
        "track": "stable",
        "installed": {"file": "a.whl", "sha256": "0" * 64, "source": SHA},
        "sha": SHA,
        "batch": BATCH,
        "parts": {
            "clients": {"run": "10/2", "digest": "test"},
            "ios": {"run": "11/1", "build": "7.1"},
            "wheels": {"run": "12/1", "digest": "test"},
        },
    }
    selected, good = complete_suite()
    info.update(metadata())
    devices = receipts(selected, info)
    assert report.evaluate(selected, good, info, True)["verdict"] == "BLOCKED"
    assert (
        report.evaluate(selected, good, info, True, devices=devices)["verdict"]
        == "READY_FOR_MANUAL_TEST"
    )
    for tweak in [
        {"suite": "3175"},
        {"track": "diagnostic"},
        {"version": "0.5.6.3"},
        {"gate": None},
        {"parts": {}},
        {"installed": None},
        {"installed": {"source": "d" * 40}},
    ]:
        assert (
            report.evaluate(selected, good, {**info, **tweak}, True, devices=devices)[
                "verdict"
            ]
            == "BLOCKED"
        )
    assert (
        report.evaluate(selected, good, info, False, devices=devices)["verdict"]
        == "BLOCKED"
    )
    no_deferred_tests = [
        replace(c, test=None) if c.scope == "deferred" else c for c in selected
    ]
    assert (
        report.evaluate(no_deferred_tests, good, info, True, devices=devices)["verdict"]
        == "READY_FOR_MANUAL_TEST"
    )
    for status in ("FAIL", "BLOCKED"):
        evidence = {**good, "F27.08": {"status": status}}
        outcome = report.evaluate(selected, evidence, info, True, devices=devices)
        assert outcome["e2e"] == outcome["verdict"] == "BLOCKED"
    missing = report.evaluate(
        [replace(c, test=None) if c.code == "G22" else c for c in selected],
        {k: v for k, v in good.items() if k not in {"G22", "team"}},
        info,
        True,
        devices=devices,
    )
    assert missing["cases"]["G22"]["status"] == "MISSING"
    assert missing["cases"]["team"]["status"] == "NOT_RUN"
    assert missing["verdict"] == "BLOCKED"
    assert "| 合计 | 183 | 182 | 182 | 0 | 0 | 1 | 0 |" in report.markdown(missing)
    with pytest.raises(ValueError):
        report.evaluate(
            selected, {**good, "unknown": GOOD}, info, True, devices=devices
        )
    with pytest.raises(ValueError):
        report.evaluate(selected, {"team": {"status": "PASS"}}, info, True)


@pytest.fixture
def release_cli(tmp_path, monkeypatch):
    from scripts.ci.project_release import __main__ as cli

    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_RUN_ID", "37")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    for name in ["PRODUCT_SUITE", "PRODUCT_MANIFEST", "TARGET_SHA"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        cli.source, "select_target", lambda *_: {"sha": SHA, "version": "0.5.7"}
    )
    return cli


def _plan_outputs(cli, work):
    cli.plan(work)
    return dict(line.split("=", 1) for line in (work / "outputs").read_text().splitlines())


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_manual_catchup_uses_the_same_daily_source_as_schedule(
    tmp_path, monkeypatch, event, release_cli
):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setattr(release_cli.source, "daily_manifest", lambda *_: {"track": "internal"})
    monkeypatch.setattr(release_cli.packages, "acquire", lambda work, identity, refs: refs)
    monkeypatch.setattr(
        release_cli.source, "git", lambda *_: pytest.fail("must not rebuild a matching batch")
    )
    outputs = _plan_outputs(release_cli, tmp_path)
    assert release_cli.read(tmp_path / "report/identity.json")["track"] == "internal"
    assert outputs["build"] == "false"
    assert outputs["go"] == ""


def test_diagnostic_relay_uses_the_selected_product_go_version(tmp_path, monkeypatch, release_cli):
    monkeypatch.setenv("PRODUCT_SUITE", "3178")
    calls = []

    def git(*args):
        calls.append(args)
        return "go 1.26.2\n"

    monkeypatch.setattr(release_cli.source, "git", git)
    outputs = _plan_outputs(release_cli, tmp_path)
    assert calls[0] == ("show", f"{SHA}:sidecar/mobe-tailcat/go.mod")
    assert outputs["build"] == "true"
    assert outputs["go"] == "1.26.2"


@pytest.mark.parametrize("suite", ["3178", "3179", "3180", "3181", "3182", "all"])
def test_existing_package_plans_go_only_for_the_conversation_and_agent_relay(
    tmp_path, monkeypatch, suite, release_cli
):
    refs = {"track": "internal", "wheels": "1/1", "clients": "2/1", "ios": "3/1"}
    monkeypatch.setenv("TARGET_SHA", SHA)
    monkeypatch.setenv("PRODUCT_SUITE", suite)
    monkeypatch.setenv("PRODUCT_MANIFEST", json.dumps(refs))
    monkeypatch.setattr(release_cli.packages, "acquire", lambda *_: {"track": "internal"})
    monkeypatch.setattr(release_cli.source, "git", lambda *_: pytest.fail("must not build the product"))
    outputs = _plan_outputs(release_cli, tmp_path)
    assert outputs["build"] == "false"
    mod = (catalog.ROOT / "sidecar/mobe-tailcat/go.mod").read_text()
    version = next(line.split()[1] for line in mod.splitlines() if line.startswith("go "))
    assert outputs["go"] == (version if suite in {"3178", "3179"} else "")


def test_daily_handoff_links_to_fixed_package_and_never_checks_for_product():
    info = {
        "run": "55",
        "attempt": "3",
        "sha": SHA,
        "batch": BATCH,
        "track": "stable",
        "installed": {"version": "0.5.7", "file": "a.whl", "sha256": "a" * 64},
        "parts": {
            "ios": {"run": "48/3", "marketing_version": "0.5.7", "build": "42.3"},
            "clients": {"run": "54/2", "artifact": 8, "files": {"mac.dmg": "c" * 64}},
        },
    }
    report_data = {
        "identity": info,
        "e2e": "BLOCKED",
        "verdict": "BLOCKED",
        "blockers": ["pending"],
        "cases": {},
    }
    inventory = json.loads(catalog.SOURCE.read_text())
    sheet = report.daily(report_data, inventory)
    assert sheet.count("- [ ]") == len(inventory["daily"]) and "- [x]" not in sheet
    assert "- [ ] #2103 " in sheet and "二进制文件" in sheet
    assert "- [ ] `team`" in sheet and "三人普通协作" in sheet
    assert "iOS 真机" in sheet and "Android / iOS" not in sheet
    assert "/runs/54/artifacts/8" in sheet and "42.3" in sheet
    assert "c" * 64 in sheet and "仅供探索" in sheet


@pytest.mark.parametrize("track", ["diagnostic", "internal"])
def test_complete_daily_tests_can_pass_without_approving_an_rc(track):
    from scripts.ci.project_release import __main__ as cli

    selected, results = complete_suite()
    info = {
        "suite": "all",
        "version": "0.5.7",
        "track": track,
        "gate": 1,
        "sha": SHA,
        "batch": BATCH,
        "installed": {"source": SHA},
    }

    info.update(metadata())
    devices = receipts(selected, info)

    def evaluate(evidence=results, finished=True, **changes):
        return report.evaluate(
            selected, evidence, {**info, **changes}, finished, devices=devices
        )

    daily = evaluate()
    assert daily["e2e"] == "PASS" and daily["verdict"] == "BLOCKED"
    assert cli.status_code(daily) == 0
    for invalid in [
        evaluate({}),
        evaluate(finished=False),
        evaluate(gate=None),
        evaluate(batch=None),
        evaluate(track="stable", parts={}),
        evaluate(track="unknown"),
    ]:
        assert cli.status_code(invalid) == 1
