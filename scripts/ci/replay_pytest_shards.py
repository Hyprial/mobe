"""Replay successful round-robin Linux Gate runs against one frozen weight snapshot."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median

from scripts.ci import pytest_shard_history as history
from scripts.ci.pytest_shard_balance import read_snapshot, schedule


def finish(group, times):
    workers = [0.0] * 4
    for path in group:
        workers[workers.index(min(workers))] += float(times.get(path, 0)) / 1000
    return max(workers)


def simulate(root: Path, raw: bytes) -> tuple[float, ...]:
    counts = Counter()
    sample, times = history.read_sample(root, replay_counts=counts)
    files = json.loads((root / "paths.json").read_bytes())
    plan = schedule(files, raw)
    history.require(plan.version.startswith("weighted:"), "expected a weighted replay")
    history.require(sample["run"] not in {s["run"] for s in json.loads(raw)["samples"]}, "training run")
    jobs = json.loads((root / "jobs.json").read_bytes())["jobs"]
    created = datetime.fromisoformat(json.loads((root / "run.json").read_bytes())["created_at"])
    completed = {
        j["name"]: (datetime.fromisoformat(j["completed_at"]) - created).total_seconds()
        for j in jobs if j["name"] != "gate"
    }
    predicted = dict(completed)
    before, after = [], []
    for i, group in enumerate(plan.groups):
        name = f"pytest ({i + 1})"
        job = next(j for j in jobs if j["name"] == name)
        (step,) = [s for s in job["steps"] if s["name"] == "Run the shard"]
        elapsed = datetime.fromisoformat(step["completed_at"]) - datetime.fromisoformat(step["started_at"])
        old = sorted(files[i::4], key=lambda p: -counts[p])
        change = finish(group, times) - finish(old, times)
        predicted[name] += change
        before.append(elapsed.total_seconds())
        after.append(elapsed.total_seconds() + change)
    original, estimate = max(completed.values()), max(predicted.values())
    return max(before), max(after), original, estimate, original - estimate, sum(before), sum(after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("runs", type=int, nargs="+")
    parser.add_argument("--collect", action="store_true")
    args = parser.parse_args()
    history.require(len(set(args.runs)) == len(args.runs), "duplicate run")
    raw = read_snapshot(Path.cwd())
    history.require(raw is not None, "no committed snapshot")
    print("seconds: slowest actual/estimated, prerequisites actual/estimated, savings, sum actual/estimated")
    rows = []
    for rid in args.runs:
        root = args.directory / str(rid)
        if args.collect:
            history.collect(root, rid)
        history.require(json.loads((root / "run.json").read_bytes())["id"] == rid, "run mismatch")
        row = simulate(root, raw)
        rows.append(row)
        print(rid, *(round(value, 3) for value in row))
    print("median", *(round(median(values), 3) for values in zip(*rows, strict=True)))


if __name__ == "__main__":
    main()
