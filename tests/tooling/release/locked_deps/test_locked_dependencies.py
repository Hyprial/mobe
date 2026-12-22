"""Publication must pin the runtime closure while editable builds keep their own metadata."""

from __future__ import annotations

from pathlib import Path
import runpy
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
import zipfile

import pytest

from tests.shell.packaging.test_gui_build_hook_source_guard import module as hook

ROOT = Path(__file__).resolve().parents[4]
EXPECTED_PINS = ["transitive==2.4; sys_platform == 'win32'", "runtime==1.0"]


@pytest.fixture
def release_project(tmp_path, monkeypatch):
    monkeypatch.setenv(hook.SOURCE_REMOTE_ENV, hook.PUBLIC_SOURCE_REMOTE)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1.0"\n'
        'requires-python = ">=3.12"\ndependencies = ["runtime"]\n'
        '[project.optional-dependencies]\nadapter = ["adapter-lib>=1"]\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    return tmp_path


def test_locked_release_hook_keeps_markers_and_bypasses_editable_and_local_builds(
    release_project, monkeypatch,
):
    calls = []

    def export(argv, **kwargs):
        calls.append(argv)
        assert kwargs["cwd"] == release_project
        assert "--locked" in argv and "--offline" in argv
        assert "--no-default-groups" in argv and "--no-emit-project" in argv
        return subprocess.CompletedProcess(argv, 0, stdout="\n".join(EXPECTED_PINS))

    def noop(*_):
        pass

    monkeypatch.setattr(subprocess, "run", export)
    instance = SimpleNamespace(
        root=release_project, target_name="wheel", _validate_native_switches=noop,
        _verify_editable_native=noop, _preflight_native=noop, _stage_tailcat=noop,
        _stage_gui=noop, _stage_native=noop,
    )
    wheel = {"dependencies": []}
    hook.CustomBuildHook.initialize(instance, "standard", wheel)
    assert wheel["dependencies"] == EXPECTED_PINS
    editable = {"dependencies": []}
    hook.CustomBuildHook.initialize(instance, "editable", editable)
    monkeypatch.delenv(hook.SOURCE_REMOTE_ENV)
    local = {"dependencies": []}
    hook.CustomBuildHook.initialize(instance, "standard", local)
    assert editable == local == {"dependencies": []}
    assert len(calls) == 1


@pytest.mark.parametrize("failure", ["missing", "stale", "unavailable", "invalid-output"])
def test_locked_export_fails_closed(release_project, monkeypatch, failure):
    tools = runpy.run_path(str(ROOT / "scripts/build/locked_dependencies.py"))

    def export(argv, **kwargs):
        assert failure != "missing"
        if failure == "stale":
            return subprocess.CompletedProcess(argv, 2, stdout="", stderr="lock needs updating")
        if failure == "unavailable":
            raise FileNotFoundError("uv")
        return subprocess.CompletedProcess(argv, 0, stdout="runtime>=1")

    monkeypatch.setattr(subprocess, "run", export)
    if failure == "missing":
        (release_project / "uv.lock").unlink()
    with pytest.raises(tools["LockedDependencyError"]):
        tools["export_pins"](release_project)


@pytest.mark.parametrize("mismatch", ["missing", "wrong-version", "wrong-marker", "new-requirement", None])
def test_locked_wheel_metadata_rejects_drift(release_project, monkeypatch, mismatch):
    tools = runpy.run_path(str(ROOT / "scripts/build/locked_dependencies.py"))
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, stdout="\n".join(EXPECTED_PINS),
    ))
    requirements = ["runtime", 'adapter-lib>=1; extra == "adapter"', *EXPECTED_PINS]
    if mismatch == "missing":
        requirements.remove(EXPECTED_PINS[0])
    if mismatch == "wrong-version":
        requirements[-1] = "runtime==2.0"
    if mismatch == "wrong-marker":
        requirements[-2] = EXPECTED_PINS[0].replace("win32", "linux")
    if mismatch == "new-requirement":
        requirements.append("additional-dep==1.0")
    wheel = release_project / "example.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "example-1.0.dist-info/METADATA",
            "Metadata-Version: 2.4\nName: example\nVersion: 1.0\n"
            + "".join(f"Requires-Dist: {req}\n" for req in requirements)
            + "\n",
        )
    if mismatch:
        with pytest.raises(tools["LockedDependencyError"], match="Requires-Dist"):
            tools["verify_wheels"](release_project, [wheel])
    else:
        tools["verify_wheels"](release_project, [wheel])


@pytest.mark.parametrize("installed", ["1.0", "2.0", None])
def test_installed_versions_use_native_markers(release_project, monkeypatch, installed):
    tools = runpy.run_path(str(ROOT / "scripts/build/locked_dependencies.py"))
    pins = f"foreign==2.4; sys_platform != {sys.platform!r}\nruntime==1.0"
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=pins))

    def installed_version(name):
        assert name == "runtime"
        if installed is None:
            raise PackageNotFoundError(name)
        return installed

    monkeypatch.setitem(tools["verify_installed"].__globals__, "version", installed_version)
    if installed == "1.0":
        tools["verify_installed"](release_project)
    else:
        with pytest.raises(tools["LockedDependencyError"], match="installed.*runtime"):
            tools["verify_installed"](release_project)
