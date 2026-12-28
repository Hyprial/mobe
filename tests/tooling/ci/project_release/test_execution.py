"""Regression tests for incomplete, skipped, late and mixed package evidence."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.ci.project_release import catalog, execute, report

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


def test_full_verdict_compares_coverage_to_inventory_and_team():
    team = replace(SAMPLE, issue=3114, code="team")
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
    selected = [SAMPLE, team]
    good = {SAMPLE.code: GOOD, team.code: GOOD}
    assert (
        report.evaluate(selected, good, info, True)["verdict"]
        == "READY_FOR_MANUAL_TEST"
    )
    for tweak in [
        {"suite": "3175"},
        {"track": "diagnostic"},
        {"version": "0.5.6.3"},
        {"gate": None},
        {"parts": {}},
        {"installed": None},
    ]:
        assert (
            report.evaluate(selected, good, {**info, **tweak}, True)["verdict"]
            == "BLOCKED"
        )
    assert report.evaluate(selected, good, info, False)["verdict"] == "BLOCKED"
    missing = report.evaluate(
        [*selected, replace(SAMPLE, code="G22", test=None)],
        {SAMPLE.code: GOOD},
        info,
        True,
    )
    assert missing["cases"]["G22"]["status"] == "MISSING"
    assert missing["cases"]["team"]["status"] == "BLOCKED"
    assert missing["verdict"] == "BLOCKED"
    assert "| 合计 | 2 | 1 | 1 | 0 | 0 | 1 |" in report.markdown(missing)
    with pytest.raises(ValueError):
        report.evaluate(selected, {**good, "G22": GOOD}, info, True)
    with pytest.raises(ValueError):
        report.evaluate(selected, {"team": {"status": "PASS"}}, info, True)
