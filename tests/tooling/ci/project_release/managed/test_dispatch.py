"""Manual diagnostics and the reserved daily pair must never take arbitrary hosts."""

import sys

import pytest
import yaml

from scripts.ci import architecture_review_workflows
from scripts.ci.project_release import (
    catalog,
    device_jobs,
    managed,
    packages,
    paired,
    source,
)
from tests.support.ci_download.runners import GITHUB_HOSTED_VM_LABELS, job_runner_labels
from tests.tooling.ci.project_release.devices.test_device_jobs import identity


def workflow():
    return yaml.load(
        (catalog.ROOT / ".github/workflows/project-release.yml").read_text(),
        Loader=yaml.BaseLoader,
    )


def test_workflow_can_pass_required_name_and_permission_checks():
    path = ".github/workflows/project-release.yml"
    text = (catalog.ROOT / path).read_text()
    assert not architecture_review_workflows.problems(path, path, None, text)


def test_only_a_reserved_daily_run_or_a_manual_diagnostic_can_change_hosts():
    flow = workflow()
    request = flow["on"]["workflow_dispatch"]["inputs"]["managed_pair"]
    assert request["type"] == "boolean" and request["default"] == "false"
    jobs = flow["jobs"]
    assert set(flow["on"]) == {"schedule", "workflow_dispatch"}
    assert jobs["devices"]["runs-on"] == "macos-15"
    assert "!inputs.managed_pair" in jobs["devices"]["if"]
    for role, osname in [("A", "macos"), ("B", "linux")]:
        job = jobs[f"managed-{osname}"]
        assert job["name"] == f"managed ({role})"
        assert job["runs-on"] == {
            "group": "product-pair",
            "labels": f"product-pair-{osname}",
        }
        assert job["env"]["PAIR_ROLE"] == role
        assert job["env"]["PAIR_MANAGED"] == "true"
        assert "needs.acceptance.outputs.managed == 'true'" in job["if"]
        assert "vars.MOBE_PRODUCT_MANAGED_PAIR == 'enabled'" in job["if"]
        assert job["steps"] == jobs["devices"]["steps"]
        assert job["needs"] == "acceptance"
        assert f"managed-{osname}" in jobs["aggregate"]["needs"]
        assert (
            f"needs.managed-{osname}.result"
            in jobs["aggregate"]["env"]["PAIR_JOBS_RESULT"]
        )
    for name in ("managed-macos", "managed-linux", "pair-admission", "pair-build"):
        condition = jobs[name]["if"]
        assert "github.event_name == 'workflow_dispatch'" in condition
        assert "inputs.managed_pair" in condition
        assert (
            "github.event_name == 'schedule' && vars.MOBE_PRODUCT_DAILY_PAIR == 'enabled'"
            in condition
        )
        assert "github.ref == 'refs/heads/dev'" in condition
        assert "github.repository == 'Hyprial/mobe'" in condition
    assert "needs.devices.result" in jobs["aggregate"]["env"]["PAIR_JOBS_RESULT"]
    assert jobs["pair-build"]["uses"] == "./.github/workflows/wheel-build.yml"
    assert "!inputs.manifest" in jobs["pair-build"]["if"]
    assert (
        jobs["pair-build"]["with"]["source_sha"]
        == "${{ needs.pair-admission.outputs.sha }}"
    )
    assert jobs["acceptance"]["needs"] == ["pair-admission", "pair-build"]
    assert "!cancelled()" in jobs["acceptance"]["if"]
    assert "!inputs.managed_pair" in jobs["acceptance"]["if"]
    assert "needs.pair-admission.result == 'success'" in jobs["acceptance"]["if"]
    assert "needs.pair-build.result == 'success'" in jobs["acceptance"]["if"]
    group = flow["concurrency"]["group"]
    assert (
        "inputs.managed_pair || (github.event_name == 'schedule' && vars.MOBE_PRODUCT_DAILY_PAIR == 'enabled')"
        in group
    )
    assert "&& 'managed' || github.run_id" in group
    assert flow["concurrency"]["cancel-in-progress"] == "false"


def test_reserved_labels_only_on_the_opt_in_job():
    reserved = {"product-pair-macos", "product-pair-linux"}
    assert reserved.isdisjoint(GITHUB_HOSTED_VM_LABELS)
    found = {}
    for path in (catalog.ROOT / ".github/workflows").glob("*.y*ml"):
        text = path.read_text()
        if not any(label in text for label in reserved):
            continue
        for name, job in yaml.load(text, Loader=yaml.BaseLoader)["jobs"].items():
            if "runs-on" in job and (
                used := reserved.intersection(job_runner_labels(job))
            ):
                found[path.name, name] = used
    assert found == {
        ("project-release.yml", "managed-macos"): {"product-pair-macos"},
        ("project-release.yml", "managed-linux"): {"product-pair-linux"},
    }


@pytest.mark.parametrize(
    "selector",
    [
        {"group": "unrestricted", "labels": "product-pair-macos"},
        {"group": "product-pair", "labels": "ubuntu-24.04"},
        {"group": "product-pair", "labels": "product-pair-linux", "other": "label"},
        {"group": "product-pair", "labels": "${{ inputs.role }}"},
    ],
)
def test_unknown_host_selectors_remain_invalid(selector):
    with pytest.raises(ValueError):
        job_runner_labels({"runs-on": selector})


@pytest.mark.parametrize("step", ["fetch", "install", "register", "wait", "run"])
@pytest.mark.parametrize("endpoint", ["", "127.0.0.1:24002", "example.test:24001"])
def test_no_other_route_if_runner_mapping_is_missing_or_changed(
    monkeypatch, tmp_path, step, endpoint, capsys
):
    monkeypatch.setenv("MOBE_PRODUCT_LAB_PORT", "24001")
    monkeypatch.setenv("MOBE_PRODUCT_LAB_ENDPOINT", endpoint)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["device_jobs", step])
    monkeypatch.setattr(
        device_jobs, "read_plan", lambda work: {"identity": {"managed": True}}
    )
    assert device_jobs.main() == 1
    assert f"paired {step} blocked (ValueError)" in capsys.readouterr().out


def test_linux_can_never_replay_the_mac_receipt():
    info = identity()
    info["managed"] = True
    old = paired.binding({k: v for k, v in info.items() if k != "managed"}, "B")
    assert paired.installations(info, {"B": {"identity": old}})["B"] == "BLOCKED"


def test_linux_selection_requires_the_native_wheel(tmp_path, monkeypatch):
    seen = []

    def verify(path, version, target, sha):
        seen.append((path.name, target, sha))
        raise ValueError("probe complete")

    monkeypatch.setattr(packages, "verify_wheel", verify)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    info = identity()
    info["package_version"] = info["installed"]["version"]
    (wheels / info["installed"]["file"]).touch()
    linux = (
        "mobe-0.5.7+gbbbbbbb-cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    )
    (wheels / linux).touch()
    with pytest.raises(ValueError, match="probe complete"):
        packages.install(tmp_path, info, target="linux/amd64")
    assert seen == [(linux, "linux/amd64", info["sha"])]


@pytest.fixture
def admitted(monkeypatch, tmp_path):
    env = {
        "GITHUB_REF": "refs/heads/dev",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": "Hyprial/mobe",
        "GITHUB_SHA": "a" * 40,
        "TARGET_SHA": "b" * 40,
        "PRODUCT_MANIFEST": "",
        "PRODUCT_SUITE": "3181",
        "PAIR_MANAGED": "true",
        "MOBE_PRODUCT_MANAGED_PAIR": "enabled",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_ENV": str(tmp_path / "env"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    calls = []

    def gate(control, selected):
        assert control == "a" * 40
        calls.append(selected)
        return {"sha": selected, "version": "0.5.7"}

    monkeypatch.setattr(source, "select_target", gate)
    return calls


@pytest.mark.parametrize("module", ["3176", "3181"])
def test_admission_checks_both_revisions(monkeypatch, admitted, tmp_path, module):
    monkeypatch.setenv("PRODUCT_SUITE", module)
    managed.admit()
    assert admitted == ["b" * 40, "a" * 40]
    assert (tmp_path / "out").read_text().splitlines() == [
        "sha=" + "b" * 40,
        "version=0.5.7+gbbbbbbb",
    ]


@pytest.mark.parametrize(
    "key, bad",
    [
        ("GITHUB_REF", "refs/heads/main"),
        ("GITHUB_EVENT_NAME", "pull_request_target"),
        ("GITHUB_EVENT_NAME", "schedule"),
        ("GITHUB_EVENT_NAME", "issue_comment"),
        ("GITHUB_REPOSITORY", "elsewhere/mobe"),
        ("PAIR_MANAGED", "false"),
        ("MOBE_PRODUCT_MANAGED_PAIR", ""),
        ("MOBE_PRODUCT_MANAGED_PAIR", "true"),
        ("PRODUCT_SUITE", "all"),
        ("PRODUCT_SUITE", "3182"),
        ("TARGET_SHA", ""),
        ("TARGET_SHA", "HEAD"),
        ("TARGET_SHA", "b" * 39),
        ("PRODUCT_MANIFEST", '{"track":"diagnostic"}'),
    ],
)
def test_unapproved_combinations_never_emit_dispatch(
    monkeypatch, admitted, tmp_path, key, bad
):
    monkeypatch.setenv(key, bad)
    with pytest.raises(ValueError):
        managed.admit()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("failed", ["a" * 40, "b" * 40])
def test_missing_green_gate_refuses_either_revision(
    monkeypatch, admitted, tmp_path, failed
):
    def check(control, selected):
        if selected == failed:
            raise ValueError("missing green push")
        return {"sha": selected, "version": "0.5.7"}

    monkeypatch.setattr(source, "select_target", check)
    with pytest.raises(ValueError, match="green"):
        managed.admit()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "role,system,osname,machine,arch,expected",
    [
        ("A", "Darwin", "macOS", "arm64", "ARM64", "darwin/arm64"),
        ("A", "Darwin", "macOS", "x86_64", "X64", "darwin/amd64"),
        ("B", "Linux", "Linux", "x86_64", "X64", "linux/amd64"),
        ("B", "Linux", "Linux", "aarch64", "ARM64", "linux/arm64"),
    ],
)
def test_dedicated_local_mapping_and_native_architecture(
    monkeypatch, admitted, tmp_path, role, system, osname, machine, arch, expected
):
    executable = tmp_path / "test-browser"
    executable.touch(mode=0o700)
    monkeypatch.setattr(managed.platform, "system", lambda: system)
    monkeypatch.setattr(managed.platform, "machine", lambda: machine)
    monkeypatch.setenv("RUNNER_OS", osname)
    monkeypatch.setenv("RUNNER_ARCH", arch)
    monkeypatch.setenv("PAIR_ROLE", role)
    monkeypatch.setenv("PAIR_RUNNER", "self-hosted")
    monkeypatch.setenv("MOBE_PRODUCT_LAB_PORT", "24001")
    monkeypatch.setitem(managed.BROWSERS, system.lower(), (str(executable),))
    assert managed.target(role) == expected
    managed.configure()
    assert (tmp_path / "env").read_text().splitlines() == [
        "MOBE_PRODUCT_LAB_ENDPOINT=127.0.0.1:24001",
        f"MOBE_BROWSER_EXECUTABLE={executable}",
    ]


@pytest.mark.parametrize(
    "key,bad",
    [
        ("PAIR_RUNNER", "github-hosted"),
        ("PAIR_ROLE", "A"),
        ("RUNNER_OS", "Windows"),
        ("RUNNER_ARCH", "ARM64"),
        ("MOBE_PRODUCT_LAB_PORT", ""),
        ("MOBE_PRODUCT_LAB_PORT", "0.0.0.0:5555"),
        ("MOBE_PRODUCT_LAB_PORT", "5555\nX=1"),
        ("MOBE_PRODUCT_LAB_PORT", "443"),
        ("MOBE_PRODUCT_LAB_PORT", "65536"),
        ("MOBE_PRODUCT_LAB_PORT", "bad"),
        ("browser", "missing"),
    ],
)
def test_no_fallback_when_runner_config_is_invalid(
    monkeypatch, admitted, tmp_path, key, bad
):
    monkeypatch.setattr(managed.platform, "system", lambda: "Linux")
    monkeypatch.setattr(managed.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("PAIR_RUNNER", "self-hosted")
    monkeypatch.setenv("RUNNER_OS", "Linux")
    monkeypatch.setenv("RUNNER_ARCH", "X64")
    monkeypatch.setenv("PAIR_ROLE", "B")
    monkeypatch.setenv("MOBE_PRODUCT_LAB_PORT", "23456")
    monkeypatch.setenv(key, bad)
    exe = tmp_path / "browser"
    if key != "browser":
        exe.touch(mode=0o700)
    monkeypatch.setitem(managed.BROWSERS, "linux", (str(exe),))
    with pytest.raises(ValueError):
        managed.configure()
    assert not (tmp_path / "env").exists()
