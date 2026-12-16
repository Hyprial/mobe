"""Exercise the full-suite comparison on small artifact trees."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.tooling.ci.windows.suite.test_run_waves import write_events, write_junit

FILE = "tests/a.py"


def _plan(root: Path, *, waves: list[list[str]] | None = None) -> Path:
    path = root / "windows-suite-plan" / "plan-manifest.json"
    path.parent.mkdir(parents=True)
    waves = waves or [[FILE]]
    files = [file for wave in waves for file in wave]
    path.write_text(json.dumps({
        "version": 1, "selection": "full", "suiteRequired": True,
        "requiredLegs": ["shard-0"], "shardCount": 1,
        "waves": [waves], "shards": [files], "totalFiles": len(files),
    }), encoding="utf-8")
    return path


def _case(name: str, outcome: str, phase: str = "call", exception: str = "builtins.ValueError", message: str = ""):
    xml = {"classname": "tests.a", "name": name, "outcome": outcome, "message": message}
    event: dict[str, object] = {"event": "end", "nodeid": f"{FILE}::{name}", "phase": phase, "outcome": outcome}
    if outcome in {"failed", "error"}:
        event["excinfo"] = {"type": exception, "message": message}
    return xml, event


def _run(root: Path, cases, *, status=None, attempt=1, wave=1, ledger=True):
    leg = root / "windows-suite-shard-0"
    results = leg / "suite-results"
    results.mkdir(parents=True, exist_ok=True)
    cases = list(cases)
    junit = f"shard-0-wave-{wave}-run-{attempt}.xml"
    write_junit(results / junit, [case[0] for case in cases])
    if ledger:
        directory = leg / "suite-ledger" / f"wave-{wave}-run-{attempt}"
        directory.mkdir(parents=True)
        write_events(directory / "gw0.jsonl", [
            {"event": "collect", "collected": len(cases), "errors": []},
            *(case[1] for case in cases),
        ])
    return {
        "wave": wave, "run": attempt, "junit": f"D:\\private-host\\{junit}",
        "status": status or ("failed" if any(case[0]["outcome"] != "passed" for case in cases) else "passed"),
    }


def _manifest(root: Path, runs, *, planned=(FILE,), status=None):
    results = root / "windows-suite-shard-0" / "suite-results"
    manifest = {
        "shard": 0, "tier": "2", "waveCount": len(planned), "runs": runs,
        "status": status or ("passed" if all(run["status"] == "passed" for run in runs) else "failed"),
        "selfCheck": {"passed": True}, "plannedFiles": list(planned), "reportedFiles": list(planned),
    }
    (results / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (results / "waves.log").write_text(f"WINDOWS_WAVES_DONE {json.dumps(manifest)}\n", encoding="utf-8")


def _compare(baseline, candidate, capsys):
    from scripts.ci.windows.compare_suite import main

    code = main(["--baseline", str(baseline), "--candidate", str(candidate)])
    stdout, stderr = capsys.readouterr()
    assert stderr == ""
    return code, json.loads(stdout), stdout


def _roots(tmp_path):
    baseline, candidate = tmp_path / "before", tmp_path / "after"
    for root in (baseline, candidate):
        _plan(root)
    return baseline, candidate


def test_complete_comparison_retains_reds_and_tracks_lost_and_newly_skipped(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    _manifest(baseline, [_run(baseline, [
        _case("test_same[parameter-private]", "failed", message="unsafe-acl private-host.example"),
        _case("test_changed", "failed"),
        _case("test_fixed", "failed"),
        _case("test_missing", "failed"),
        _case("test_skip", "passed"),
        _case("test_lost_pass", "passed"),
    ])])
    _manifest(candidate, [_run(candidate, [
        _case("test_same[parameter-private]", "failed", message="unsafe-acl in a different private directory"),
        _case("test_changed", "error", "teardown", "builtins.OSError", "WinError at line 987"),
        _case("test_fixed", "passed"),
        _case("test_new", "failed"),
        _case("test_skip", "skipped"),
    ])])

    code, result, stdout = _compare(baseline, candidate, capsys)
    assert code == 1
    assert result["complete"] is True
    assert result["red_counts"] == {"unchanged": 1, "fixed": 1, "changed": 1, "missing": 1, "new": 1}
    assert result["coverage_counts"] == {"newly_skipped": 1, "lost": 2}
    changed, = [row for row in result["red_deltas"] if row["kind"] == "changed"]
    assert changed["baseline"] == {"phase": "call", "exception": "builtins.ValueError", "category": "ValueError"}
    assert changed["candidate"] == {"phase": "teardown", "exception": "builtins.OSError", "category": "WinError"}
    assert len(changed["node_key"]) == 64
    for sensitive in (str(tmp_path), "tests/a.py", "private-host.example", "parameter-private", "line 987"):
        assert sensitive not in stdout


def test_missing_run_or_attempt_artifacts_are_incomplete(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    _manifest(baseline, [_run(baseline, [_case("test_missing", "failed")])])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == [{"kind": "missing-shard", "shard": 0}]
    assert result["red_counts"]["missing"] == 1 and result["red_counts"]["fixed"] == 0

    run = _run(candidate, [_case("test_missing", "passed")], ledger=False)
    _manifest(candidate, [run])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["red_counts"]["fixed"] == 0
    assert {issue["kind"] for issue in result["candidate"]["issues"]} >= {"missing-ledger"}

    (candidate / "windows-suite-shard-0/suite-results/shard-0-wave-1-run-1.xml").unlink()
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and result["red_counts"]["missing"] == 1
    assert {issue["kind"] for issue in result["candidate"]["issues"]} >= {"missing-junit"}


def test_comparison_retains_multiplicity_and_keeps_hard_states_separate(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    failed = _case("test_same", "failed")
    other_failure = _case("test_same", "failed", "call", "builtins.RuntimeError")
    error = _case("test_same", "error", "teardown", "builtins.OSError")
    _manifest(baseline, [
        _run(baseline, [failed, other_failure]),
        _run(baseline, [error], status="worker-crash", attempt=2),
    ], status="worker-crash")
    _manifest(candidate, [_run(candidate, [failed, error])])
    end_path = candidate / "windows-suite-shard-0/suite-ledger/wave-1-run-1/gw0.jsonl"
    write_events(end_path, [{"event": "collect", "collected": 1, "errors": []}, failed[1]])

    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == []
    assert "invalid-wave-evidence" not in {issue["kind"] for issue in result["baseline"]["issues"]}
    assert result["baseline"]["hard_states"] == [
        {"shard": 0, "wave": 1, "attempt": 2, "status": "worker-crash"},
    ]
    assert result["red_counts"] == {"unchanged": 1, "fixed": 0, "changed": 0, "missing": 2, "new": 0}
    missing = [row for row in result["red_deltas"] if row["kind"] == "missing"]
    assert sum(row["count"] for row in missing) == 2
    assert {row["baseline"]["exception"] for row in missing} == {"builtins.RuntimeError", "builtins.OSError"}


def test_complete_clean_candidate_is_success_and_unchanged_red_candidate_is_not(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    _manifest(baseline, [_run(baseline, [_case("test_case", "failed")])])
    _manifest(candidate, [_run(candidate, [_case("test_case", "passed")])])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 0 and result["complete"] and result["red_counts"]["fixed"] == 1
    code, result, _ = _compare(baseline, baseline, capsys)
    assert code == 1 and result["complete"] and result["red_counts"]["unchanged"] == 1


def test_equal_red_totals_do_not_hide_a_fixed_and_new_parameter_case(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    _manifest(baseline, [_run(baseline, [_case("test_case[one]", "failed"), _case("test_case[two]", "passed")])])
    _manifest(candidate, [_run(candidate, [_case("test_case[one]", "passed"), _case("test_case[two]", "failed")])])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 1 and result["complete"]
    assert result["red_counts"] == {"unchanged": 0, "fixed": 1, "changed": 0, "missing": 0, "new": 1}
    assert len({row["node_key"] for row in result["red_deltas"]}) == 2


@pytest.mark.parametrize(
    ("phase", "exception", "message"),
    [
        ("setup", "builtins.ValueError", "unsafe-acl"),
        ("call", "builtins.OSError", "unsafe-acl"),
        ("call", "builtins.ValueError", "TAILNET_STORAGE_UNSAFE"),
    ],
    ids=["phase", "exception", "category"],
)
def test_each_failure_signature_component_can_change(tmp_path, capsys, phase, exception, message):
    baseline, candidate = _roots(tmp_path)
    _manifest(baseline, [_run(baseline, [_case("test_case", "failed", message="unsafe-acl")])])
    _manifest(candidate, [_run(candidate, [_case("test_case", "failed", phase, exception, message)])])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 1 and result["complete"]
    assert result["red_counts"]["changed"] == 1


def test_unlisted_attempt_artifacts_are_incomplete(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_case", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])])
    _run(candidate, [case], attempt=2)
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == [{"kind": "unexpected-junit", "shard": 0, "count": 1}]


def test_missing_collected_case_is_incomplete_even_when_each_file_reported(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_case", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])])
    ledger = candidate / "windows-suite-shard-0/suite-ledger/wave-1-run-1/gw0.jsonl"
    write_events(ledger, [{"event": "collect", "collected": 2, "errors": []}, case[1]])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == [
        {"kind": "incomplete-collection", "attributed_cases": 1, "shard": 0, "wave": 1, "attempt": 1},
    ]


def test_synthetic_unreported_file_does_not_become_a_per_node_red(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_case", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])])
    write_junit(candidate / "windows-suite-shard-0/suite-results/unreported.xml", [
        {"classname": "mobe.ci.windows_watchdog", "name": "unreported::tests/a.py", "outcome": "error"},
    ])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["red_counts"]["new"] == 0
    assert result["candidate"]["issues"] == [{"kind": "synthetic-unreported", "shard": 0}]


@pytest.mark.parametrize("selection", ["targets", "arm-next"])
def test_non_full_input_cannot_be_comparable(tmp_path, capsys, selection):
    baseline, candidate = _roots(tmp_path)
    plan = candidate / "windows-suite-plan/plan-manifest.json"
    value = json.loads(plan.read_text(encoding="utf-8"))
    value["selection"] = selection
    plan.write_text(json.dumps(value), encoding="utf-8")
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == [{"kind": "not-full"}]
