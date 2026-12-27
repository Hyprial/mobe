"""Check the provenance boundary between native builds and the stable writer."""
from __future__ import annotations

import hashlib
import json
import re
import runpy
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
SHA = "a" * 40
REPO = "owner/mobe"


def run_receipt():
    return {
        "id": 271,
        "path": ".github/workflows/wheel-release.yml",
        "head_branch": "dev",
        "head_sha": SHA,
        "event": "workflow_dispatch",
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 3,
        "display_title": f"wheel-release stable {SHA} dry_run=true",
    }


def checked_attempt(document):
    code = runpy.run_path(str(ROOT / "scripts/ci/wheel_release_run.py"))
    return code["staged_attempt"](document, 271, REPO, "stable", SHA)


def test_accepted_candidate_names_the_exact_run_attempt():
    assert checked_attempt(run_receipt()) == 3


def test_manylinux_builder_copies_uv_from_the_pinned_upstream_image():
    flow = yaml.safe_load((ROOT / ".github/workflows/wheel-build.yml").read_text())
    version = re.escape(flow["env"]["UV_VERSION"])
    dockerfile = (ROOT / "scripts/build/wheel-manylinux.Dockerfile").read_text()
    assert re.search(rf"^FROM ghcr\.io/astral-sh/uv:{version}@sha256:[0-9a-f]{{64}} AS uv$", dockerfile, re.M)
    assert "COPY --from=uv /uv /opt/uv/bin/uv" in dockerfile
    assert 'ENV PATH="/opt/uv/bin:' in dockerfile


def test_manylinux_uses_the_container_uv_instead_of_the_host_binary():
    command = (ROOT / "scripts/build/wheel-manylinux.sh").read_text()
    assert "command -v uv" not in command
    assert not re.search(r"-v[^\n]*:/usr/local/bin/uv", command)
    assert 'test "$(getconf GNU_LIBC_VERSION)" = "glibc 2.17"' in command
    assert '''test "$(uv --version | cut -d" " -f2)" = "$UV_VERSION"''' in command


@pytest.mark.parametrize(("field", "wrong"), [
    ("path", ".github/workflows/gate.yml"),
    ("head_branch", "test/branch"),
    ("event", "pull_request"),
    ("head_repository", {"full_name": "fork/mobe"}),
    ("conclusion", "failure"),
    ("status", "in_progress"),
    ("display_title", f"wheel-release nightly {SHA} dry_run=true"),
    ("display_title", f"wheel-release stable {SHA} dry_run=false"),
    ("display_title", f"wheel-release stable {'b' * 40} dry_run=true"),
    ("id", 272),
    ("run_attempt", 0),
])
def test_other_run_cannot_supply_stable_bytes(field, wrong):
    with pytest.raises(ValueError):
        checked_attempt({**run_receipt(), field: wrong})


def test_release_builds_five_native_platforms_and_promotes_verified_artifact():
    jobs = yaml.safe_load((ROOT / ".github/workflows/wheel-release.yml").read_text())["jobs"]
    assert jobs["build"]["uses"] == "./.github/workflows/wheel-build.yml"
    assert jobs["build"]["with"] == {
        "source_sha": "${{ inputs.sha }}",
        "track": "${{ inputs.track }}",
        "expected_version": "${{ needs.admit.outputs.version }}",
    }
    builders = yaml.safe_load((ROOT / ".github/workflows/wheel-build.yml").read_text())["jobs"]
    rows = builders["build"]["strategy"]["matrix"]["include"]
    assert {(r["runner"], r["target"]) for r in rows} == {
        ("macos-15", "darwin/arm64"), ("macos-15-intel", "darwin/amd64"),
        ("ubuntu-24.04", "linux/amd64"), ("ubuntu-24.04-arm", "linux/arm64"),
        ("windows-2025", "windows/amd64"),
    }
    assert len(rows) == 5
    assert all("@sha256:" in r["image"] for r in rows if r["target"].startswith("linux/"))
    assert jobs["publish"]["concurrency"]["group"] == "mobe-r2-publication"
    assert jobs["publish"]["concurrency"]["queue"] == "max"
    assert not jobs["publish"]["concurrency"]["cancel-in-progress"]
    for job in ("stage", "publish"):
        checkout, = (s for s in jobs[job]["steps"] if "actions/checkout@" in s.get("uses", ""))
        assert checkout["with"]["fetch-depth"] == 0
    steps = jobs["publish"]["steps"]
    download, = (s for s in steps if "actions/download-artifact@" in s.get("uses", ""))
    assert download["with"]["run-id"] == "${{ inputs.staged_run_id }}"
    assert "inputs.dry_run" in jobs["build"]["if"] and "!inputs.dry_run" in jobs["publish"]["if"]
    assert not any("build-wheel.sh" in s.get("run", "") for s in steps)
    assert download["with"]["artifact-ids"] == "${{ needs.admit.outputs.artifact_id }}"
    for script in ("publish_wheels.py", "attach_wheel_assets.py"):
        writer, = (s["run"] for s in steps if script in s.get("run", ""))
        assert writer.index("check-bound-manifest") < writer.index(script)


def test_emergency_wheels_preserve_complete_release_title():
    steps = yaml.safe_load((ROOT / ".github/workflows/wheel-release.yml").read_text())["jobs"]["publish"]["steps"]
    attach, = (s for s in steps if "attach_wheel_assets.py" in s.get("run", ""))
    assert "inputs.release_manifest == ''" in attach["if"]
    assert "--defer-name" in attach["run"] and "wheel-only" in attach["run"]


def test_dependency_pr_runs_native_builds_without_staging_or_publication():
    flow = yaml.safe_load((ROOT / ".github/workflows/wheel-build.yml").read_text())
    trigger = flow[True]["pull_request"]
    assert trigger["branches"] == ["dev"]
    assert {"uv.lock", "pyproject.toml"} <= set(trigger["paths"])
    assert flow["permissions"] == {"contents": "read"}
    jobs = flow["jobs"]
    assert set(jobs) == {"build"}
    build = jobs["build"]
    assert "permissions" not in build
    upload, = (step for step in build["steps"] if "actions/upload-artifact@" in step.get("uses", ""))
    assert upload["if"] == "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
    release = yaml.safe_load((ROOT / ".github/workflows/wheel-release.yml").read_text())
    assert set(release[True]) == {"workflow_dispatch"}


@pytest.mark.parametrize(("runner_os", "interpreter"), [
    ("Windows", "wheel-smoke/Scripts/python.exe"),
    ("Linux", "wheel-smoke/bin/python"),
    ("macOS", "wheel-smoke/bin/python"),
])
@pytest.mark.parametrize("install_rc", [0, 1])
def test_wheel_smoke_uses_the_native_venv_python(runner_os, interpreter, install_rc, monkeypatch, tmp_path):
    jobs = yaml.safe_load((ROOT / ".github/workflows/wheel-build.yml").read_text())["jobs"]
    smoke_step, = (
        step["run"] for step in jobs["build"]["steps"]
        if step.get("name") == "Install and check the wheel on its native host"
    )
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / "mobe.whl").touch()
    monkeypatch.setenv("RUNNER_OS", runner_os)
    monkeypatch.setenv("RUNNER_TEMP", ".")
    monkeypatch.setenv("EXPECTED_VERSION", "1.2.3")
    monkeypatch.setenv("SOURCE_SHA", SHA)
    bin_dir = interpreter.rsplit("/", 1)[0]
    stubs = f"""
uv() {{
    if [[ "$1" == pip ]]; then
        printf 'install %s\\n' "$4"
        [[ "$4" == "{interpreter}" && "$5 $6" == "--only-binary :all:" ]] || return 2
        return {install_rc}
    fi
}}
function {interpreter} {{ printf 'probe %s %s\\n' "$1" "${{2##*/}}"; }}
function {bin_dir}/mobe {{ printf 'mobe %s\\n' "$*"; }}
"""
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", stubs + smoke_step],
        cwd=tmp_path, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == install_rc, result.stdout + result.stderr
    expected = [f"install {interpreter}"]
    if install_rc == 0:
        expected.extend([
            "probe -I -c", "probe -I -c", "probe -I locked_dependencies.py",
            "probe -I locked_dependencies.py", "mobe version --json",
        ])
    assert result.stdout.splitlines() == expected


@pytest.fixture
def staged_run(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/ci"))
    import wheel_release_run as producer

    output = tmp_path / "output"
    for key, value in {
        "SOURCE_SHA": SHA, "GITHUB_SHA": SHA, "DRY_RUN": "false", "MOBE_RELEASE_TRACK": "stable",
        "GITHUB_REPOSITORY": REPO, "GITHUB_OUTPUT": str(output), "STAGED_RUN_ID": "271",
        "STAGED_RUN_ATTEMPT": "3", "STAGED_MANIFEST_SHA256": "c" * 64, "STAGED_ARTIFACT_ID": "301",
    }.items():
        monkeypatch.setenv(key, value)
    run = run_receipt()
    newer_run = {**run, "id": 272, "run_attempt": 1}
    artifacts = [{"id": 301, "name": f"mobe-wheels-stable-{SHA}-3", "expired": False}]
    calls = []

    def lookup(args):
        calls.append(args[2])
        by_endpoint = {
            f"repos/{REPO}/actions/runs/271": run,
            f"repos/{REPO}/actions/runs/272": newer_run,
            f"repos/{REPO}/actions/runs/271/artifacts": {"artifacts": artifacts},
        }
        return json.dumps(by_endpoint[args[2]])

    def git(*args):
        if args[0] == "merge-base":
            assert args == ("merge-base", "--is-ancestor", SHA, SHA)
            return ""
        return "0.5.5.5" if args == ("show", f"{SHA}:VERSION") else SHA

    monkeypatch.setattr(producer, "git", git)
    monkeypatch.setattr(producer.subprocess, "check_output", lookup)
    return producer, output, run, artifacts, calls


def test_admission_selects_the_pinned_artifact_with_two_successful_runs_at_same_sha(staged_run):
    producer, output, _, _, calls = staged_run
    producer.admit()
    assert calls == [f"repos/{REPO}/actions/runs/271", f"repos/{REPO}/actions/runs/271/artifacts"]
    assert "artifact_id=301" in output.read_text().splitlines()


@pytest.mark.parametrize("field", ["STAGED_RUN_ID", "STAGED_RUN_ATTEMPT", "STAGED_MANIFEST_SHA256"])
def test_publication_requires_all_stage_inputs(staged_run, monkeypatch, field):
    producer, output, _, _, calls = staged_run
    monkeypatch.delenv(field)
    with pytest.raises(ValueError, match=field.lower()):
        producer.admit()
    assert calls == []
    assert not output.exists()


def test_wheel_build_dry_run_needs_no_staged_artifact(staged_run, monkeypatch):
    producer, output, _, _, calls = staged_run
    monkeypatch.setenv("DRY_RUN", "true")
    for field in ("STAGED_RUN_ID", "STAGED_RUN_ATTEMPT", "STAGED_MANIFEST_SHA256", "STAGED_ARTIFACT_ID"):
        monkeypatch.delenv(field)
    producer.admit()
    assert output.read_text().splitlines() == ["version=0.5.5.5", "base_version=0.5.5.5"]
    assert calls == []


@pytest.mark.parametrize("case", ["stable-publication", "dry-run"])
def test_a_release_manifest_binds_only_an_internal_or_nightly_publication(staged_run, monkeypatch, case):
    producer, output, _, _, calls = staged_run
    monkeypatch.setenv("RELEASE_MANIFEST", "1:2:" + "a" * 64)
    if case == "dry-run":
        monkeypatch.setenv("MOBE_RELEASE_TRACK", "internal")
        monkeypatch.setenv("DRY_RUN", "true")
        for field in ("STAGED_RUN_ID", "STAGED_RUN_ATTEMPT", "STAGED_MANIFEST_SHA256", "STAGED_ARTIFACT_ID"):
            monkeypatch.delenv(field)
    with pytest.raises(ValueError, match="release_manifest"):
        producer.admit()
    assert calls == []
    assert not output.exists()


def test_admission_refuses_a_new_attempt_of_the_pinned_run(staged_run):
    producer, output, run, _, _ = staged_run
    run["run_attempt"] = 4
    with pytest.raises(ValueError, match="run_attempt"):
        producer.admit()
    assert not output.exists()


@pytest.mark.parametrize(("field", "value"), [("expired", True), ("id", 302), ("name", "other")])
def test_admission_refuses_an_expired_or_replaced_artifact(staged_run, field, value):
    producer, output, _, artifacts, _ = staged_run
    artifacts[0][field] = value
    with pytest.raises(ValueError, match="artifact"):
        producer.admit()
    assert not output.exists()


@pytest.fixture
def wheel_set(tmp_path, monkeypatch):
    from tests.shell.packaging.native_engine.test_stage import _elf

    version = "0.5.5.5"
    monkeypatch.setenv("SOURCE_SHA", SHA)
    monkeypatch.setenv("MOBE_TAILCAT_WHEEL_VERSION", version)
    targets = runpy.run_path(str(ROOT / "scripts/ci/verify_tailcat_wheels.py"))["TARGETS"]

    def create(source=SHA, needed=("libc.so.6",), symbols=("GLIBC_2.17",)):
        for target, (tag, tailcat, *_rest) in targets.items():
            path = tmp_path / f"mobe-{version}-cp312-abi3-{tag}.whl"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("mobe/_gui/release.json", json.dumps({"sourceCommit": source}))
                if target.startswith("linux/"):
                    data = _elf(list(needed), list(symbols))
                    archive.writestr("mobe/_core/actors.abi3.so", data)
                    archive.writestr(tailcat, data)
        return runpy.run_path(str(ROOT / "scripts/ci/wheel_release_run.py"))["manifest"]
    return create


def test_staged_manifest_detects_changed_wheel_bytes(tmp_path, wheel_set):
    verify = wheel_set()
    verify(tmp_path, True)
    verify(tmp_path, False)
    with next(tmp_path.glob("*.whl")).open("ab") as wheel:
        wheel.write(b"changed")
    with pytest.raises(ValueError, match="SHA256SUMS"):
        verify(tmp_path, False)


def test_bound_manifest_refuses_a_different_complete_wheel_set(tmp_path, wheel_set):
    verify = wheel_set()
    verify(tmp_path, True)
    sums = tmp_path / "SHA256SUMS"
    digest = hashlib.sha256(sums.read_bytes()).hexdigest()
    verify(tmp_path, False, expected_digest=digest)
    sums.unlink()
    with next(tmp_path.glob("*.whl")).open("ab") as wheel:
        wheel.write(b"another build at the same commit")
    verify(tmp_path, True)
    verify(tmp_path, False)
    with pytest.raises(ValueError, match="manifest SHA-256"):
        verify(tmp_path, False, expected_digest=digest)


@pytest.mark.parametrize(("inputs", "reason"), [
    ({"source": "b" * 40}, "sourceCommit"),
    ({"needed": ["libpython3.12.so"]}, "links libpython"),
    ({"symbols": ["GLIBC_2.28"]}, "needs GLIBC_2.28"),
])
def test_candidate_rejects_mixed_source_or_linux_abi(tmp_path, wheel_set, inputs, reason):
    verify = wheel_set(**inputs)
    with pytest.raises((ValueError, RuntimeError), match=reason):
        verify(tmp_path, True)
