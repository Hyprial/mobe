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


def _case(name: str, outcome: str, phase: str = "call", exception: str = "builtins.ValueError", message: str = "", *, file=FILE):
    xml = {"classname": file.removesuffix(".py").replace("/", "."), "name": name, "outcome": outcome, "message": message}
    event: dict[str, object] = {"event": "end", "nodeid": f"{file}::{name}", "phase": phase, "outcome": outcome}
    if outcome in {"failed", "error"}:
        event["excinfo"] = {"type": exception, "message": message}
    return xml, event


def _run(root: Path, cases, *, status=None, attempt=1, wave=1, ledger=True, collection_skips=()):
    leg = root / "windows-suite-shard-0"
    results = leg / "suite-results"
    results.mkdir(parents=True, exist_ok=True)
    cases = list(cases)
    junit = f"shard-0-wave-{wave}-run-{attempt}.xml"
    skips = [
        {"classname": "", "name": file.removesuffix(".py").replace("/", "."), "outcome": "skipped"}
        for file in collection_skips
    ]
    write_junit(results / junit, [case[0] for case in cases] + skips)
    if ledger:
        directory = leg / "suite-ledger" / f"wave-{wave}-run-{attempt}"
        directory.mkdir(parents=True)
        write_events(directory / "gw0.jsonl", [
            {"event": "collect", "collected": len(cases), "errors": []},
            *(case[1] for case in cases),
        ])
    has_red = any(case[0]["outcome"] in {"failed", "error"} for case in cases)
    return {
        "wave": wave, "run": attempt, "junit": f"D:\\private-host\\{junit}",
        "status": status or ("failed" if has_red else "passed"),
        "returncode": 5 if not cases and collection_skips else int(has_red),
    }


def _manifest(root: Path, runs, *, planned=(FILE,), status=None, wave_count=1):
    results = root / "windows-suite-shard-0" / "suite-results"
    manifest = {
        "shard": 0, "tier": "2", "waveCount": wave_count, "runs": runs,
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


@pytest.mark.parametrize(
    ("source", "hard_state"),
    [("crash", "worker-crash"), ("hang", "test-watchdog-timeout"), ("interceptor", "worker-self-terminated")],
)
def test_late_hard_evidence_overrides_clean_manifest(tmp_path, capsys, source, hard_state):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_ok", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])])
    ledger = candidate / "windows-suite-shard-0/suite-ledger/wave-1-run-1"
    if source == "crash":
        with (ledger / "gw0.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": "crash", "reason": "leak-timeout", "exit_code": 97}) + "\n")
    elif source == "hang":
        (ledger / "hang-gw0.txt").write_text("private-host.example\n", encoding="utf-8")
    else:
        write_events(ledger / "interceptor-hits.jsonl", [{"pid": 123}])
    code, result, stdout = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["hard_states"] == [{"shard": 0, "wave": 1, "attempt": 1, "status": hard_state}]
    assert result["candidate"]["observed"] == 1
    assert "private-host.example" not in stdout


@pytest.mark.parametrize("returncode", [None, True, "0", 1, 5, 97])
def test_invalid_or_contradictory_returncode_refuses_clean_manifest(tmp_path, capsys, returncode):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_ok", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    run = _run(candidate, [case])
    if returncode is None:
        del run["returncode"]
    else:
        run["returncode"] = returncode
    _manifest(candidate, [run])
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    kind = "attempt-status-mismatch" if type(returncode) is int else "invalid-returncode"
    assert {issue["kind"] for issue in result["candidate"]["issues"]} == {kind}


def test_retry_classifies_only_files_still_pending_after_hard_attempt(tmp_path, capsys):
    before, after = tmp_path / "before", tmp_path / "after"
    second_file = "tests/b.py"
    files = (FILE, second_file)
    for root in (before, after):
        _plan(root, waves=[list(files)])
    first, second = _case("test_a", "passed"), _case("test_b", "passed", file=second_file)
    _manifest(before, [_run(before, [first, second])], planned=files)
    aborted = _run(after, [first], status="controller-hang")
    aborted.update(returncode=1, details=["forced:controller-hang"])
    resumed = _run(after, [second], attempt=2)
    _manifest(after, [aborted, resumed], planned=files, status="controller-hang")
    args = after / "windows-suite-shard-0/suite-results/shard-0-wave-1-run-2.args"
    args.write_text(second_file + "\n", encoding="utf-8")
    code, result, _ = _compare(before, after, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == []
    assert result["candidate"]["observed"] == 2
    assert result["candidate"]["hard_states"] == [
        {"shard": 0, "wave": 1, "attempt": 1, "status": "controller-hang"},
    ]
    args.unlink()
    code, result, _ = _compare(before, after, capsys)
    assert code == 2 and result["candidate"]["issues"] == []


def test_attempt_selection_conflicting_with_plan_is_incomplete(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_ok", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])])
    args = candidate / "windows-suite-shard-0/suite-results/shard-0-wave-1-run-1.args"
    args.write_text("tests/outside_plan.py\n", encoding="utf-8")
    code, result, stdout = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["issues"] == [
        {"kind": "invalid-attempt-selection", "shard": 0, "wave": 1, "attempt": 1},
    ]
    assert "outside_plan.py" not in stdout


def test_shard_hard_status_survives_clean_attempts(tmp_path, capsys):
    baseline, candidate = _roots(tmp_path)
    case = _case("test_ok", "passed")
    _manifest(baseline, [_run(baseline, [case])])
    _manifest(candidate, [_run(candidate, [case])], status="job-deadline")
    code, result, _ = _compare(baseline, candidate, capsys)
    assert code == 2 and not result["complete"]
    assert result["candidate"]["hard_states"] == [{"shard": 0, "status": "job-deadline"}]


@pytest.mark.parametrize(
    ("transition", "expected_code", "newly_skipped", "lost"),
    [("restored", 0, 0, 0), ("blocked", 1, 1, 2), ("removed", 1, 0, 1)],
)
def test_module_collection_skip_coverage(tmp_path, capsys, transition, expected_code, newly_skipped, lost):
    before, after = tmp_path / "before", tmp_path / "after"
    other_file = "tests/b.py"
    files = (FILE, other_file)
    candidate_files = (other_file,) if transition == "removed" else files
    _plan(before, waves=[list(files)])
    _plan(after, waves=[list(candidate_files)])
    other = _case("test_b", "passed", file=other_file)
    named = [_case("test_a_one", "passed"), _case("test_a_two", "passed"), other]
    before_cases = named if transition == "blocked" else [other]
    before_skips = () if transition == "blocked" else (FILE,)
    after_cases = named if transition == "restored" else [other]
    after_skips = (FILE,) if transition == "blocked" else ()
    _manifest(before, [_run(before, before_cases, collection_skips=before_skips)], planned=files)
    _manifest(after, [_run(after, after_cases, collection_skips=after_skips)], planned=candidate_files)
    code, result, _ = _compare(before, after, capsys)
    assert code == expected_code and result["complete"]
    assert result["coverage_counts"] == {"newly_skipped": newly_skipped, "lost": lost}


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
