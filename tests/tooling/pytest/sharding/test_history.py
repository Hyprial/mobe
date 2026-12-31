"""Keep historical timing samples complete and reproducible."""

import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.ci import pytest_shard_history as history


def bundle(root: Path, run: int):
    root.mkdir()
    names = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
    plan = hashlib.sha256(json.dumps(names, separators=(",", ":")).encode()).hexdigest()
    data = {"id": run, "run_attempt": 1, "conclusion": "success", "path": ".github/workflows/gate.yml"}
    jobs, artifacts = [], []
    sha = str(run) * 40
    for i, module in enumerate("abcd", 1):
        xml = (
            '<testsuites><testsuite name="pytest" tests="3" errors="0" failures="0" skipped="0">'
            f'<testcase classname="tests.test_{module}.Case" name="one[x]" time="0.00{run}"/>'
            f'<testcase classname="tests.test_{module}" name="two" time="0.0025"/>'
            "</testsuite></testsuites>"
        )
        blob = io.BytesIO()
        with ZipFile(blob, "w") as stream:
            stream.writestr(f"shard-{i}.xml", xml)
        (root / f"{i}.zip").write_bytes(blob.getvalue())
        jobs.append(
            {
                "name": f"pytest ({i})",
                "run_id": run,
                "run_attempt": 1,
                "labels": ["ubuntu-latest"],
                "conclusion": "success",
                "steps": [{"name": f"Actor turn guard ({sha})"}],
            }
        )
        artifacts.append(
            {
                "name": f"pytest-shard-{i}",
                "workflow_run": {"id": run},
                "digest": "sha256:" + hashlib.sha256(blob.getvalue()).hexdigest(),
            }
        )
        report = {
            "kind": "full",
            "mode": "full",
            "shard": i,
            "shards": 4,
            "total": 4,
            "shardCount": 1,
            "planDigest": plan,
        }
        (root / f"{i}.json").write_text(
            json.dumps({"sha": sha, "workers": 4, "dist": "loadfile", "report": report})
        )
    for name, body in [
        ("run", data),
        ("jobs", {"jobs": jobs}),
        ("artifacts", {"artifacts": artifacts}),
        ("paths", names),
    ]:
        (root / f"{name}.json").write_text(json.dumps(body))
    return root


def test_five_runs_file_median_rounding_and_byte_stability(tmp_path):
    roots = [bundle(tmp_path / str(i), i) for i in range(1, 6)]
    content = history.generate(roots)
    assert content == history.generate(roots[::-1])
    assert json.loads(content)["weights"] == dict.fromkeys(json.loads((roots[0] / "paths.json").read_text()), 6)
    with pytest.raises(ValueError):
        history.generate(roots[:-1])
    with pytest.raises(ValueError):
        history.generate([*roots[:-1], roots[0]])


@pytest.mark.parametrize(
    "fault", ["missing", "failed", "attempt", "commit", "count", "plan", "zip", "linux", "workers"]
)
def test_reject_untrusted_or_incomplete_bundle(tmp_path, fault):
    root = bundle(tmp_path / "run", 1)
    if fault == "missing":
        (root / "4.zip").unlink()
    elif fault == "zip":
        (root / "2.zip").write_bytes((root / "1.zip").read_bytes())
    else:
        name, key, value = {
            "failed": ("run", "conclusion", "failure"),
            "attempt": ("jobs", "run_attempt", 2),
            "commit": ("2", "sha", "a" * 40),
            "count": ("2", "shardCount", 2),
            "plan": ("2", "mode", "selected"),
            "linux": ("jobs", "labels", ["windows-latest"]),
            "workers": ("2", "workers", 3),
        }[fault]
        path = root / f"{name}.json"
        data = json.loads(path.read_text())
        obj = (
            data["jobs"][0] if name == "jobs" else data.get("report", data) if fault in {"count", "plan"} else data
        )
        obj[key] = value
        path.write_text(json.dumps(data))
    with pytest.raises((ValueError, OSError)):
        history.read_sample(root)


def test_skipped_modules_and_zero_times():
    xml = b"""<testsuites><testsuite name="pytest" tests="3" errors="0" failures="0" skipped="2">
    <testcase classname="" name="tests.test_a" time="0"><skipped/></testcase>
    <testcase classname="tests.test_b" name="test_b" time=".01"><skipped/></testcase>
    <testcase classname="tests.test_c.Foo" name="test_c" time="0"/>
    </testsuite></testsuites>"""
    totals, seen = history.timings(xml, {f"tests.test_{i}": i for i in "abc"})
    assert set(totals) == {"c"} and set(seen) == set("abc")


@pytest.mark.parametrize(
    "bad", ["<error/>", "<failure/>", 'time="-1"/>', 'time="NaN"/>', 'time="inf"/>', 'time="1"/>']
)
def test_reject_failed_invalid_or_unmapped_case(bad):
    node = (
        f'<testcase classname="tests.test_a" name="case" time="0">{bad}</testcase>'
        if bad.startswith("<")
        else f'<testcase classname="tests.test_a" name="case" {bad}'
    )
    data = f'<testsuites><testsuite name="pytest" tests="1" errors="0" failures="0" skipped="0">{node}</testsuite></testsuites>'
    with pytest.raises(ValueError):
        history.timings(data.encode(), {} if bad == 'time="1"/>' else {"tests.test_a": "a"})


def test_score_only_after_training_and_only_with_old_assignment(tmp_path):
    from scripts.ci import replay_pytest_shards as replay

    raw = history.generate([bundle(tmp_path / str(i), i) for i in range(1, 6)])
    holdout = bundle(tmp_path / "6", 6)
    stamp = "2026-12-31T00:00:00Z"
    end = "2026-12-31T00:00:10Z"
    for root in (holdout, tmp_path / "1"):
        run = json.loads((root / "run.json").read_bytes())
        (root / "run.json").write_text(json.dumps(dict(run, created_at=stamp)))
        jobs = json.loads((root / "jobs.json").read_bytes())
        for job in jobs["jobs"]:
            job["completed_at"] = end
            job["steps"].append(dict(name="Run the shard", started_at=stamp, completed_at=end))
        (root / "jobs.json").write_text(json.dumps(jobs))
    assert replay.simulate(holdout, raw) == (10, 10, 10, 10, 0, 40, 40)
    assert replay.finish(list("abcde"), dict.fromkeys("abcde", 8000)) == 16
    with pytest.raises(ValueError, match="training"):
        replay.simulate(tmp_path / "1", raw)
    artifacts = json.loads((holdout / "artifacts.json").read_bytes())
    first, second = (holdout / "1.zip").read_bytes(), (holdout / "2.zip").read_bytes()
    for i, data, module in [(1, second, 2), (2, first, 1)]:
        with ZipFile(io.BytesIO(data)) as z:
            xml = z.read(f"shard-{module}.xml")
        path = holdout / f"{i}.zip"
        with ZipFile(path, "w") as z:
            z.writestr(f"shard-{i}.xml", xml)
        artifacts["artifacts"][i-1]["digest"] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    (holdout / "artifacts.json").write_text(json.dumps(artifacts))
    with pytest.raises(ValueError, match="round robin"):
        replay.simulate(holdout, raw)


def test_duplicate_cases_cannot_inflate_file_costs():
    xml = b"""<testsuites><testsuite name="pytest" tests="2" errors="0" failures="0" skipped="0">
    <testcase classname="tests.test_a.Case" name="one[x]" time="1"/>
    <testcase classname="tests.test_a.Case" name="one[x]" time="1"/>
    </testsuite></testsuites>"""
    with pytest.raises(ValueError, match="duplicate case"):
        history.timings(xml, {"tests.test_a": "tests/test_a.py"})
