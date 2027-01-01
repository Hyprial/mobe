"""Prove isolated concurrent execution, complete checkpoints and bounded log detail."""

from dataclasses import replace
import json
from pathlib import Path
import sys
import threading

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import catalog, execute, fixtures

SHA = "b" * 40
BATCH = "a" * 64


def samples(count):
    return [
        catalog.Case(3181, f"F27.{i:02d}", "sample", f"test-{i}.py", ("action",))
        for i in range(1, count + 1)
    ]


def test_four_workers_group_by_file_and_report_once(tmp_path, monkeypatch, capsys):
    cases = samples(6)
    cases.extend(
        [
            replace(cases[0], code="G02"),
            replace(cases[0], code="G03", scope="deferred"),
            replace(cases[1], code="G04", test=None),
        ]
    )
    folder = tmp_path / "report"
    folder.mkdir()
    calls = []
    first_wave = threading.Barrier(4, timeout=5)
    lock = threading.Lock()
    active = peak = 0

    def capture(path, items, sha, batch, work):
        nonlocal active, peak
        assert (sha, batch, work) == (SHA, BATCH, tmp_path)
        with lock:
            active += 1
            peak = max(active, peak)
            calls.append((path, [item.code for item in items]))
            initial = len(calls) <= 4
        if initial:
            first_wave.wait()
        with lock:
            active -= 1
        return {
            item.code: {"status": "FAIL" if item.code == "G02" else "PASS"}
            for item in items
        }

    monkeypatch.setattr(execute, "run_file", capture)
    execute.run(cases, SHA, BATCH, tmp_path)
    assert peak == 4
    assert len(calls) == len(dict(calls)) == 6
    assert dict(calls)["test-1.py"] == ["F27.01", "G02"]
    results = json.loads((folder / "results.json").read_text())
    assert list(results) == [c.code for c in cases[:7]]
    assert results["G02"]["status"] == "FAIL"
    timings = json.loads((folder / "timings.json").read_text())
    assert (timings["sha"], timings["batch"], timings["workers"]) == (SHA, BATCH, 4)
    assert timings["total"] == len(timings["scripts"]) == 6
    assert (timings["mapped_ids"], timings["required_ids"]) == (7, 8)
    assert all(t["seconds"] >= 0 for t in timings["scripts"])
    assert {t["path"] for t in timings["scripts"]} == set(dict(calls))
    log = capsys.readouterr().out
    assert "6/6" in log and "G02" in log and "FAIL" in log


def test_team_starts_early_and_keeps_its_own_result(tmp_path, monkeypatch, capsys):
    cases = samples(8)
    cases.append(replace(cases[0], code="team", scope="team", test="team.py"))
    folder = tmp_path / "report"
    folder.mkdir()
    monkeypatch.setattr(
        execute,
        "run_file",
        lambda _, items, *_args: {
            c.code: {"status": "BLOCKED" if c.code == "team" else "PASS"} for c in items
        },
    )
    execute.run(cases, SHA, BATCH, tmp_path)
    out = capsys.readouterr().out
    assert "Starting 1/9 team.py" in out and "8/8" in out
    assert list(cli.read(folder / "results.json")) == [c.code for c in cases]
    assert cli.read(folder / "results.json")["team"]["status"] == "BLOCKED"
    assert cli.read(folder / "timings.json")["mapped_ids"] == 8


def test_subprocess_private_temp_and_failure_preserved(tmp_path, monkeypatch, capsys):
    cases = samples(5)
    folder = tmp_path / "report"
    folder.mkdir()
    for case in cases:
        (tmp_path / case.test).write_text("""import os, json, pathlib, tempfile
request = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
home = pathlib.Path(os.environ["HOME"])
temp = pathlib.Path(tempfile.gettempdir())
assert temp.resolve().is_relative_to(home.resolve())
assert 'GITHUB_TOKEN' not in os.environ
print('private-' + request['token'])
code = next(iter(request['cases']))
pathlib.Path(code).write_text(str(home))
if code == 'F27.02':
    raise SystemExit(1)
request.pop('cases')
request['results'] = {code: {'action': 'PASS'}}
pathlib.Path(os.environ["MOBE_PRODUCT_RESULTS"]).write_text(json.dumps(request))
""")
    monkeypatch.setattr(execute, "ROOT", tmp_path)
    monkeypatch.setattr(execute, "python_executable", lambda: sys.executable)
    monkeypatch.setenv("GITHUB_TOKEN", "not-for-children")
    execute.run(cases, SHA, BATCH, tmp_path)
    results = json.loads((folder / "results.json").read_text())
    assert results.pop("F27.02") == {"status": "BLOCKED", "reason": "exit 1"}
    assert len(results) == 4 and all(
        row["status"] == "PASS" for row in results.values()
    )
    homes = {Path((tmp_path / case.code).read_text()) for case in cases}
    assert len(homes) == 5 and not any(home.exists() for home in homes)
    data = capsys.readouterr().out + (folder / "timings.json").read_text()
    assert "private-" not in data and "not-for-children" not in data


def test_empty_batch_and_heartbeat_while_waiting(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "report"
    folder.mkdir()
    execute.run([], SHA, BATCH, tmp_path)
    assert json.loads((folder / "results.json").read_text()) == {}
    assert json.loads((folder / "timings.json").read_text())["scripts"] == []
    real_wait = execute.wait
    first = True

    def tick(pending, timeout, return_when):
        nonlocal first
        assert 0 <= timeout <= 60
        if first:
            first = False
            return set(), set(pending)
        return real_wait(pending, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(execute, "wait", tick)
    monkeypatch.setattr(
        execute, "run_file", lambda *_: {"F27.01": {"status": "BLOCKED"}}
    )
    execute.run(samples(1), SHA, BATCH, tmp_path)
    out = capsys.readouterr().out
    assert "0/1" in out and "running" in out and "test-1.py" in out
    assert "1/1" in out and "BLOCKED" in out


def test_local_relay_and_build_cache_are_owned_by_the_batch(tmp_path, monkeypatch):
    tools = tmp_path / "test-tools"
    tools.mkdir()
    relay = tools / "mobe-tailcat-labrelay"
    calls = []

    def prepare(args, **kwargs):
        calls.append(kwargs["env"])
        Path(args[args.index("-o") + 1]).write_bytes(b"relay")

    monkeypatch.setattr(fixtures.subprocess, "run", prepare)
    monkeypatch.setenv("GOMODCACHE", "/unrelated")
    monkeypatch.setenv("GOCACHE", "/unrelated")
    monkeypatch.setenv("MOBE_TAILCAT_LABRELAY", "/unrelated")
    fixtures._relay(relay, tmp_path)
    relay.chmod(0o700)
    (tmp_path / "report").mkdir()
    seen = []

    def probe(args, **kwargs):
        seen.append(kwargs["env"])
        raise OSError("no execution")

    monkeypatch.setattr(execute.subprocess, "run", probe)
    execute.run(samples(2), SHA, BATCH, tmp_path)
    assert len(seen) == 2
    for child in seen:
        for key in ("GOCACHE", "GOMODCACHE"):
            assert child[key] == calls[0][key]
            assert Path(child[key]).is_relative_to(tmp_path)
        assert child["MOBE_TAILCAT_LABRELAY"] == str(relay)
        assert "GITHUB_TOKEN" not in child


def test_summary_and_checkpoints_are_not_final_verdicts(tmp_path, monkeypatch):
    folder = tmp_path / "report"
    folder.mkdir()
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(catalog, "load", lambda _: samples(6))
    cli.save(
        folder / "identity.json",
        {
            "catalog": catalog.digest(catalog.SOURCE),
            "suite": "all",
            "sha": SHA,
            "batch": BATCH,
        },
    )

    def capture(path, cases, *args):
        if path == "test-5.py":
            assert not (tmp_path / "finished").exists()
            assert cli.read(folder / "results.json")
        return {cases[0].code: {"status": "FAIL"}}

    monkeypatch.setattr(execute, "run_file", capture)
    cli.run(tmp_path)
    text = summary.read_text()
    assert "6/6" in text and "4 路" in text and "FAIL" in text
    assert "READY_FOR_MANUAL_TEST" not in text
    assert (tmp_path / "finished").read_text() == catalog.digest(
        folder / "results.json"
    )
    assert not (folder / "verdict.json").exists()
