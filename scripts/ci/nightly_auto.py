#!/usr/bin/env python3
# Owner 2026-12-15. A single timer owns the dev snapshot and fresh evidence IDs.
# Only the promoter can move nightly. Its dispatch always carries a dry-run
# decision and the three run IDs so a historical green cannot hide a failure.
"""Dispatch and verify the nightly workflows on dev."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import sleep

from internal_publish import GH_ERRORS, SHA, PublishError, gh, repo, report, wait_for
from internal_track import require_dev_history
from nightly_promote import EVIDENCE, GATE, dev_gate, dispatch_verdict
from release_tracks import TrackError, Tracks

PROMOTER = "release-nightly-promote.yml"
ERRORS = (PublishError, TrackError, *GH_ERRORS)
GATE_READS = 46


def record(line: str) -> None:
    print(line, flush=True)
    report(f"- {line}\n")


def dispatch(workflow: str, candidate: str, **inputs: str) -> int:
    endpoint = f"repos/{repo()}/actions/workflows/{workflow}/dispatches"
    fields = ["-f", "ref=dev", "-F", "return_run_details=true", "-f", f"inputs[sha]={candidate}"]
    for key, value in inputs.items():
        fields.extend(["-f", f"inputs[{key}]={value}"])
    response = json.loads(gh("--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28", endpoint, *fields))
    run_id = response.get("workflow_run_id") if isinstance(response, dict) else None
    if type(run_id) is not int or run_id <= 0:
        raise PublishError("missing or invalid workflow run ID")
    record(f"Dispatched `{workflow}` run={run_id}")
    return run_id


def passed(workflow: str, check: dict) -> bool:
    success = check["verdict"] == "PASS"
    status = "PASS" if success else f"FAIL ({check['verdict']})"
    record(f"{status} `{workflow}` run={check['run_id']} {check['detail']}".rstrip())
    return success


def wait_for_evidence(ids: dict[str, int], candidate: str) -> bool:
    success = True
    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        pending = {pool.submit(wait_for, run_id): name for name, run_id in ids.items()}
        for future in as_completed(pending):
            name = pending[future]
            try:
                check = dispatch_verdict(name, ids[name], f"{EVIDENCE[name]} {candidate}", future.result())
                if not passed(name, check):
                    success = False
            except ERRORS as error:
                record(f"FAIL `{name}` run={ids[name]} ({type(error).__name__})")
                success = False
    return success


def wait_for_gate(tracks: Tracks, candidate: str) -> bool:
    """Wait up to 45 one-minute intervals for coverage, never retry a failure."""

    for attempt in range(GATE_READS):
        check = dev_gate(tracks, candidate)
        if check["verdict"] not in ("MISSING", "NOT-COVERED"):
            return passed(GATE, check)
        if attempt == 0:
            record(f"Waiting for `{GATE}` to cover `{candidate}`")
        if attempt + 1 < GATE_READS:
            sleep(60)
    record(f"FAIL `{GATE}` timed out after {GATE_READS} checks ({check['detail']})")
    return False


def mode() -> str:
    if os.environ.get("GITHUB_REF") != "refs/heads/dev":
        raise PublishError("nightly requires dev")
    event = os.environ.get("GITHUB_EVENT_NAME")
    if event == "schedule":
        return "false"
    dry = os.environ.get("DRY_RUN")
    if event == "workflow_dispatch" and dry in ("true", "false"):
        return dry
    raise PublishError("expected the nightly schedule or an explicit dispatch mode")


def main() -> int:
    item = "candidate"
    try:
        dry = mode()
        candidate = os.environ.get("GITHUB_SHA", "")
        if not SHA.fullmatch(candidate):
            raise PublishError("expected a full dev commit")
        record(f"Nightly candidate `{candidate}` dry_run={dry}")
        tracks = Tracks()
        require_dev_history(tracks, candidate)
        if tracks.tag("nightly")[1] == candidate:
            record("no new candidate")
            return 0
        ids = {}
        for item in EVIDENCE:
            ids[item] = dispatch(item, candidate)
        if not wait_for_evidence(ids, candidate):
            return 1
        item = GATE
        if not wait_for_gate(tracks, candidate):
            return 1
        item = PROMOTER
        run_id = dispatch(PROMOTER, candidate, dry_run=dry, evidence=json.dumps(ids))
        title = f"release-nightly-promote {candidate} dry_run={dry}"
        check = dispatch_verdict(PROMOTER, run_id, title, wait_for(run_id))
        return int(not passed(PROMOTER, check))
    except ERRORS as error:
        record(f"FAIL `{item}` ({type(error).__name__})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
