"""The Gate can rebalance work but never change selection."""

import hashlib
import json
import subprocess
import sys

import pytest

from scripts.ci import pytest_impact as impact
from scripts.ci import pytest_shard_balance as balance

FILES = [f"tests/unit/test_{i:02}.py" for i in range(21)]
WEIGHTS = dict(zip(FILES, [1000, 950, 900, 850] + [100] * 17, strict=True))


def document(weights=WEIGHTS):
    samples = [dict(run=i, attempt=1, sha=str(i) * 40) for i in range(1, 6)]
    return dict(version=1, unit="ms", samples=samples, weights=weights)


def snapshot(weights=WEIGHTS):
    return json.dumps(document(weights)).encode()


@pytest.mark.parametrize("size", range(4, 22))
def test_coverage_capacity_and_slow_files_first(size):
    files = FILES[:size]
    plan = balance.schedule(files, snapshot())
    assert [len(g) for g in plan.groups] == [(size + 3 - i) // 4 for i in range(4)]
    assert sorted(p for g in plan.groups for p in g) == files
    assert [g[0] for g in plan.groups] == files[:4]
    assert plan == balance.schedule(files[::-1], snapshot())
    assert plan.stamp.startswith("weighted:v1.")
    assert sum(plan.totals) == sum(WEIGHTS[p] for p in files)
    assert plan.unknown == 0


def test_new_files_use_local_then_global_medians_and_stale_weights_are_ignored():
    weights = {
        FILES[0]: 6,
        FILES[1]: 10,
        "tests/x/test_a.py": 40,
        "tests/gone/test_old.py": 2000,
    }
    paths = [*FILES[:3], "tests/x/test_a.py", "tests/new/test_other.py"]
    plan = balance.schedule(paths, snapshot(weights))
    assert plan.unknown == 2
    assert sum(plan.totals) == 6 + 10 + 8 + 40 + 10


def test_stable_ties_even_with_extreme_outlier():
    weights = dict.fromkeys(FILES, 1)
    assert balance.schedule(FILES, snapshot(weights)).groups == [
        FILES[i::4] for i in range(4)
    ]
    weights[FILES[-1]] = 10**7
    assert balance.schedule(FILES, snapshot(weights)).groups[0][0] == FILES[-1]
    with pytest.raises(ValueError):
        balance.schedule([*FILES, FILES[0]], snapshot())


@pytest.mark.parametrize(
    "bad",
    [
        snapshot().replace(b'"version": 1', b'"version": true'),
        snapshot().replace(b'"attempt": 1', b'"attempt": 0'),
        snapshot().replace(b'"run": 2', b'"run": 1'),
        snapshot().replace(
            b'"tests/unit/test_00.py":',
            b'"tests/unit/test_00.py": 21, "tests/unit/test_00.py":',
        ),
        snapshot({FILES[0]: 4, "tests/./test_bad.py": 7}),
        snapshot({FILES[0]: 4, "tests/other.txt": 7}),
        None,
        b"{",
        b"[]",
        b"\xff",
        snapshot({}),
        snapshot({"tests/test_old.py": 1}),
        snapshot({FILES[0]: True}),
        snapshot({FILES[0]: 0}),
        snapshot({FILES[0]: -10}),
        snapshot({FILES[0]: 2.5}),
        snapshot({FILES[0]: 10, "../tests/test_z.py": 4}),
        snapshot({FILES[0]: 1, "tests/../test_x.py": 2}),
        snapshot().replace(b'"version": 1', b'"version": 2'),
        snapshot().replace(b'"ms"', b'"s"'),
        snapshot().replace(b'"version": 1', b'"version": 1, "version": 1'),
    ],
)
def test_uniform_fallback(bad, capsys):
    plan = balance.schedule(FILES, bad)
    assert plan.groups == [FILES[i::4] for i in range(4)]
    assert plan.stamp.startswith("roundrobin:none:")
    assert "warning" in capsys.readouterr().err.lower()


def test_stamp_binds_file_order_and_snapshot():
    first = balance.schedule(FILES, snapshot())
    second = balance.schedule(FILES, snapshot({**WEIGHTS, FILES[0]: 2}))
    assert first.stamp.split(":")[1:] != second.stamp.split(":")[1:]
    assert (
        first.stamp.split(":")[-1]
        == hashlib.sha256(
            json.dumps(first.groups, separators=(",", ":")).encode()
        ).hexdigest()
    )


@pytest.mark.parametrize(
    "mode,count", [("skip", 4), ("selected", 4), ("full", 3), ("full", 4)]
)
def test_old_callers_and_non_full_plans_do_not_read_weights(
    tmp_path, monkeypatch, mode, count
):
    monkeypatch.setattr(impact, "tracked_test_files", lambda _: FILES)
    monkeypatch.setattr(
        balance, "read_snapshot", lambda _: pytest.fail("unexpected weight read")
    )
    selected = [] if mode == "skip" else FILES[:5]
    decision = dict(
        mode=mode, kind="no-python-impact" if mode == "skip" else mode, tests=selected
    )
    out, meta, record = [tmp_path / name for name in ("files", "meta", "record")]
    impact.emit_shard(tmp_path, decision, 2, count, out, meta)
    original = out.read_bytes(), meta.read_bytes()
    impact.emit_shard(
        tmp_path,
        decision,
        2,
        count,
        out,
        meta,
        record=record,
        balance_full=(mode, count) != ("full", 4),
    )
    assert original == (out.read_bytes(), meta.read_bytes())
    assert out.read_text().splitlines() == (FILES[1::count] if mode == "full" else [])


def test_committed_blob_only_and_local_git_errors_fail_closed(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, check=True)

    git("init", "-q")
    with pytest.raises(subprocess.CalledProcessError):
        balance.read_snapshot(tmp_path)
    path = tmp_path / balance.WEIGHT_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(snapshot())
    git("add", ".")
    git(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "test",
    )
    path.write_bytes(b"bad data")
    assert balance.read_snapshot(tmp_path) == snapshot()
    oid = subprocess.check_output(
        ["git", "rev-parse", "HEAD:" + balance.WEIGHT_PATH], cwd=tmp_path, text=True
    ).strip()
    git("update-index", "--cacheinfo", "120000", oid, balance.WEIGHT_PATH)
    git(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "link",
    )
    assert balance.read_snapshot(tmp_path) is None
    git("update-index", "--force-remove", balance.WEIGHT_PATH)
    git(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "removed",
    )
    assert balance.read_snapshot(tmp_path) is None


@pytest.mark.parametrize("stale", [False, True])
def test_four_processes_consume_identical_committed_plan(tmp_path, monkeypatch, stale):
    data = snapshot({"tests/test_deleted.py": 1}) if stale else snapshot()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in FILES + [balance.WEIGHT_PATH]:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data if name == balance.WEIGHT_PATH else b"")
    for args in [
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "sample",
        ],
    ]:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    expected = impact.tracked_test_files(repo)
    scheduled = balance.schedule(expected, balance.read_snapshot(repo))
    program = "import sys; from pathlib import Path; from scripts.ci import pytest_impact as p; p.ROOT = Path(sys.argv.pop(1)); sys.exit(p.main())"
    assert scheduled.stamp.startswith("roundrobin:none:" if stale else "weighted:")
    for i in range(1, 5):
        files, meta, record = [
            tmp_path / f"{i}-{name}" for name in ("files", "meta", "record")
        ]
        subprocess.run(
            [
                sys.executable,
                "-c",
                program,
                str(repo),
                "--emit-shard",
                f"{i}/4",
                "--out",
                str(files),
                "--meta",
                str(meta),
                "--gate-record",
                str(record),
                "--balance-full",
            ],
            cwd=impact.ROOT,
            check=True,
            capture_output=True,
        )
        assert files.read_text().splitlines() == scheduled.groups[i - 1]
        assert (
            record.read_text().strip()
            == f"{scheduled.stamp} {hashlib.sha256(files.read_bytes()).hexdigest()}"
        )
        assert len(meta.read_text().splitlines()) == 6
        assert (
            "PLAN_DIGEST="
            + hashlib.sha256(
                json.dumps(expected, separators=(",", ":")).encode()
            ).hexdigest()
            in meta.read_text()
        )


def test_plan_only_does_not_read_weights(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        balance, "read_snapshot", lambda _: pytest.fail("unexpected weight read")
    )
    assert impact.main(["--plan-only", "--balance-full"]) == 0


def test_least_loaded_then_count_then_index():
    weights = dict(zip(FILES[:9], [9, 6, 5, 4, 2, 1, 1, 1, 1], strict=True))
    plan = balance.schedule(list(weights), snapshot(weights))
    assert plan.groups == [
        [FILES[0], FILES[7], FILES[8]],
        [FILES[1], FILES[6]],
        [FILES[2], FILES[5]],
        [FILES[3], FILES[4]],
    ]
