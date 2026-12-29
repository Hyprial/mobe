"""Native package receipts must describe the same product on two different OSes."""

from hashlib import sha256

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
from scripts.ci.verify_tailcat_wheels import TARGETS
from tests.tooling.ci.project_release.devices.samples import receipts
from tests.tooling.ci.project_release.devices.test_device_jobs import identity


def setup_pair():
    info = identity()
    version = info["installed"]["version"]
    files = {
        f"mobe-{version}-cp312-abi3-{tag}.whl": sha256(tag.encode()).hexdigest()
        for tag, *_ in TARGETS.values()
    }
    info.update(
        version="0.5.7",
        package_version=version,
        managed=True,
        parts={"wheels": {"run": "55/3", "files": files}},
    )
    info["installed"] = packages.native_wheel(info, "darwin/arm64")
    info["batch"] = packages.batch(info)
    return info


@pytest.fixture
def pair(monkeypatch, tmp_path):
    info = setup_pair()
    for key, value in {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/dev",
        "GITHUB_REPOSITORY": source.REPO,
        "GITHUB_SHA": info["controller"],
        "GITHUB_RUN_ID": info["run"],
        "GITHUB_RUN_ATTEMPT": info["attempt"],
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "PAIR_MANAGED": "true",
    }.items():
        monkeypatch.setenv(key, value)
    cases = [c for c in catalog.load("3181") if c.code == "F27.02"]
    (case,) = cases
    assert case.pair_test and case.test
    monkeypatch.setattr(catalog, "load", lambda suite: cases)
    single = {
        case.code: {"status": "PASS", "checks": dict.fromkeys(case.checks, "PASS")}
    }
    evidence = receipts(cases, {**info, "managed": False})
    for role, target in [("A", "darwin/arm64"), ("B", "linux/amd64")]:
        evidence[role]["identity"] = paired.binding(info, role, target)
    return info, case, single, evidence


@pytest.mark.parametrize("mac", ["darwin/amd64", "darwin/arm64"])
@pytest.mark.parametrize("linux", ["linux/amd64", "linux/arm64"])
def test_worker_to_summary_binds_distinct_native_packages(
    pair, tmp_path, monkeypatch, mac, linux
):
    info, case, single, evidence = pair
    expected = {"A": mac, "B": linux}
    monkeypatch.setattr(managed, "target", expected.__getitem__)
    monkeypatch.setattr(device_jobs, "lab_active", lambda info: False)

    def install(work, info, *, target):
        assert target == expected[device_jobs.role()]
        return packages.native_wheel(info, target)

    def operation(work, info, role, case, *args):
        return evidence[role]["cases"][case.code]

    monkeypatch.setattr(packages, "install", install)
    monkeypatch.setattr(device_jobs, "run_case", operation)
    for role in paired.ROLES:
        monkeypatch.setenv("PAIR_ROLE", role)
        work = tmp_path / "receipts" / f"device-55-3-{role}"
        work.mkdir(parents=True)
        device_jobs.installed(work, info)
        assert device_jobs.worker(work, info)
    monkeypatch.setenv("PAIR_JOBS_RESULT", "success")
    assert device_jobs.collect(tmp_path, {"identity": info, "single": single}) == 0
    result = cli.read(tmp_path / "report/verdict.json")
    assert result["e2e"] == "PASS" and result["verdict"] == "BLOCKED"
    assert result["cases"][case.code]["status"] == "PASS"
    assert result["devices"] == {"A": "PASS", "B": "PASS"}
    summary = (tmp_path / "summary").read_text()
    for role, target in expected.items():
        package = packages.native_wheel(info, target)
        assert result["device_packages"][role] == {
            "platform": target,
            "installed": package,
        }
        assert (
            target in summary
            and package["file"] in summary
            and package["sha256"] in summary
        )


@pytest.mark.parametrize(
    "field",
    [
        "sha",
        "run",
        "controller",
        "attempt",
        "catalog",
        "batch",
        "role",
        "platform",
        "file",
        "version",
        "source",
        "sha256",
        "absent",
        "other_os",
        "bad_type",
    ],
)
def test_unbound_peer_never_completes_the_case(pair, field):
    info, case, single, evidence = pair
    peer = evidence["B"]["identity"]
    if field == "absent":
        del evidence["B"]
    elif field == "other_os":
        peer["installed"] = info["installed"]
    elif field == "bad_type":
        peer["platform"] = []
    elif field in peer["installed"]:
        peer["installed"][field] = "another"
    else:
        peer[field] = "another"
    result = report.evaluate([case], single, info, True, devices=evidence)
    assert result["e2e"] == result["cases"][case.code]["status"] == "BLOCKED"
    assert result["devices"] == {"A": "PASS", "B": "BLOCKED"}
    assert set(result["device_packages"]) == {"A"}


@pytest.mark.parametrize("origin", ["A", "B", "single"])
def test_failure_is_retained_if_the_other_machine_disappears(
    pair, origin, tmp_path, monkeypatch
):
    info, case, single, evidence = pair
    role = "A" if origin == "single" else origin
    failed = (
        single[case.code] if origin == "single" else evidence[role]["cases"][case.code]
    )
    failed["status"] = "FAIL"
    failed["checks"][case.checks[0]] = "FAIL"
    work = tmp_path / "receipts" / f"device-55-3-{role}"
    work.mkdir(parents=True)
    cli.save(work / "receipt.json", evidence[role])
    monkeypatch.setenv("PAIR_JOBS_RESULT", "failure")
    assert device_jobs.collect(tmp_path, {"identity": info, "single": single}) == 1
    data = cli.read(tmp_path / "report/verdict.json")
    assert data["cases"][case.code]["status"] == "FAIL"
    assert data["e2e"] == "BLOCKED"


def test_hosted_ticket_and_mac_install_cannot_start_linux(pair, tmp_path, monkeypatch):
    info, *_ = pair
    device_jobs.validate(info)
    monkeypatch.setenv("PAIR_MANAGED", "false")
    with pytest.raises(ValueError, match="mode"):
        device_jobs.validate(info)
    monkeypatch.setenv("PAIR_MANAGED", "true")
    with pytest.raises(ValueError, match="mode"):
        device_jobs.validate(identity())
    monkeypatch.setenv("PAIR_ROLE", "B")
    monkeypatch.setattr(managed, "target", lambda role: "linux/amd64")
    monkeypatch.setattr(packages, "install", lambda *a, **kw: info["installed"])
    with pytest.raises(ValueError, match="install"):
        device_jobs.installed(tmp_path, info)
    cli.save(tmp_path / "installed.json", info["installed"])
    with pytest.raises(ValueError, match="install"):
        device_jobs.worker(tmp_path, info)
    assert not (tmp_path / "receipt.json").exists()
    info["parts"]["wheels"]["files"].clear()
    with pytest.raises(ValueError, match="batch"):
        device_jobs.validate(info)


def test_barrier_must_see_the_managed_jobs_in_the_current_attempt(pair, monkeypatch):
    info, *_ = pair
    steps = [
        {"name": n, "conclusion": "success"}
        for n in ("Verify paired installation", "Publish public lab identity")
    ]
    jobs = [
        {"name": f"{mode} ({role})", "steps": steps}
        for mode in ("devices", "managed")
        for role in paired.ROLES
    ]

    def query(path):
        assert path == "actions/runs/55/attempts/3/jobs?per_page=100"
        return {"jobs": jobs}

    monkeypatch.setattr(source, "api", query)
    device_jobs.rendezvous(info, lab=True)
    jobs[-1]["conclusion"] = "failure"
    with pytest.raises(ValueError, match="peer unavailable"):
        device_jobs.rendezvous(info, lab=True)
