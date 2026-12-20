"""Admission of the same-run arm64 wheel and nested-code verification."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[4] / "packaging/clients/offline_seed"
SHA = "c" * 40


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def candidate(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    inventory = _module("seed_inventory", HERE / "inventory.py")
    archives = _module("seed_archives", HERE.parent / "signing/archives.py")
    monkeypatch.setitem(sys.modules, "inventory", inventory)
    monkeypatch.setitem(sys.modules, "archives", archives)
    return _module("seed_candidate", HERE / "candidate.py")


@pytest.mark.parametrize("track", ["internal", "nightly", "stable"])
def test_source_bound_artifact(candidate, tmp_path, monkeypatch, track):
    version = (candidate.ROOT / "VERSION").read_text().strip()
    if track != "stable":
        version += f"+g{SHA[:7]}"
    name = f"mobe-{version}-cp312-abi3-macosx_13_0_arm64.whl"
    wheel = tmp_path / name
    wheel.write_bytes(b"wheel")
    metadata = {
        "version": version, "sourceCommit": SHA, "kind": "wheel", "target": "darwin/arm64", "track": track,
        "file": {"filename": name, "bytes": 5, "sha256": hashlib.sha256(b"wheel").hexdigest()},
    }
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(metadata))
    monkeypatch.setenv("MOBE_SEED_WHEEL_DIR", str(tmp_path))
    monkeypatch.setenv("MOBE_RELEASE_TRACK", track)
    assert candidate.wheel_for(SHA, tmp_path) == (wheel, track)
    for key in ("target", "version", "track", "sourceCommit", "kind"):
        manifest.write_text(json.dumps({**metadata, key: "incorrect"}))
        with pytest.raises(ValueError):
            candidate.wheel_for(SHA, tmp_path)
    manifest.write_text(json.dumps(metadata))
    wheel.write_bytes(b"other")
    with pytest.raises(ValueError):
        candidate.wheel_for(SHA, tmp_path)


@pytest.mark.parametrize("track", ["internal", "nightly", "stable", None])
def test_a_locally_built_seed_wheel_follows_the_packaging_track(candidate, tmp_path, monkeypatch, track):
    version = (candidate.ROOT / "VERSION").read_text().strip()
    expected = track or "stable"
    if expected != "stable":
        version += f"+g{SHA[:7]}"
    built = []

    def build(*args, env, **_kwargs):
        built.append(env["MOBE_RELEASE_TRACK"])
        Path(args[2]).mkdir(parents=True)
        (Path(args[2]) / f"mobe-{version}-cp312-abi3-macosx_13_0_arm64.whl").write_bytes(b"wheel")

    monkeypatch.setattr(candidate, "run", build)
    monkeypatch.delenv("MOBE_SEED_WHEEL_DIR", raising=False)
    if track is None:
        monkeypatch.delenv("MOBE_RELEASE_TRACK", raising=False)
    else:
        monkeypatch.setenv("MOBE_RELEASE_TRACK", track)
    wheel, chosen = candidate.wheel_for(SHA, tmp_path)
    assert built == [expected]
    assert chosen == expected
    assert wheel.name.startswith(f"mobe-{version}-")


def test_an_unknown_packaging_track_is_refused(candidate, tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "beta")
    monkeypatch.setattr(candidate, "run", lambda *args, **kwargs: pytest.fail("built a wheel"))
    with pytest.raises(ValueError, match="MOBE_RELEASE_TRACK"):
        candidate.wheel_for(SHA, tmp_path)


def test_each_native_item_is_ad_hoc_signed_and_verified(candidate, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(candidate, "run", lambda *args: calls.append(args))
    for name in ["uv", "python/bin/python3.12", "wheels/mobe-sample.whl/mobe/_core/actors.so"]:
        item = tmp_path / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(bytes.fromhex("cffaedfe"))
    candidate.check_code(tmp_path, sign=True)
    assert [cmd[1] for cmd in calls if cmd[0].endswith("codesign")] == ["--force", "--verify"] * 3
    assert len([cmd for cmd in calls if cmd[-1] == "arm64"]) == 3
    (tmp_path / "uv").write_bytes(b"bad")
    with pytest.raises(ValueError):
        candidate.check_code(tmp_path, sign=False)


@pytest.mark.parametrize("statement", ["import tkinter", "from tkinter import Tk", "import _tkinter"])
def test_unused_tcl_is_not_required_by_any_wheel(candidate, tmp_path, statement):
    package = tmp_path / "wheels/dependency.whl/dependency"
    package.mkdir(parents=True)
    module = package / "app.py"
    module.write_text(f"def start():\n    {statement}\n")
    with pytest.raises(ValueError, match="tkinter"):
        candidate.check_imports(tmp_path)
    module.write_text("from mobe.cli import main\n")
    candidate.check_imports(tmp_path)
