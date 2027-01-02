"""Keep historical timing samples complete and reproducible."""

import hashlib
import io
import json
import subprocess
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
                "id": 100 + i,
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
                "id": 200 + i,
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


@pytest.fixture
def gh_sample(tmp_path):
    source = bundle(tmp_path / "source", 1)
    paths = json.loads((source / "paths.json").read_bytes())
    responses = {
        "actions/runs/1": (source / "run.json").read_bytes(),
        "actions/runs/1/jobs": (source / "jobs.json").read_bytes(),
        "actions/runs/1/artifacts": (source / "artifacts.json").read_bytes(),
        f"git/trees/{'1' * 40}": b'{"tree":[{"path":"tests","sha":"test-tree"}]}',
        "git/trees/test-tree?recursive=1": json.dumps(
            {"truncated": False, "tree": [dict(path=Path(p).name, type="blob", mode="100644") for p in paths]}
        ).encode(),
    }
    for i in range(1, 5):
        report = json.loads((source / f"{i}.json").read_bytes())["report"]
        responses[f"actions/jobs/{100 + i}/logs"] = (
            b"\x1b[32mRun the shard\x1b[0m\n"
            b"pytest -n 4 --dist=loadfile --max-worker-restart=0\n"
            b"PYTEST_SHARD " + json.dumps(report).encode() + b"\n"
        )
        responses[f"actions/artifacts/{200 + i}/zip"] = (source / f"{i}.zip").read_bytes()
    return source, responses


def mock_gh(monkeypatch, responses, *, legacy, log_error=None, require_log_pipes=False):
    calls = []

    def run(args, *, check=False, stdout=None, stderr=None, capture_output=False, timeout):
        flag = "--allow-escape-sequences"
        assert args[:2] == ["gh", "api"] and timeout == 180
        (endpoint,) = [arg for arg in args[2:] if arg != flag]
        prefix = "repos/Hyprial/mobe/"
        assert endpoint.startswith(prefix)
        path = endpoint.removeprefix(prefix)
        is_log = path.startswith("actions/jobs/") and path.endswith("/logs")
        opted_in = flag in args
        assert capture_output or stdout == subprocess.PIPE
        assert is_log or not opted_in
        if is_log and require_log_pipes:
            assert capture_output or stderr == subprocess.PIPE
        calls.append((path, opted_in))
        body = responses[path]
        diagnostic = b"\x1b[31mjob log stderr sentinel\x1b[0m\n" if is_log else b""
        if is_log and log_error is not None:
            result = subprocess.CompletedProcess(args, 1, body, log_error + diagnostic)
        elif is_log and legacy and opted_in:
            result = subprocess.CompletedProcess(args, 1, b"", b"unknown flag: --allow-escape-sequences\n" + diagnostic)
        elif is_log and not legacy and not opted_in:
            result = subprocess.CompletedProcess(
                args,
                1,
                b"",
                b"the response contains terminal escape sequences; pass --allow-escape-sequences to output it anyway",
            )
        elif body is None:
            result = subprocess.CompletedProcess(args, 1, b"", b"gh: HTTP 503\n")
        else:
            result = subprocess.CompletedProcess(args, 0, body, diagnostic)
        if check:
            result.check_returncode()
        return result

    monkeypatch.setattr(history.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("legacy", [False, True], ids=["new-gh", "old-gh"])
def test_collect_accepts_colored_job_logs(tmp_path, monkeypatch, gh_sample, legacy, capfd):
    source, responses = gh_sample
    calls = mock_gh(monkeypatch, responses, legacy=legacy, require_log_pipes=True)
    root = tmp_path / "history" / "1"

    history.collect(root, 1)

    assert history.read_sample(root) == history.read_sample(source)
    assert {p.name: p.read_bytes() for p in root.iterdir()} == {p.name: p.read_bytes() for p in source.iterdir()}
    assert list(root.parent.iterdir()) == [root]
    assert set(tmp_path.iterdir()) == {source, root.parent}
    assert capfd.readouterr() == ("", "")
    for i in range(1, 5):
        path = f"actions/jobs/{100 + i}/logs"
        assert [used_flag for endpoint, used_flag in calls if endpoint == path] == (
            [True, False] if legacy else [True]
        )


@pytest.mark.parametrize(
    "diagnostic",
    [b"gh: HTTP 503\n", b"gh: HTTP 503\nunknown flag: --allow-escape-sequences\n"],
    ids=["http-error", "unknown-flag-on-second-line"],
)
def test_collect_does_not_retry_other_log_failures(tmp_path, monkeypatch, gh_sample, diagnostic, capfd):
    source, responses = gh_sample
    calls = mock_gh(monkeypatch, responses, legacy=False, log_error=diagnostic, require_log_pipes=True)
    root = tmp_path / "history" / "1"
    log = "actions/jobs/101/logs"

    with pytest.raises(subprocess.CalledProcessError) as error:
        history.collect(root, 1)

    assert error.value.returncode == 1
    assert error.value.stdout == responses[log]
    assert error.value.stderr.startswith(diagnostic)
    assert [call for call in calls if call[0].endswith("/logs")] == [(log, True)]
    assert list(tmp_path.iterdir()) == [source]
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("failure", ["download", "validation"])
def test_failed_collect_leaves_no_directory_and_can_retry(tmp_path, monkeypatch, gh_sample, failure):
    source, responses = gh_sample
    root = tmp_path / "history" / "1"
    path = "actions/artifacts/203/zip" if failure == "download" else "actions/artifacts/204/zip"
    good_artifact = responses[path]
    calls = mock_gh(monkeypatch, responses, legacy=True)
    if failure == "download":
        responses[path] = None
        with pytest.raises(subprocess.CalledProcessError):
            history.collect(root, 1)
    else:
        responses[path] = b"corrupt artifact"
        with pytest.raises(ValueError, match="artifact mismatch"):
            history.collect(root, 1)
    assert calls.count((path, False)) == 1
    assert list(tmp_path.iterdir()) == [source]

    responses[path] = good_artifact
    history.collect(root, 1)
    assert history.read_sample(root) == history.read_sample(source)
    assert list(root.parent.iterdir()) == [root]


def test_collect_rolls_back_after_parent_mkdir_failure(tmp_path, monkeypatch, gh_sample):
    source, responses = gh_sample
    mock_gh(monkeypatch, responses, legacy=True)
    existing = tmp_path / "existing"
    existing.mkdir()
    first = existing / "history"
    second = first / "nested"
    root = second / "1"
    denial = PermissionError("injected second parent mkdir failure")
    mkdir = Path.mkdir

    def reject_second(path, *args, **kwargs):
        if path == second and first.is_dir():
            raise denial
        return mkdir(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "mkdir", reject_second)
        with pytest.raises(PermissionError) as error:
            history.collect(root, 1)

    assert error.value is denial
    assert set(tmp_path.iterdir()) == {source, existing}
    assert list(existing.iterdir()) == []
    history.collect(root, 1)
    assert history.read_sample(root) == history.read_sample(source)


@pytest.mark.parametrize("concurrent", ["none", "sibling-file", "replaced-parent"])
def test_collect_rolls_back_after_rename_failure(tmp_path, monkeypatch, gh_sample, concurrent):
    source, responses = gh_sample
    mock_gh(monkeypatch, responses, legacy=True)
    existing = tmp_path / "existing"
    existing.mkdir()
    first = existing / "history"
    second = first / "nested"
    root = second / "1"
    sibling = first / "peer.txt"
    moved = existing / "peer-dir"
    denial = PermissionError("injected sample rename failure")
    rename = Path.rename

    def reject_publication(staged, target):
        if target != root:
            return rename(staged, target)
        assert (staged / "paths.json").is_file()
        assert first.is_dir() and second.is_dir() and not root.exists()
        if concurrent == "sibling-file":
            sibling.write_bytes(b"peer data")
        elif concurrent == "replaced-parent":
            rename(second, moved)
            second.mkdir()
        raise denial

    with monkeypatch.context() as fault:
        fault.setattr(Path, "rename", reject_publication)
        with pytest.raises(PermissionError) as error:
            history.collect(root, 1)

    assert error.value is denial
    assert set(tmp_path.iterdir()) == {source, existing}
    if concurrent == "sibling-file":
        assert list(existing.iterdir()) == [first]
        assert list(first.iterdir()) == [sibling]
        assert sibling.read_bytes() == b"peer data"
    elif concurrent == "replaced-parent":
        assert set(existing.iterdir()) == {first, moved}
        assert list(first.iterdir()) == [second]
        assert list(second.iterdir()) == list(moved.iterdir()) == []
    else:
        assert list(existing.iterdir()) == []
    history.collect(root, 1)
    assert history.read_sample(root) == history.read_sample(source)


def test_collect_preserves_existing_valid_sample(tmp_path, monkeypatch, gh_sample):
    root, responses = gh_sample
    original = {p.name: p.read_bytes() for p in root.iterdir()}
    calls = mock_gh(monkeypatch, responses, legacy=False)

    with pytest.raises(FileExistsError):
        history.collect(root, 1)

    assert not calls
    assert list(tmp_path.iterdir()) == [root]
    assert {p.name: p.read_bytes() for p in root.iterdir()} == original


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
