"""Compare two downloaded Windows full-suite artifact trees.

Each root holds windows-suite-plan/plan-manifest.json and the
windows-suite-shard-N artifacts with their suite-results and suite-ledger
folders. The report uses SHA-256 of UTF-8 normalized node IDs (including
parameter IDs) within this workflow's Windows x64 scope. Failure signatures
include phase, exception type and the suite summary's category. Raw JUnit
text, artifact locations and node IDs are never included in the report.

Exit 0 means both inputs had complete evidence and the candidate has no
reds or coverage regression. Exit 1 means complete evidence with candidate
reds or coverage regression. Exit 2 means at least one input is incomplete.
Deltas from incomplete inputs describe only the evidence available.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

if __package__:
    from . import summarize, wave_state
else:
    import summarize
    import wave_state

LEDGER_OUTCOMES = {
    "passed": "passed", "xpassed": "passed", "skipped": "skipped",
    "xfailed": "skipped", "failed": "red", "error": "red",
}
EXCEPTION_TYPE = re.compile(r"(?:[A-Za-z_]\w*\.)*[A-Z][A-Za-z0-9_]*", re.ASCII)
PHASES = frozenset({"setup", "call", "teardown"})
CATEGORY_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
HARD_VERDICT_ERRORS = frozenset(
    message for state in wave_state.HARD_STATES
    for message in (f"hard red state {state}", f"wave status is {state!r}")
)


def _key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()


def _exception_label(value: str) -> str:
    if not value:
        return "unknown"
    if EXCEPTION_TYPE.fullmatch(value):
        return value
    return "sha256-" + _key(value)


@dataclass(frozen=True, order=True)
class Failure:
    phase: str
    exception: str
    category: str

    @classmethod
    def from_case(cls, row: dict[str, Any]) -> Failure:
        phase, exception, category = row["phase"], row["exception"], row["category"]
        return cls(
            phase if phase in PHASES else "unknown",
            _exception_label(exception),
            category if CATEGORY_LABEL.fullmatch(category) else "sha256-" + _key(category),
        )


@dataclass
class Evidence:
    outcomes: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    reds: dict[str, Counter[Failure]] = field(default_factory=lambda: defaultdict(Counter))
    collection_skips: Counter[str] = field(default_factory=Counter)
    completed_modules: set[str] = field(default_factory=set)
    issues: list[dict[str, Any]] = field(default_factory=list)
    hard_states: list[dict[str, Any]] = field(default_factory=list)
    suite_failed: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            "issues": self.issues,
            "hard_states": self.hard_states,
            "failed_manifest": self.suite_failed,
            "observed": sum(outcomes.total() for outcomes in self.outcomes.values()) + self.collection_skips.total(),
        }


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _load_waves(root: Path, evidence: Evidence) -> list[list[list[str]]]:
    path = root / "windows-suite-plan" / "plan-manifest.json"
    plan = _read_object(path)
    if plan is None:
        evidence.issues.append({"kind": "invalid-plan" if path.exists() else "missing-plan"})
        return []
    if plan.get("selection") != "full" or plan.get("suiteRequired") is not True:
        evidence.issues.append({"kind": "not-full"})
        return []
    raw_waves = plan.get("waves")
    if not isinstance(raw_waves, list) or not raw_waves:
        evidence.issues.append({"kind": "invalid-plan"})
        return []
    expected = [f"shard-{index}" for index in range(len(raw_waves))]
    try:
        legs = summarize._required_legs_from_plan(plan)
        waves = [wave_state.load_planned_waves(None, path, index) for index in range(len(raw_waves))]
    except (OSError, ValueError, TypeError):
        evidence.issues.append({"kind": "invalid-plan"})
        return []
    shards = [sorted(file for wave in shard_waves for file in wave) for shard_waves in waves]
    files = [file for shard in shards for file in shard]
    if (
        sorted(legs) != sorted(expected)
        or plan.get("shardCount", len(waves)) != len(waves)
        or plan.get("shards") != shards
        or plan.get("totalFiles", len(files)) != len(files)
        or len(set(files)) != len(files)
    ):
        evidence.issues.append({"kind": "inconsistent-plan"})
    return waves


def _classify_attempt(
    evidence: Evidence, run: dict[str, Any], coord: dict[str, int],
    junit_path: Path, ledger_dir: Path, attempted: list[str],
) -> set[str]:
    status = run["status"]
    details = run.get("details")
    forced = status if isinstance(details, list) and f"forced:{status}" in details else None
    returncode = run.get("returncode")
    valid_returncode = type(returncode) is int
    if not valid_returncode:
        evidence.issues.append({"kind": "invalid-returncode", **coord})
    try:
        outcome = wave_state.classify_run(
            returncode=returncode if valid_returncode else 0,
            junit_paths=[junit_path], ledger_dir=ledger_dir, planned_files=attempted,
            forced_status=forced, strict_skips=False,
        )
    except (OSError, TypeError, ValueError):
        evidence.issues.append({"kind": "unclassifiable-attempt", **coord})
        return set()
    if outcome.status != status:
        if outcome.status in wave_state.HARD_STATES:
            evidence.hard_states.append({**coord, "status": outcome.status})
        if valid_returncode:
            evidence.issues.append({"kind": "attempt-status-mismatch", **coord})
    return set(outcome.reported_files - outcome.partial_files)


def _read_attempt(
    evidence: Evidence, leg: Path, planned: list[str], attempted: list[str], shard: int, run: dict[str, Any],
) -> set[str]:
    wave, attempt = run["wave"], run["run"]
    coord = {"shard": shard, "wave": wave, "attempt": attempt}
    junit_path = leg / "suite-results" / f"shard-{shard}-wave-{wave}-run-{attempt}.xml"
    ledger_dir = leg / "suite-ledger" / f"wave-{wave}-run-{attempt}"
    args_path = junit_path.with_suffix(".args")
    if args_path.exists():
        try:
            recorded = args_path.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            recorded = []
        selected = set(recorded)
        if not recorded or len(selected) != len(recorded) or selected - set(planned):
            evidence.issues.append({"kind": "invalid-attempt-selection", **coord})
        else:
            if selected != set(attempted):
                evidence.issues.append({"kind": "attempt-selection-mismatch", **coord})
            attempted = recorded
    covered = _classify_attempt(evidence, run, coord, junit_path, ledger_dir, attempted)
    if not junit_path.is_file():
        evidence.issues.append({"kind": "missing-junit", **coord})
        return set()
    try:
        events = wave_state._ledger_events(ledger_dir)
    except OSError:
        events = []
    collection = [event for event in events if event.get("event") == "collect"]
    if not collection:
        evidence.issues.append({"kind": "missing-ledger", **coord})
    ends: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)
    for event in events:
        nodeid, outcome = event.get("nodeid"), event.get("outcome")
        if event.get("event") == "end" and isinstance(nodeid, str) and isinstance(outcome, str):
            state = LEDGER_OUTCOMES.get(outcome)
            if state is not None:
                ends[(wave_state._normalise_nodeid(nodeid), state)].append(event)
    planned_set = set(planned)
    completed_nodes: set[str] = set()
    uncovered = 0

    def observe(nodeid: str, outcome: str) -> dict[str, Any]:
        nonlocal uncovered
        file, separator, _ = nodeid.partition("::")
        if not separator or file not in planned_set:
            return {}
        queue = ends.get((nodeid, outcome))
        if queue:
            completed_nodes.add(nodeid)
            evidence.outcomes[nodeid][outcome] += 1
            return queue.popleft()
        uncovered += 1
        if outcome == "skipped":
            evidence.outcomes[nodeid][outcome] += 1
        return {}

    try:
        _, failures, errors = summarize._collect_suite_cases([junit_path], planned, {}, observe_case=observe)
    except OSError:
        evidence.issues.append({"kind": "unreadable-junit", **coord})
        return set()
    for row in failures:
        nodeid = row["nodeid"]
        file, separator, _ = nodeid.partition("::")
        if separator and file in planned_set:
            evidence.reds[nodeid][Failure.from_case(row)] += 1
    if errors:
        evidence.issues.append({"kind": "junit-conflict", "count": len(errors), **coord})
    unmatched = sum(map(len, ends.values()))
    partial = wave_state._partial_files_from_events(events, frozenset(planned))
    if uncovered or unmatched or partial:
        evidence.issues.append({
            "kind": "incomplete-case-evidence", "missing_ends": uncovered,
            "unmatched_ends": unmatched, "partial_files": len(partial), **coord,
        })
    try:
        junit = wave_state.read_junit([junit_path], planned)
    except ValueError:
        evidence.issues.append({"kind": "duplicate-junit", **coord})
        return set()
    except OSError:
        evidence.issues.append({"kind": "unreadable-junit", **coord})
        return set()
    if junit.parse_errors or junit.nameless_testcases:
        evidence.issues.append({"kind": "invalid-junit", **coord})
    evidence.collection_skips.update(junit.collection_skipped_files)
    evidence.completed_modules.update(
        file for file, nodes in junit.nodeids_by_file.items()
        if file in covered and completed_nodes.issuperset(nodes)
    )
    attributed = {nodeid for nodeids in junit.nodeids_by_file.values() for nodeid in nodeids}
    if junit.nodeids - attributed - junit.collection_skipped_files:
        evidence.issues.append({"kind": "unattributed-junit", **coord})
    if any(type(event.get("collected")) is not int or event["collected"] != len(attributed) for event in collection):
        evidence.issues.append({"kind": "incomplete-collection", "attributed_cases": len(attributed), **coord})
    if any(event.get("errors") for event in collection):
        evidence.issues.append({"kind": "collection-errors", **coord})
    return covered


def _read_shard(root: Path, evidence: Evidence, shard: int, waves: list[list[str]]) -> None:
    leg = root / f"windows-suite-shard-{shard}"
    if not leg.is_dir():
        evidence.issues.append({"kind": "missing-shard", "shard": shard})
        return
    results = leg / "suite-results"
    manifest = _read_object(results / "run-manifest.json")
    if manifest is None:
        evidence.issues.append({"kind": "invalid-run-manifest", "shard": shard})
        return
    try:
        marker = (results / "waves.log").read_text(encoding="utf-8")
    except (OSError, ValueError):
        marker = ""
    try:
        _, wave_errors = summarize.validate_waves(manifest, marker, allow_failed_status=True)
    except TypeError:
        wave_errors = ["invalid wave evidence"]
    if set(wave_errors) - HARD_VERDICT_ERRORS or summarize._json_after("WINDOWS_WAVES_DONE ", marker) != manifest:
        evidence.issues.append({"kind": "invalid-wave-evidence", "shard": shard})
    planned = {file for wave in waves for file in wave}
    if (
        manifest.get("tier") != "2"
        or manifest.get("shard") != shard
        or manifest.get("waveCount") != len(waves)
        or manifest.get("plannedFiles") != sorted(planned)
    ):
        evidence.issues.append({"kind": "shard-plan-mismatch", "shard": shard})
    status = manifest.get("status")
    if status == "failed":
        evidence.suite_failed = True
    runs = manifest.get("runs")
    if not isinstance(runs, list):
        runs = []
    covered: set[str] = set()
    expected_junits: set[str] = set()
    attempts: dict[int, set[int]] = defaultdict(set)
    hard_start = len(evidence.hard_states)
    last_coord = (0, 0)
    for run in runs:
        if not isinstance(run, dict):
            evidence.issues.append({"kind": "invalid-attempt", "shard": shard})
            continue
        wave, attempt, run_status = run.get("wave"), run.get("run"), run.get("status")
        if (
            type(wave) is not int or not 1 <= wave <= len(waves)
            or type(attempt) is not int or attempt < 1 or attempt in attempts[wave]
            or not isinstance(run_status, str)
        ):
            evidence.issues.append({"kind": "invalid-attempt", "shard": shard})
            continue
        attempts[wave].add(attempt)
        expected_junits.add(f"shard-{shard}-wave-{wave}-run-{attempt}.xml")
        if run_status in wave_state.HARD_STATES:
            evidence.hard_states.append({"shard": shard, "wave": wave, "attempt": attempt, "status": run_status})
        elif run_status == "failed":
            evidence.suite_failed = True
        elif run_status != "passed":
            evidence.issues.append({"kind": "invalid-attempt-status", "shard": shard, "wave": wave, "attempt": attempt})
        wave_files = waves[wave - 1]
        attempted = [file for file in wave_files if file not in covered]
        if (wave, attempt) < last_coord or not attempted:
            evidence.issues.append({"kind": "unexpected-attempt", "shard": shard, "wave": wave, "attempt": attempt})
        last_coord = (wave, attempt)
        covered.update(_read_attempt(evidence, leg, wave_files, attempted, shard, run))
    if isinstance(status, str) and status in wave_state.HARD_STATES and not any(
        state["status"] == status for state in evidence.hard_states[hard_start:]
    ):
        evidence.hard_states.append({"shard": shard, "status": status})
    extra_junits = {path.name for path in results.glob("shard-*-wave-*-run-*.xml")} - expected_junits
    if extra_junits:
        evidence.issues.append({"kind": "unexpected-junit", "shard": shard, "count": len(extra_junits)})
    if (results / "unreported.xml").is_file():
        evidence.issues.append({"kind": "synthetic-unreported", "shard": shard})
    for wave in range(1, len(waves) + 1):
        numbers = attempts.get(wave, set())
        if not numbers or min(numbers) != 1 or max(numbers) != len(numbers):
            evidence.issues.append({"kind": "missing-attempt", "shard": shard, "wave": wave})
    if planned - covered:
        evidence.issues.append({"kind": "uncovered-files", "shard": shard, "count": len(planned - covered)})


def _read_run(root: Path) -> Evidence:
    evidence = Evidence()
    for index, waves in enumerate(_load_waves(root, evidence)):
        _read_shard(root, evidence, index, waves)
    duplicates = sum(outcomes.total() - 1 for outcomes in evidence.outcomes.values())
    duplicates += evidence.collection_skips.total() - len(evidence.collection_skips)
    if duplicates:
        evidence.issues.append({"kind": "duplicate-observations", "count": duplicates})
    return evidence


def compare(baseline: Evidence, candidate: Evidence) -> dict[str, Any]:
    red_counts: dict[str, int] = dict.fromkeys(("unchanged", "fixed", "changed", "missing", "new"), 0)
    coverage_counts = {"newly_skipped": 0, "lost": 0}
    red_deltas: list[dict[str, Any]] = []
    coverage_deltas: list[dict[str, Any]] = []

    def record_coverage(node_key: str, newly_skipped: int, lost: int) -> None:
        if newly_skipped or lost:
            coverage_counts["newly_skipped"] += newly_skipped
            coverage_counts["lost"] += lost
            coverage_deltas.append({"node_key": node_key, "newly_skipped": newly_skipped, "lost": lost})

    for nodeid in sorted(baseline.outcomes.keys() | candidate.outcomes.keys() | baseline.reds.keys() | candidate.reds.keys()):
        before, after = baseline.reds.get(nodeid, Counter()), candidate.reds.get(nodeid, Counter())
        before_out = baseline.outcomes.get(nodeid, Counter())
        after_out = candidate.outcomes.get(nodeid, Counter())
        node_key = _key(nodeid)

        def add(kind: str, count: int, before: Failure | None, after: Failure | None) -> None:
            if count:
                red_counts[kind] += count
                red_deltas.append({
                    "node_key": node_key, "kind": kind, "count": count,
                    "baseline": asdict(before) if before is not None else None,
                    "candidate": asdict(after) if after is not None else None,
                })

        for signature, count in sorted((before & after).items()):
            add("unchanged", count, signature, signature)
        removed = sorted((before - after).elements())
        added = sorted((after - before).elements())
        changed = min(len(removed), len(added))
        for old, new in zip(removed[:changed], added[:changed], strict=True):
            add("changed", 1, old, new)
        new_passes = max(0, after_out["passed"] - before_out["passed"])
        for index, old in enumerate(removed[changed:]):
            add("fixed" if index < new_passes else "missing", 1, old, None)
        for new in added[changed:]:
            add("new", 1, None, new)

        newly_skipped = max(0, after_out["skipped"] - before_out["skipped"])
        lost = max(0, before_out.total() - after_out.total())
        record_coverage(node_key, newly_skipped, lost)

    for file in sorted(baseline.collection_skips.keys() | candidate.collection_skips.keys()):
        before_skips, after_skips = baseline.collection_skips[file], candidate.collection_skips[file]
        lost = max(0, before_skips - after_skips) if file not in candidate.completed_modules else 0
        record_coverage(_key(file), max(0, after_skips - before_skips), lost)

    return {
        "platform": "windows-x64",
        "complete": not (baseline.issues or candidate.issues or baseline.hard_states or candidate.hard_states),
        "baseline": baseline.describe(), "candidate": candidate.describe(),
        "red_counts": red_counts, "red_deltas": red_deltas,
        "coverage_counts": coverage_counts, "coverage_deltas": coverage_deltas,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args(argv)
    baseline, candidate = _read_run(args.baseline), _read_run(args.candidate)
    report = compare(baseline, candidate)
    print(json.dumps(report, indent=2))
    if not report["complete"]:
        return 2
    return int(bool(candidate.reds or candidate.suite_failed or any(report["coverage_counts"].values())))


if __name__ == "__main__":
    raise SystemExit(main())
