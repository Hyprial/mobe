"""Scheduled lab use must preserve single-host evidence even without both runners."""

from dataclasses import replace

import pytest

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import (
    catalog,
    device_jobs,
    managed,
    packages,
    paired,
    report,
    source,
)
from tests.tooling.ci.project_release.devices.samples import receipts, with_adapters
from tests.tooling.ci.project_release.managed.test_dispatch import workflow
from tests.tooling.ci.project_release.managed.test_native import setup_pair

CONTROL = "b" * 40
STAMP = 1_801_000_000


@pytest.fixture
def clock(monkeypatch, tmp_path):
    for name, val in {
        "GITHUB_REF": "refs/heads/dev",
        "GITHUB_EVENT_NAME": "schedule",
        "GITHUB_REPOSITORY": source.REPO,
        "GITHUB_SHA": CONTROL,
        "GITHUB_RUN_ID": "521",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "PRODUCT_SUITE": "all",
        "PAIR_MANAGED": "true",
        "MOBE_PRODUCT_DAILY_PAIR": "enabled",
        "MOBE_PRODUCT_PAIR_READY_AT": str(STAMP),
        "PRODUCT_MANIFEST": "",
        "TARGET_SHA": "",
    }.items():
        monkeypatch.setenv(name, val)
    monkeypatch.delenv("MOBE_PRODUCT_MANAGED_PAIR", raising=False)
    monkeypatch.setattr(managed, "now", lambda: STAMP + 300, raising=False)
    monkeypatch.setattr(source, "daily_manifest", lambda sha, version: {})
    seen = []

    def verify(controller, requested):
        assert controller == requested == CONTROL
        seen.append(requested)
        return dict(
            sha=requested,
            controller=controller,
            version="0.5.7",
            gate=1,
            gate_attempt=1,
        )

    monkeypatch.setattr(source, "select_target", verify)
    return seen


def outputs(root):
    return dict(line.split("=", 1) for line in (root / "out").read_text().splitlines())


def test_schedule_pins_green_controller_once_before_diagnostic_build(clock, tmp_path):
    managed.admit()
    assert clock == [CONTROL]
    assert outputs(tmp_path) == {"sha": CONTROL, "version": "0.5.7+gbbbbbbb"}


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("GITHUB_EVENT_NAME", "workflow_dispatch"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_REF", "refs/heads/main"),
        ("GITHUB_REPOSITORY", "elsewhere/mobe"),
        ("PAIR_MANAGED", "false"),
        ("MOBE_PRODUCT_DAILY_PAIR", ""),
        ("MOBE_PRODUCT_PAIR_READY_AT", ""),
        ("MOBE_PRODUCT_PAIR_READY_AT", "true"),
        ("MOBE_PRODUCT_PAIR_READY_AT", str(STAMP - 1801)),
        ("MOBE_PRODUCT_PAIR_READY_AT", str(STAMP + 301)),
        ("PRODUCT_SUITE", "3181"),
        ("TARGET_SHA", "b" * 40),
        ("PRODUCT_MANIFEST", "{}"),
    ],
)
def test_schedule_rejects_replay_or_overrides(clock, monkeypatch, tmp_path, key, value):
    monkeypatch.setenv(key, value)
    monkeypatch.setenv("MOBE_PRODUCT_MANAGED_PAIR", "enabled")
    with pytest.raises(ValueError):
        managed.admit()
    assert not (tmp_path / "out").exists()


def test_no_private_job_if_gate_is_missing(clock, monkeypatch, tmp_path):
    def missing(*args):
        raise ValueError("no dev push")

    monkeypatch.setattr(source, "select_target", missing)
    with pytest.raises(ValueError, match="no dev push"):
        managed.admit()
    assert not (tmp_path / "out").exists()


def test_schedule_reuses_verified_internal_publish_without_rereading_other_commits(
    clock, tmp_path, monkeypatch
):
    jobs = workflow()["jobs"]
    assert "needs.pair-admission.outputs.published == ''" in jobs["pair-build"]["if"]
    host = jobs["acceptance"]
    assert (
        "needs.pair-admission.outputs.published != '' ||" in host["env"]["PAIR_MANAGED"]
    )
    (plan,) = [s for s in host["steps"] if s.get("id") == "plan"]
    assert (
        plan["env"]["PAIR_PUBLICATION"]
        == "${{ needs.pair-admission.outputs.published }}"
    )
    original = {"track": "internal", "pointer": {"sha256": "f" * 64}}
    monkeypatch.setattr(source, "daily_manifest", lambda sha, version: original)
    managed.admit()
    admission = outputs(tmp_path)
    assert admission["published"] == "f" * 64
    monkeypatch.setenv("PAIR_PUBLICATION", admission["published"])
    monkeypatch.setenv("TARGET_SHA", admission["sha"])
    used = []
    monkeypatch.setattr(
        packages, "acquire", lambda work, info, refs: used.append(refs) or refs
    )
    cli.plan(tmp_path)
    assert used == [original]
    assert outputs(tmp_path)["build"] == "false"
    assert cli.read(tmp_path / "report/identity.json")["managed"] is True
    assert clock == [CONTROL, CONTROL]


@pytest.mark.parametrize("sha,published", [("c" * 40, ""), (CONTROL, "f" * 64)])
def test_changed_package_input_never_reaches_device(
    clock, monkeypatch, tmp_path, sha, published
):
    monkeypatch.setenv("TARGET_SHA", sha)
    monkeypatch.setenv("PAIR_PUBLICATION", published)
    monkeypatch.setattr(packages, "acquire", lambda *a: pytest.fail("wrong package"))
    with pytest.raises(ValueError):
        cli.plan(tmp_path)


def for_daily():
    info = setup_pair()
    info.update(suite="all", controller=CONTROL, sha=CONTROL, run="521", attempt="1")
    info["installed"]["source"] = CONTROL
    info["batch"] = packages.batch(info)
    return info


def prepare(tmp_path, monkeypatch, info):
    folder = tmp_path / "report"
    folder.mkdir(exist_ok=True)
    (folder / "product-cases.json").write_bytes(catalog.SOURCE.read_bytes())
    cli.save(folder / "identity.json", info)
    cli.save(folder / "results.json", {"F27.02": {"status": "FAIL"}})
    (tmp_path / "finished").write_text(catalog.digest(folder / "results.json"))
    monkeypatch.setattr(device_jobs.sessions, "probe", lambda work: "PASS")
    device_jobs.stage(tmp_path)
    return cli.read(folder / "identity.json")


def test_handoff_checks_the_window_again_after_single_host(
    clock, tmp_path, monkeypatch
):
    monkeypatch.setattr(managed, "now", lambda: STAMP + 7201, raising=False)
    info = prepare(tmp_path, monkeypatch, for_daily())
    assert not (tmp_path / "handoff.json").exists()
    assert info["local_sessions"] == "PASS" and info["pair_unavailable"]
    assert cli.summarize(tmp_path) == 1
    final = cli.read(tmp_path / "report/verdict.json")
    assert final["cases"]["F27.02"]["status"] == "FAIL"
    assert final["cases"]["F26.04"]["paired"]["status"] == "BLOCKED"
    assert final["verdict"] == final["e2e"] == "BLOCKED"
    assert info["pair_unavailable"] in final["blockers"]


def test_unavailable_pair_retains_hosted_evidence(clock, tmp_path, monkeypatch):
    monkeypatch.setenv("PAIR_MANAGED", "false")
    info = for_daily()
    info.pop("managed")
    info["batch"] = packages.batch(info)
    saved = prepare(tmp_path, monkeypatch, info)
    assert saved["pair_unavailable"] and not (tmp_path / "handoff.json").exists()
    assert cli.summarize(tmp_path) == 1
    assert (
        cli.read(tmp_path / "report/verdict.json")["cases"]["F27.02"]["status"]
        == "FAIL"
    )


def test_failed_pair_build_runs_single_host_without_consuming_partial_wheels(
    clock, tmp_path, monkeypatch
):
    managed.admit()
    assert "published" not in outputs(tmp_path)
    host = workflow()["jobs"]["acceptance"]
    assert "!cancelled() && (!inputs.managed_pair ||" in host["if"]
    assert "needs.pair-build.result == 'success'" in host["env"]["PAIR_MANAGED"]
    monkeypatch.setenv("PAIR_MANAGED", "false")
    monkeypatch.setattr(packages, "acquire", lambda *args: pytest.fail("partial build"))
    select = source.select_target

    def daily(control, requested):
        assert requested == ""
        return select(control, control)

    def git(*args):
        if args[0] == "show":
            return "go 1.25.0"
        assert args[:3] == ("worktree", "add", "--detach") and args[-1] == CONTROL

    monkeypatch.setattr(source, "select_target", daily)
    monkeypatch.setattr(source, "git", git)
    cli.plan(tmp_path)
    assert outputs(tmp_path)["build"] == "true"
    info = cli.read(tmp_path / "report/identity.json")
    assert not info.get("managed") and info["parts"] == {}
    info["installed"] = for_daily()["installed"]
    info["batch"] = packages.batch(info)
    saved = prepare(tmp_path, monkeypatch, info)
    assert saved["pair_unavailable"] and not (tmp_path / "handoff.json").exists()
    assert cli.summarize(tmp_path) == 1
    final = cli.read(tmp_path / "report/verdict.json")
    assert final["cases"]["F27.02"]["status"] == "FAIL"
    assert final["cases"]["F26.04"]["paired"]["status"] == "BLOCKED"
    assert final["verdict"] == "BLOCKED"


def test_scheduled_pair_uses_same_batch_and_only_desktop_adapters(
    clock, tmp_path, monkeypatch
):
    info = prepare(tmp_path, monkeypatch, for_daily())
    out = outputs(tmp_path)
    assert out["managed"] == "true" and out["digest"] == catalog.digest(
        tmp_path / "handoff.json"
    )
    assert info["local_sessions"] == "PASS"
    monkeypatch.setenv("PAIR_PLAN_DIGEST", out["digest"])
    handoff = device_jobs.read_plan(tmp_path)
    assert (
        handoff["identity"] == info and handoff["single"]["F27.02"]["status"] == "FAIL"
    )
    cases = [
        replace(c, pair_test="test.py") if c.code in catalog.PAIRED else c
        for c in catalog.load("all")
    ]
    monkeypatch.setattr(catalog, "load", lambda suite: cases)
    assert {c.code for c in device_jobs.selected(info)} == {
        "F06.05",
        "F26.04",
        "F27.02",
    }
    assert {
        c.code for c in device_jobs.selected({**info, "managed": False})
    } == catalog.PAIRED
    assert (
        report.evaluate(cases, {}, info, True)["cases"]["F30.06"]["paired"]["status"]
        == "BLOCKED"
    )


def test_manual_and_scheduled_handoffs_cannot_be_interchanged(clock, monkeypatch):
    info = for_daily()
    device_jobs.validate(info)
    with pytest.raises(ValueError):
        device_jobs.validate({**info, "suite": "3181"})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    with pytest.raises(ValueError):
        device_jobs.validate(info)


def test_schedule_switch_off_cannot_be_replaced_by_manual_approval(clock, monkeypatch):
    monkeypatch.setenv("MOBE_PRODUCT_DAILY_PAIR", "")
    monkeypatch.setenv("MOBE_PRODUCT_MANAGED_PAIR", "enabled")
    with pytest.raises(ValueError):
        device_jobs.validate(for_daily())


def test_phone_only_inventory_does_not_reserve_desktops(clock, tmp_path, monkeypatch):
    cases = with_adapters(catalog.load("3182"))
    monkeypatch.setattr(catalog, "load", lambda suite: cases)
    prepare(tmp_path, monkeypatch, for_daily())
    assert not (tmp_path / "handoff.json").exists()
    assert not (tmp_path / "out").exists()


def test_private_pair_cannot_claim_phone_with_unsolicited_receipts(clock):
    info = for_daily()
    cases = with_adapters(catalog.load("all"))
    evidence = receipts(cases, {**info, "managed": False})
    for role, target in [("A", "darwin/arm64"), ("B", "linux/amd64")]:
        evidence[role]["identity"] = paired.binding(info, role, target)
    for case in cases:
        if case.code in catalog.PAIRED:
            expected = "BLOCKED" if case.code in paired.WITH_PHONE else "PASS"
            assert paired.evaluate(case, info, evidence)["status"] == expected


def test_reservation_expired_at_the_runner_before_product_install(clock, monkeypatch):
    monkeypatch.setattr(managed, "now", lambda: STAMP + 7200)
    with pytest.raises(ValueError, match="reservation"):
        managed.configure()
