"""Exercise run, attempt, installation and role isolation without a real account."""

from dataclasses import replace
import hashlib
import json
import shutil
import zipfile

import pytest

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import catalog, device_jobs, packages, paired, source
from tests.tooling.ci.project_release.devices.samples import receipts

SHA = "b" * 40
WHEEL = "mobe-fake-macosx_13_0_arm64.whl"
BODY = b"fixture wheel for archive transport only"
GOOD = {"status": "PASS", "checks": dict.fromkeys(catalog.DEFAULT_CHECKS, "PASS")}


def identity():
    info = {
        "suite": "3181",
        "run": "55",
        "attempt": "3",
        "controller": "a" * 40,
        "catalog": catalog.digest(catalog.SOURCE),
        "sha": SHA,
        "gate": 8,
        "track": "diagnostic",
        "parts": {},
        "installed": {
            "file": WHEEL,
            "sha256": hashlib.sha256(BODY).hexdigest(),
            "source": SHA,
            "version": "0.5.7+gbbbbbbb",
        },
    }
    body = {k: info[k] for k in ("sha", "track", "parts", "installed")}
    info["batch"] = hashlib.sha256(
        json.dumps(body, sort_keys=True).encode()
    ).hexdigest()
    return info


@pytest.fixture
def work(tmp_path, monkeypatch):
    info = identity()
    for key, field in (
        ("GITHUB_SHA", "controller"),
        ("GITHUB_RUN_ID", "run"),
        ("GITHUB_RUN_ATTEMPT", "attempt"),
    ):
        monkeypatch.setenv(key, info[field])
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    folder = tmp_path / "report"
    folder.mkdir()
    cli.save(folder / "identity.json", info)
    cli.save(folder / "results.json", {"F27.02": GOOD})
    (tmp_path / "finished").write_text(catalog.digest(folder / "results.json"))
    return tmp_path


def inventory(monkeypatch, registered=True):
    base = next(c for c in catalog.load("3181") if c.code == "F27.02")
    case = replace(base, test="local.py", pair_test="second.py" if registered else None)
    monkeypatch.setattr(catalog, "load", lambda suite: [case])
    return case


def test_device_preparation_also_runs_when_business_script_is_missing(
    work, monkeypatch
):
    inventory(monkeypatch, registered=False)
    device_jobs.stage(work)
    path = work / "handoff.json"
    assert (work / "out").read_text().strip() == "digest=" + catalog.digest(path)
    assert set(cli.read(path)) == {"identity", "single"}
    assert not device_jobs.selected(identity())


def test_non_device_group_keeps_one_job(work, monkeypatch):
    monkeypatch.setattr(catalog, "load", lambda suite: [])
    device_jobs.stage(work)
    assert not (work / "handoff.json").exists()


@pytest.mark.parametrize(
    "fault",
    ["batch", "catalog", "attempt", "run", "controller", "single", "source", "gate"],
)
def test_no_handoff_for_invalid_plan(work, monkeypatch, fault):
    inventory(monkeypatch)
    path = work / "report/identity.json"
    info = cli.read(path)
    if fault == "single":
        (work / "finished").write_text("different")
    elif fault == "source":
        info["installed"]["source"] = "different"
    elif fault == "gate":
        info["gate"] = None
    else:
        info[fault] = "different"
    cli.save(path, info)
    with pytest.raises(ValueError):
        device_jobs.stage(work)
    assert not (work / "handoff.json").exists()


def test_rejected_handoff_on_another_attempt_or_if_tampered(work, monkeypatch):
    inventory(monkeypatch)
    device_jobs.stage(work)
    path = work / "handoff.json"
    monkeypatch.setenv("PAIR_PLAN_DIGEST", catalog.digest(path))
    assert device_jobs.read_plan(work)["identity"] == identity()
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "4")
    with pytest.raises(ValueError, match="run, attempt"):
        device_jobs.read_plan(work)
    path.write_text("{}")
    with pytest.raises(ValueError, match="handoff"):
        device_jobs.read_plan(work)


def test_installation_is_reverified_on_each_worker(work, monkeypatch):
    info = identity()
    monkeypatch.setattr(packages, "install", lambda *args: {"file": "other"})
    with pytest.raises(ValueError, match="install"):
        device_jobs.installed(work, info)
    assert not (work / "installed.json").exists()
    monkeypatch.setattr(packages, "install", lambda *args: info["installed"])
    device_jobs.installed(work, info)
    assert cli.read(work / "installed.json") == info["installed"]


@pytest.mark.parametrize("track", ["diagnostic", "internal", "stable"])
@pytest.mark.parametrize("fault", ["ok", "other-bytes", "other-id"])
def test_no_rebuild_and_no_cross_batch_package(work, monkeypatch, track, fault):
    info = identity()
    info["track"] = track
    record = {"id": 1, "digest": "sha256:" + "d" * 64}

    def attempt(part, ref, sha, mode):
        assert (part, ref, sha, mode) == ("wheels", "101/4", SHA, track)
        return {"id": 101, "run_attempt": 4}

    def artifact(run, name):
        if track == "diagnostic":
            assert run["id"] == 55 and name == "diagnostic-cli-55-3"
        else:
            assert run["id"] == 101 and name == f"mobe-wheels-{track}-{SHA}-4"
        return record

    def download(found, path):
        assert found == record
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(WHEEL, b"other" if fault == "other-bytes" else BODY)

    monkeypatch.setattr(source, "attempt", attempt)
    monkeypatch.setattr(source, "artifact", artifact)
    monkeypatch.setattr(source, "download", download)
    if track != "diagnostic":
        info["parts"] = {
            "wheels": {
                "run": "101/4",
                "artifact": 9 if fault == "other-id" else 1,
                "digest": record["digest"],
            }
        }
    elif fault == "other-id":
        info["installed"]["file"] = "../not-a-wheel"
    if fault == "ok":
        packages.paired_wheel(work, info)
        assert (work / "wheels" / WHEEL).read_bytes() == BODY
    else:
        with pytest.raises(ValueError):
            packages.paired_wheel(work, info)


def ready(role):
    return {
        "name": f"Product device {role}",
        "steps": [{"name": "Verify paired installation", "conclusion": "success"}],
    }


def test_barrier_waits_for_both_machines_in_this_attempt(monkeypatch):
    calls = []

    def jobs(path):
        assert path == "actions/runs/55/attempts/3/jobs?per_page=100"
        calls.append(path)
        return {"jobs": [ready("A"), ready("B") if len(calls) == 2 else ready("A")]}

    monkeypatch.setattr(source, "api", jobs)
    monkeypatch.setattr(device_jobs.time, "sleep", lambda seconds: None)
    device_jobs.rendezvous(identity())
    assert len(calls) == 2
    monkeypatch.setattr(
        source,
        "api",
        lambda path: {"jobs": [ready("A"), {**ready("B"), "conclusion": "cancelled"}]},
    )
    with pytest.raises(ValueError, match="peer"):
        device_jobs.rendezvous(identity())
    with pytest.raises(TimeoutError):
        device_jobs.rendezvous(identity(), timeout=0)


@pytest.mark.parametrize(
    "mode",
    ["both", "missing", "corrupt", "failed-job", "actual-failure", "missing-install"],
)
def test_two_workers_produce_one_report_and_fail_closed(work, monkeypatch, mode):
    case = inventory(monkeypatch)
    device_jobs.stage(work)
    info = identity()
    monkeypatch.setenv("PAIR_PLAN_DIGEST", catalog.digest(work / "handoff.json"))
    monkeypatch.setenv(
        "PAIR_JOBS_RESULT",
        "failure" if mode in {"failed-job", "actual-failure"} else "success",
    )
    data = device_jobs.read_plan(work)

    def launch(test, cases, sha, batch, folder, *, pair):
        assert (
            test == case.pair_test
            and cases == [case]
            and sha == SHA
            and batch == info["batch"]
        )
        assert pair["session"] == paired.session(info, case.code)
        role = pair["role"]
        assert role == folder.name and ("marker" in pair) == (role == "A")
        witness = receipts(cases, info)[role]["cases"][case.code]["witness"]
        if mode == "actual-failure" and role == "A":
            return {
                case.code: {
                    "status": "FAIL",
                    "checks": {**GOOD["checks"], "action": "FAIL"},
                }
            }
        return {case.code: {**GOOD, "witness": witness}}

    monkeypatch.setattr(device_jobs.execute, "run_file", launch)
    intervals = iter((100, 200, 130, 230))
    monkeypatch.setattr(device_jobs.time, "time_ns", lambda: next(intervals))
    for role in paired.ROLES:
        folder = work / role
        folder.mkdir()
        monkeypatch.setenv("PAIR_ROLE", role)
        cli.save(
            folder / "installed.json",
            info["installed"] if mode != "missing-install" else {},
        )
        if mode == "missing-install":
            with pytest.raises(ValueError, match="local install"):
                device_jobs.worker(folder, info)
            assert not (folder / "receipt.json").exists()
            continue
        device_jobs.worker(folder, info)
        dest = work / "receipts" / f"device-55-3-{role}"
        dest.mkdir(parents=True)
        if role == "B" and mode in {"missing", "actual-failure"}:
            continue
        if role == "B" and mode == "corrupt":
            (dest / "receipt.json").write_text("{")
        else:
            shutil.copyfile(folder / "receipt.json", dest / "receipt.json")
    (work / "finished").unlink()
    assert device_jobs.collect(work, data) == int(mode != "both")
    verdict = cli.read(work / "report/verdict.json")
    expected = {"both": "PASS", "actual-failure": "FAIL"}.get(mode, "BLOCKED")
    assert verdict["cases"][case.code]["status"] == expected
    assert verdict["cases"][case.code]["single"] == "PASS"
    assert verdict["verdict"] == "BLOCKED"
    assert "mobe-pair-" not in (work / "report/verdict.json").read_text()


def test_unregistered_daily_inventory_never_queues_empty_device_jobs(work, monkeypatch):
    inventory(monkeypatch, registered=False)
    monkeypatch.setattr(device_jobs.sessions, "probe", lambda path: "BLOCKED")
    cli.save(work / "report/identity.json", {**identity(), "suite": "all"})
    device_jobs.stage(work)
    assert cli.read(work / "report/identity.json")["local_sessions"] == "BLOCKED"
    assert not (work / "handoff.json").exists()
