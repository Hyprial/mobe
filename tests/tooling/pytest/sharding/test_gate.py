"""Exercise both Gate shell steps with a real selector record and isolated pytest arguments."""

import hashlib
import os
import subprocess

import pytest

from scripts.ci import pytest_impact as impact
from scripts.ci import pytest_shard_balance as balance
from tests.support.ci_download import github_gate_policy as policy
from tests.tooling.pytest.sharding.test_balance import FILES, snapshot

GATE = policy.load(policy.gate_path().read_text(encoding="utf-8"))
JOB = GATE["jobs"]["pytest"]
SELECT = next(step for step in JOB["steps"] if step.get("id") == "select_tests")
RUN = next(step for step in JOB["steps"] if step.get("name") == "Run the shard")


def test_gate_outputs_are_per_matrix_member_and_only_gate_opts_in():
    assert "--balance-full" in SELECT["run"]
    assert '--gate-record "${RUNNER_TEMP}/pytest-schedule.txt"' in SELECT["run"]
    assert (
        RUN["env"]["SCHEDULE_HASH"] == "${{ steps.select_tests.outputs.schedule_hash }}"
    )
    assert JOB["outputs"] == {
        f"schedule_{i}": "${{ steps." + RUN["id"] + f".outputs.schedule_{i}" + " }}"
        for i in range(1, 5)
    }
    nightly = (
        policy.gate_path().with_name("nightly-full.yml").read_text(encoding="utf-8")
    )
    assert "--balance-full" not in nightly
    assert "--no-loadscope-reorder" not in nightly


def shell(root, index, script, **env):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail"],
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "RUNNER_TEMP": ".",
            "GITHUB_OUTPUT": "outputs",
            "GITHUB_EVENT_NAME": "pull_request",
            "SHARD_DEADLINE": "2100000000",
            **env,
        },
        input=script.replace("${{ matrix.shard }}", str(index)),
        capture_output=True,
        text=True,
        timeout=30,
    )


def exercise(root, index, decision, fault=None):
    root.mkdir()
    mobe = root / ".venv/bin/mobe"
    mobe.parent.mkdir(parents=True)
    mobe.write_bytes(b"#!/bin/sh\nexit 99\n")
    mobe.chmod(0o755)
    files = root / "shard-files.txt"
    meta = root / "pytest-plan.env"
    record = root / "pytest-schedule.txt"
    impact.emit_shard(
        root, decision, index, 4, files, meta, record=record, balance_full=True
    )
    for path in (files, meta, record):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    stamp = record.read_text().split()[0]
    record.write_bytes(
        f"{stamp} {hashlib.sha256(files.read_bytes()).hexdigest()}\n".encode()
    )
    selected = shell(
        root, index, "uv() { :; }\n" + SELECT["run"], PYTHON_VERSION="3.12"
    )
    assert selected.returncode == 0, selected.stderr
    outputs = root / "outputs"
    prepared = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
    outputs.write_bytes(b"")
    if fault == "file":
        files.write_bytes(
            b"tests/test_wrong.py\n" * len(files.read_bytes().splitlines())
        )
    elif fault == "stamp":
        record.write_bytes(record.read_bytes().replace(b"weighted:", b"roundrobin:"))
    elif fault == "missing":
        record.unlink()
    elif fault == "meta":
        meta.write_bytes(
            meta.read_bytes().replace(b"PLAN_KIND=full", b"PLAN_KIND=selected")
        )
    command = (
        "git() { for i in {1..21}; do printf 'file\\0'; done; }\n"
        'uv() { printf \'%s\\n\' "$@" > args; return "${EXIT_CODE}"; }\n' + RUN["run"]
    )
    proc = shell(
        root,
        index,
        command,
        SCHEDULE_HASH=prepared["schedule_hash"],
        EXIT_CODE="17" if fault == "pytest" else "0",
    )
    args = root / "args"
    if fault:
        assert proc.returncode != 0
        if fault == "pytest":
            assert proc.returncode == 17
        assert args.exists() == (fault == "pytest")
        return
    assert proc.returncode == 0, proc.stderr
    assert outputs.read_text().splitlines() == [f"schedule_{index}={stamp}"]
    assert prepared["run_shard"] == ("true" if files.stat().st_size else "false")
    assert args.exists() == bool(files.stat().st_size)
    return (
        stamp,
        args.read_text().splitlines() if args.exists() else [],
        files.read_text().splitlines(),
    )


@pytest.mark.parametrize("mode", ["weighted", "stale", "selected", "docs-only", "skip"])
def test_all_four_jobs_share_the_executed_schedule(tmp_path, monkeypatch, mode):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(impact, "tracked_test_files", lambda root: FILES)
    data = snapshot({"tests/test_removed.py": 4}) if mode == "stale" else snapshot()
    monkeypatch.setattr(balance, "read_snapshot", lambda root: data)
    decision = impact.full("fixture")
    if mode in {"selected", "docs-only"}:
        decision = dict(
            mode="selected",
            kind=mode,
            tests=FILES[:5] if mode == "docs-only" else FILES,
        )
    if mode == "skip":
        decision = dict(mode="skip", kind="no-python-impact", tests=[])
    stamps = set()
    for index in range(1, 5):
        stamp, args, paths = exercise(tmp_path / str(index), index, decision)
        stamps.add(stamp)
        assert stamp.startswith(
            "weighted:v1." if mode == "weighted" else "roundrobin:none:"
        )
        if mode != "weighted":
            selected = FILES if mode == "stale" else decision["tests"]
            assert paths == impact._shard_paths(selected, index, 4, decision["mode"])
        if paths:
            assert args.count("--no-loadscope-reorder") == int(mode == "weighted")
            n = args.index("-n")
            assert args[n : n + 4] == [
                "-n",
                "4",
                "--dist=loadfile",
                "--max-worker-restart=0",
            ]
            assert "--continue-on-collection-errors" in args
            assert args[-1] == "@./shard-files.txt"
    assert len(stamps) == 1


@pytest.mark.parametrize("fault", ["file", "missing", "stamp", "meta", "pytest"])
def test_execution_blocks_damage_and_propagates_pytest_failures(
    tmp_path, monkeypatch, fault
):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(impact, "tracked_test_files", lambda root: FILES)
    monkeypatch.setattr(balance, "read_snapshot", lambda root: snapshot())
    exercise(tmp_path / "shard", 1, impact.full("fixture"), fault)
