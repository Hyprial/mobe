"""Deterministic scheduling for the four full Linux Gate shards, after test selection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from scripts.git_environment import hardened_git_environment

WEIGHT_PATH = "scripts/ci/pytest-shard-weights.json"


def read_snapshot(root: Path) -> bytes | None:
    environment = hardened_git_environment(
        os.environ, include_home=True, propagate_proxy=True
    )

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", *args],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            timeout=60,
        ).stdout

    entry = git("ls-tree", "-z", "HEAD", "--", WEIGHT_PATH)
    if not entry:
        return None
    mode, kind, oid = entry.split(b"\t", 1)[0].split()
    if mode not in (b"100644", b"100755") or kind != b"blob":
        return None
    return git("cat-file", "blob", oid.decode("ascii"))


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _weights(raw: bytes) -> dict[str, int]:
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict) or doc.keys() != {
        "version",
        "unit",
        "samples",
        "weights",
    }:
        raise ValueError("invalid snapshot")
    if not _positive(doc["version"]) or doc["version"] != 1 or doc["unit"] != "ms":
        raise ValueError("invalid version or unit")
    samples = doc["samples"]
    if not isinstance(samples, list) or len(samples) != 5:
        raise ValueError("invalid samples")
    runs = set()
    for sample in samples:
        if (
            not isinstance(sample, dict)
            or sample.keys() != {"run", "attempt", "sha"}
            or not _positive(sample["run"])
            or sample["run"] in runs
            or not _positive(sample["attempt"])
            or not isinstance(sample["sha"], str)
            or not re.fullmatch("[a-f0-9]{40}", sample["sha"])
        ):
            raise ValueError("invalid sample")
        runs.add(sample["run"])
    weights = doc["weights"]
    if not isinstance(weights, dict) or not weights:
        raise ValueError("empty weights")
    for path, value in weights.items():
        if (
            not re.fullmatch(
                r"tests/(?:[\w.-]+/)*(?:test_[\w.-]+|[\w.-]+_test)\.py", path
            )
            or {".", ".."}.intersection(path.split("/"))
            or not _positive(value)
        ):
            raise ValueError("invalid weight")
    return weights


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return (ordered[middle] + ordered[(len(ordered) - 1) // 2] + 1) // 2


@dataclass
class Schedule:
    groups: list[list[str]]
    version: str
    totals: list[int]
    unknown: int

    @property
    def stamp(self) -> str:
        data = json.dumps(self.groups, separators=(",", ":")).encode()
        return f"{self.version}:{hashlib.sha256(data).hexdigest()}"


def schedule(files: list[str], raw: bytes | None) -> Schedule:
    if len(files) < 4 or len(files) != len(set(files)):
        raise ValueError("full suite requires at least four distinct files")
    try:
        weights = _weights(raw) if raw is not None else {}
    except (ValueError, RecursionError):
        weights = {}
    known = {p: weights[p] for p in files if p in weights}
    if not known:
        print(
            "::warning::Missing, invalid or stale pytest weights. Using round robin.",
            file=sys.stderr,
        )
        paths = sorted(files, key=str.encode)
        return Schedule(
            [paths[i::4] for i in range(4)], "roundrobin:none", [], len(files)
        )

    by_directory = defaultdict(list)
    for path, ms in known.items():
        by_directory[path.rpartition("/")[0]].append(ms)
    local = {parent: _median(values) for parent, values in by_directory.items()}
    default = _median(list(known.values()))
    costs = {p: known.get(p, local.get(p.rpartition("/")[0], default)) for p in files}

    capacities = [(len(files) + 3 - i) // 4 for i in range(4)]
    groups: list[list[str]] = [[], [], [], []]
    totals = [0] * 4
    for path in sorted(files, key=lambda p: (-costs[p], p.encode())):
        available = (i for i in range(4) if len(groups[i]) < capacities[i])
        slot = min(available, key=lambda i: (totals[i], len(groups[i]), i))
        groups[slot].append(path)
        totals[slot] += costs[path]
    if [len(group) for group in groups] != capacities or {
        p for group in groups for p in group
    } != set(files):
        raise ValueError("invalid shard coverage")
    version = "weighted:v1." + hashlib.sha256(raw).hexdigest()
    return Schedule(groups, version, totals, len(files) - len(known))
