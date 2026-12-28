"""Every workflow step that builds a publishable wheel records the public remote.

``MOBE_BUILD_SOURCE_REMOTE`` makes the build hook write the public
repository address into ``mobe/_gui/release.json`` instead of the runner
checkout's origin.  The declaration table is fail-closed: a workflow that
builds a wheel must be declared here with what happens to its artifact, and a
build step in an undeclared workflow reddens the first test below.

``acceptance`` builds record the public remote without publishing or attaching
a release asset. The staging login wheel stays on its runner. Product tests
keep a diagnostic wheel as a run artifact only when no batch is supplied.

``candidate`` means the wheel is uploaded only as an
evidence artifact of the same run, the workflow contains no publish or attach
command and never names the variable, so ``release.json`` keeps the runner
checkout's origin.  ``windows-smoke.yml`` is the one entry: its
``build-wheel`` job builds the wheel that the x64 and ARM smoke jobs install.

``placeholder`` (owner 2026-12-03) covers ``pypi-publish.yml``: every build
step builds only ``packaging/pypi-placeholder``, a package with no build hook
and no ``release.json``, so the variable is never named.  Adding the product
wheel to that workflow makes it a ``publish`` workflow, which must be declared
again with its own obligation test.

The wheel-release matrix records the public remote on each build entry,
including the manylinux wrapper which runs the build inside a container.

The macOS package script ``package-macos-shell.sh`` still counts as a build
step, so a workflow that calls it must be declared here. Owner decision
2026-12-09 supersedes the 2026-11-20 ban on CI packaging for candidate builds:
``package-clients.yml`` builds the native wheel and invokes
``package-macos-shell.sh`` (candidate ad-hoc only) to publish candidate
prereleases, so it is declared ``publish`` and every build step in it must set
``MOBE_BUILD_SOURCE_REMOTE``. The manual commands in
``packaging/clients/README.md`` "Package by hand" stay pinned here to
``PUBLIC_SOURCE_REMOTE``, so that literal cannot drift.
"""

from __future__ import annotations

from pathlib import Path
import re
import runpy

import pytest
import yaml

from tests.support.ci.ci_workflow_policy import ROOT, WORKFLOW_DIR, workflow_files

ENV = "MOBE_BUILD_SOURCE_REMOTE"
PUBLIC_REMOTE = runpy.run_path(
    str(ROOT / "src/mobe/gui/install/resources.py")
)["PUBLIC_SOURCE_REMOTE"]
BUILD = re.compile(
    r"uv build\b|python3? -m build\b|pip wheel\b|hatch build\b|build-wheel\.sh|wheel-manylinux\.sh|package-macos-shell\.sh"
)
PUBLISHING = re.compile(
    r"publish_wheels\.py|attach_wheel_assets\.py|uv publish|api/packages|r2_upload|gh release"
)
DECLARED = {
    "windows-smoke.yml": "candidate",
    "pypi-publish.yml": "placeholder",
    "wheel-build.yml": "publish",
    "package-clients.yml": "publish",
    "staging-acceptance.yml": "acceptance",
    "project-release.yml": "acceptance",
}
PLACEHOLDER_BUILD = re.compile(r"^uv build(?: --[a-z-]+ \S+)* packaging/pypi-placeholder$")
MANUAL_PACKAGING = ROOT / "packaging" / "clients" / "README.md"


def _steps(path: Path):
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    for job_name, job in (document.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            yield job_name, step


def _is_build(run: str) -> bool:
    return bool(BUILD.search(re.sub(r"\\\r?\n\s*", " ", run)))


def _build_steps(path: Path):
    return [
        (job, step)
        for job, step in _steps(path)
        if _is_build(str(step.get("run") or ""))
    ]


def _sets_public_remote(step: dict) -> bool:
    env = step.get("env") or {}
    inline = f"{ENV}={PUBLIC_REMOTE}" in str(step.get("run") or "")
    repository_url = "${{ github.server_url }}/${{ github.repository }}.git"
    return env.get(ENV) in (PUBLIC_REMOTE, repository_url) or inline


def test_every_wheel_building_workflow_is_declared() -> None:
    building = {path.name for path in workflow_files() if _build_steps(path)}
    assert building == set(DECLARED)


def test_publication_builds_set_the_public_remote() -> None:
    for name, kind in DECLARED.items():
        if kind == "publish":
            steps = _build_steps(WORKFLOW_DIR / name)
            assert steps, name
            for job, step in steps:
                assert _sets_public_remote(step), f"{name}::{job}"


def test_acceptance_build_records_the_public_remote_without_publication() -> None:
    expected = {
        "staging-acceptance.yml": "macos-desktop-login",
        "project-release.yml": "acceptance",
    }
    assert {name for name, kind in DECLARED.items() if kind == "acceptance"} == set(expected)
    for name, build_job in expected.items():
        path = WORKFLOW_DIR / name
        builds = _build_steps(path)
        assert [job for job, _ in builds] == [build_job], name
        assert _sets_public_remote(builds[0][1]), name
        for job, step in _steps(path):
            assert not PUBLISHING.search(str(step.get("run") or "")), f"{name}::{job}"


def test_product_diagnostic_wheel_is_only_retained_for_the_building_attempt() -> None:
    path = WORKFLOW_DIR / "project-release.yml"
    [(job, build)] = _build_steps(path)
    [(upload_job, upload)] = [
        (name, step)
        for name, step in _steps(path)
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        and ".whl" in step["with"]["path"]
    ]
    assert job == upload_job == "acceptance"
    assert build["if"] == upload["if"] == "steps.plan.outputs.build == 'true'"
    assert upload["with"]["name"] == "diagnostic-cli-${{ github.run_id }}-${{ github.run_attempt }}"
    assert upload["with"]["path"] == "${{ runner.temp }}/product-release/wheels/*.whl"
    assert upload["with"]["retention-days"] == 7


def test_candidate_only_workflows_contain_no_publish_or_attach_command() -> None:
    for name, kind in DECLARED.items():
        if kind != "candidate":
            continue
        assert ENV not in (WORKFLOW_DIR / name).read_text(encoding="utf-8"), name
        for job, step in _steps(WORKFLOW_DIR / name):
            assert not PUBLISHING.search(str(step.get("run") or "")), f"{name}::{job}"


def test_placeholder_workflows_build_only_the_placeholder_package() -> None:
    names = [name for name, kind in DECLARED.items() if kind == "placeholder"]
    assert names == ["pypi-publish.yml"]
    for name in names:
        assert ENV not in (WORKFLOW_DIR / name).read_text(encoding="utf-8"), name
        steps = _build_steps(WORKFLOW_DIR / name)
        assert steps, name
        for job, step in steps:
            run = str(step.get("run") or "").strip()
            assert PLACEHOLDER_BUILD.match(run), f"{name}::{job}: {run!r}"


@pytest.mark.parametrize(
    "run",
    [
        "uv build --wheel --out-dir dist",
        "uv build --out-dir dist packaging/pypi-placeholder && uv build --wheel",
        "scripts/build/build-wheel.sh dist",
    ],
)
def test_a_product_build_is_not_a_placeholder_build(run) -> None:
    assert not PLACEHOLDER_BUILD.match(run)


def test_the_manual_packaging_commands_set_exactly_the_public_remote_constant() -> None:
    hook_env = runpy.run_path(str(ROOT / "src/mobe/gui/install/resources.py"))["SOURCE_REMOTE_ENV"]
    assert hook_env == ENV
    section = MANUAL_PACKAGING.read_text(encoding="utf-8").split("\n## Package by hand\n", 1)[1].split("\n## ", 1)[0]
    settings = re.findall(rf"{ENV}=(\S+)", section)
    assert len(settings) == 2
    assert set(settings) == {PUBLIC_REMOTE}


def test_the_package_script_never_sets_the_public_remote_or_publishes() -> None:
    script = ROOT / "scripts" / "build" / "package-macos-shell.sh"
    assert ENV not in script.read_text(encoding="utf-8")
    assert not PUBLISHING.search(script.read_text(encoding="utf-8"))


def test_a_build_step_without_the_variable_is_detected() -> None:
    assert not _sets_public_remote({"run": "uv build --wheel"})
    assert not _sets_public_remote({"env": {ENV: "https://example.test/x.git"}, "run": "uv build --wheel"})
    assert _sets_public_remote({"env": {ENV: PUBLIC_REMOTE}, "run": "uv build --wheel"})

@pytest.mark.parametrize(
    "run",
    [
        "uv build",
        "uv build --wheel",
        "uv build \\\n  --wheel",
        "uv build \\\n  --out-dir dist",
        "python -m build",
        "python3 -m build --wheel",
        "pip wheel .",
        "hatch build -t wheel",
        "bash scripts/build/build-wheel.sh",
        "bash scripts/build/package-macos-shell.sh --source-sha x --out y",
        "echo start\nuv build --out-dir dist\necho done",
    ],
)


def test_every_wheel_build_form_is_detected(run: str) -> None:
    assert _is_build(run)

@pytest.mark.parametrize("run", ["uv sync --extra test", "uv run pytest tests/", "pip install ."])


def test_non_build_commands_are_not_detected(run: str) -> None:
    assert not _is_build(run)
