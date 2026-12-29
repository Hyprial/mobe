"""The adapter remains authoritative even when a peer or the fixture goes away."""

from contextlib import contextmanager

import pytest

from scripts.ci.project_release.lab import entry


@pytest.mark.parametrize(
    "code,expected",
    [
        ("F27.02", "relay"),
        ("F26.04", "relay"),
        ("F06.05", "relay"),
        ("F30.06", "phone"),
        ("F30.08", "phone"),
    ],
)
def test_missing_transport_never_runs_with_an_ambient_login(
    monkeypatch, tmp_path, code, expected
):
    monkeypatch.delenv("MOBE_PRODUCT_LAB_ENDPOINT", raising=False)
    for name in ("GH_TOKEN", "MOBE_STAGING_ACCOUNTS_JSON", "SSH_AUTH_SOCK"):
        monkeypatch.setenv(name, "not-available")

    def forbidden():
        pytest.fail("adapter ran with no fixture")

    item = entry.run(tmp_path, {}, "A", code, forbidden)
    assert item["reason"] == expected and item["status"] == "BLOCKED"


@pytest.mark.parametrize(
    "status,expected", [("FAIL", "FAIL"), ("PASS", "BLOCKED"), ("BLOCKED", "BLOCKED")]
)
def test_bad_cleanup_never_approves_and_does_not_mask_failure(
    monkeypatch, tmp_path, status, expected
):
    monkeypatch.setenv("MOBE_PRODUCT_LAB_ENDPOINT", "lab.invalid:5443")

    @contextmanager
    def interrupted(*args):
        yield
        raise TimeoutError("private data")

    monkeypatch.setattr(entry, "prepare", interrupted)
    row = entry.run(tmp_path, {}, "A", "F26.04", lambda: {"status": status})
    assert row["status"] == expected
    assert "private data" not in str(row)


def test_cannot_green_unread_with_two_different_personal_spaces(monkeypatch, tmp_path):
    monkeypatch.setenv("MOBE_PRODUCT_LAB_ENDPOINT", "lab.invalid:5443")

    @contextmanager
    def ready(work, info, role, code, progress):
        progress["sameSpace"] = False
        yield

    monkeypatch.setattr(entry, "prepare", ready)
    result = entry.run(tmp_path, {}, "A", "F27.02", lambda: {"status": "PASS"})
    assert result["status"] == "BLOCKED" and result["reason"] == "personal-space"
    result = entry.run(tmp_path, {}, "B", "F27.02", lambda: {"status": "FAIL"})
    assert result["status"] == "FAIL"


def test_adapter_runs_only_inside_an_active_lab_and_times_just_the_operation(
    monkeypatch, tmp_path
):
    import json
    from scripts.ci.project_release import catalog, device_jobs, paired
    from tests.tooling.ci.project_release.devices.test_device_jobs import (
        identity,
        inventory,
    )

    info = identity()
    case = inventory(monkeypatch)
    info["catalog"] = catalog.digest(catalog.SOURCE)
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9443")
    for name, key in [
        ("GITHUB_RUN_ID", "run"),
        ("GITHUB_SHA", "controller"),
        ("GITHUB_RUN_ATTEMPT", "attempt"),
    ]:
        monkeypatch.setenv(name, info[key])
    monkeypatch.setenv("PAIR_ROLE", "A")
    (tmp_path / "installed.json").write_text(json.dumps(info["installed"]))
    seen = []

    def trust(work, meta, side):
        assert (work, meta, side) == (tmp_path, info, "A")
        seen.append("trust")
        return "opaque"

    @contextmanager
    def prep(work, meta, role, code, progress):
        assert (work, meta, role, code) == (tmp_path, info, "A", case.code)
        assert progress["tls"] == "opaque"
        seen.append("enter")
        progress["sameSpace"] = True
        yield
        seen.append("exit")

    def clock():
        seen.append("time")
        return len(seen)

    def launch(test, cases, sha, batch, work, *, pair):
        assert (
            pair["marker"]
            and pair["role"] == "A"
            and pair["session"] == paired.session(info, case.code)
        )
        seen.append("operate")
        return {case.code: {"status": "BLOCKED", "reason": "not-observed"}}

    monkeypatch.setattr(entry, "trust", trust)
    monkeypatch.setattr(entry, "prepare", prep)
    monkeypatch.setattr(device_jobs.time, "time_ns", clock)
    monkeypatch.setattr(device_jobs.execute, "run_file", launch)
    device_jobs.worker(tmp_path, info)
    assert seen == ["trust", "enter", "time", "operate", "time", "exit"]
    row = json.loads((tmp_path / "receipt.json").read_text())["cases"][case.code]
    assert row["reason"] == "not-observed" and row["started"] == 3 and row["ended"] == 5


def test_running_lab_requires_published_identity_of_both_peers(monkeypatch):
    from scripts.ci.project_release import device_jobs, source
    from tests.tooling.ci.project_release.devices.test_device_jobs import (
        identity,
        ready,
    )

    calls = []

    def jobs(path):
        calls.append(path)
        peers = [ready(role) for role in ("A", "B")]
        for job in peers[: len(calls)]:
            job["steps"].append(
                {"name": "Publish public lab identity", "conclusion": "success"}
            )
        return {"jobs": peers}

    monkeypatch.setattr(source, "api", jobs)
    monkeypatch.setattr(device_jobs.time, "sleep", lambda delay: None)
    device_jobs.rendezvous(identity(), lab=True)
    assert len(calls) == 2


def test_different_personal_space_is_distinct_from_the_wrong_account():
    from scripts.ci.project_release import paired

    assert "个人空间" in paired.BLOCKED["personal-space"]
    assert paired.BLOCKED["account"] != paired.BLOCKED["personal-space"]


def test_existing_fixture_failure_reason_survives_missing_transport(
    monkeypatch, tmp_path
):
    from scripts.ci.project_release import device_jobs
    from tests.tooling.ci.project_release.devices.test_device_jobs import (
        identity,
        inventory,
    )

    case = inventory(monkeypatch)
    monkeypatch.delenv(entry.ENDPOINT, raising=False)
    monkeypatch.setattr(
        device_jobs.execute,
        "run_file",
        lambda *a, **kw: {case.code: {"status": "BLOCKED", "reason": "device"}},
    )
    from scripts.ci.project_release import paired

    (tmp_path / "device-lab" / paired.session(identity(), case.code) / "B").mkdir(
        parents=True
    )
    assert (
        device_jobs.run_case(tmp_path, identity(), "B", case, None)["reason"]
        == "device"
    )


@pytest.mark.parametrize(
    "suite,expected",
    [("all", False), ("3176", True), ("3181", True), ("3182", False), ("3178", False)],
)
def test_only_manually_selected_desktop_modules_can_probe_without_scripts(
    monkeypatch, suite, expected
):
    from dataclasses import replace
    from scripts.ci.project_release import catalog, device_jobs
    from tests.tooling.ci.project_release.devices.test_device_jobs import identity

    info = {**identity(), "suite": suite}
    cases = [replace(c, pair_test=None) for c in catalog.load(suite)]
    monkeypatch.setattr(catalog, "load", lambda _: cases)
    monkeypatch.delenv(entry.ENDPOINT, raising=False)
    assert not device_jobs.lab_active(info)
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9443")
    assert device_jobs.lab_active(info) is expected


def test_probe_without_adapters_never_supplies_product_evidence(
    tmp_path, monkeypatch, capsys
):
    import json
    from scripts.ci.project_release import device_jobs
    from tests.tooling.ci.project_release.devices.test_device_jobs import (
        identity,
        inventory,
    )

    info = identity()
    inventory(monkeypatch, registered=False)
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9443")
    monkeypatch.setenv("PAIR_ROLE", "B")
    for name, key in (
        ("GITHUB_RUN_ID", "run"),
        ("GITHUB_SHA", "controller"),
        ("GITHUB_RUN_ATTEMPT", "attempt"),
    ):
        monkeypatch.setenv(name, info[key])
    (tmp_path / "installed.json").write_text(json.dumps(info["installed"]))
    monkeypatch.setattr(entry, "trust", lambda *_: "opaque")

    @contextmanager
    def ready(work, meta, role, code, progress):
        assert progress["tls"] == "opaque" and code == "lab-preflight"
        print("private-data")
        progress["sameSpace"] = False
        yield

    monkeypatch.setattr(entry, "prepare", ready)
    device_jobs.worker(tmp_path, info)
    message = capsys.readouterr().out
    assert "preflight" in message and "private-data" not in message
    assert "personal-space" in message
    assert json.loads((tmp_path / "receipt.json").read_text())["cases"] == {}


def test_malformed_history_is_not_an_empty_test_group():
    from scripts.ci.project_release.lab import rooms

    assert not rooms.empty({})
    assert not rooms.empty("")
