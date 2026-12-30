"""Script evidence must never stand in for site, signature or native installer checks."""

from contextlib import nullcontext
from hashlib import sha256
import json
import os
import subprocess
import sys

import pytest

from scripts.ci.project_release import catalog, execute


CODE = "F01.01"
ADAPTER = "contract/e2e/product/package_selection.py"
MANUAL = ("website", "signature", "native-completion")
CHECKS = (*catalog.DEFAULT_CHECKS, "download", "launch", *MANUAL)
SHA = "a" * 40
VERSION = "0.5.7+gaaaaaaa"
PREFIX = f"mobe-{VERSION}-cp312-abi3-"
LINUX = PREFIX + "manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
WINDOWS = PREFIX + "win_amd64.whl"
PROMPT = f"Installed mobe {VERSION}\nPlatform: Linux/x86_64\n".encode()
REJECTED = b"mobe install: Expected exactly one wheel for Linux/x86_64 in track internal; found 0\n"


def test_selection_inventory_keeps_full_scope():
    case = next(item for item in catalog.load("3175") if item.code == CODE)
    assert (case.scope, case.test, case.checks) == ("full", ADAPTER, CHECKS)


def test_standalone_adapter_blocks_without_package_identity(tmp_path, monkeypatch):
    case = catalog.Case(3175, CODE, "选择安装包", ADAPTER, CHECKS)
    monkeypatch.setattr(execute, "python_executable", lambda: sys.executable)
    result = execute.run_file(ADAPTER, [case], SHA, "batch", tmp_path, timeout=20)
    assert result[CODE]["checks"] == dict.fromkeys(CHECKS, "BLOCKED")


@pytest.fixture
def probe(tmp_path, monkeypatch):
    from contract.e2e.product import package_selection as selection

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    files = {}
    for name in (LINUX, WINDOWS):
        data = name.encode() * 40
        (wheels / name).write_bytes(data)
        files[name] = sha256(data).hexdigest()
    identity = {
        "sha": SHA,
        "track": "internal",
        "parts": {"wheels": {"files": files}},
        "installed": {"version": VERSION, "file": LINUX, "sha256": files[LINUX], "source": SHA},
    }
    identity["batch"] = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    state = tmp_path / "report/identity.json"
    state.parent.mkdir()
    state.write_text(json.dumps(identity))
    request = {"token": "fresh", "sha": SHA, "batch": identity["batch"], "cases": {CODE: list(CHECKS)}}
    monkeypatch.setenv("MOBE_PRODUCT_PACKAGES", str(tmp_path))
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps(request))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(tmp_path / "result.json"))
    monkeypatch.setattr(selection, "platform_name", lambda: "Linux/x86_64")
    return selection, request, tmp_path


@pytest.mark.parametrize("problem", ["batch", "source", "track", "digest", "foreign", "host"])
def test_unverified_packages_never_reach_installer(probe, monkeypatch, problem):
    selection, request, work = probe
    state = work / "report/identity.json"
    identity = json.loads(state.read_bytes())
    if problem == "batch":
        identity["batch"] = "other"
    if problem == "source":
        identity["installed"]["source"] = "b" * 40
    if problem == "track":
        identity["track"] = "stable"
    if problem in ("digest", "foreign"):
        (work / "wheels" / (LINUX if problem == "digest" else WINDOWS)).write_bytes(b"changed")
    if problem == "host":
        monkeypatch.setattr(selection, "platform_name", lambda: "Darwin/arm64")
    state.write_text(json.dumps(identity))
    monkeypatch.setattr(selection, "script", lambda *a: pytest.fail("unverified wheel"))
    selection.main()
    assert execute.decode(work / "result.json", request)[CODE]["checks"] == dict.fromkeys(CHECKS, "BLOCKED")


@pytest.mark.parametrize(
    ("problem", "changes"),
    [
        ("ok", {}),
        ("unrelated", {"action": "BLOCKED"}),
        ("residue", {"action": "FAIL"}),
        ("wrong-installed", {"action": "FAIL"}),
        ("missing-platform", {"outcome": "FAIL"}),
        ("wrong-version", {"outcome": "FAIL"}),
        ("wrong-receipt", {"recovery": "FAIL"}),
        ("no-interruption", {"download": "BLOCKED", "recovery": "BLOCKED"}),
        ("timeout", {"recovery": "BLOCKED"}),
        ("wrong-build", {"launch": "FAIL"}),
        ("no-browser", {"launch": "BLOCKED"}),
        ("cleanup", {"launch": "BLOCKED"}),
    ],
)
def test_script_stages_are_independent_of_native_evidence(probe, monkeypatch, problem, changes):
    selection, request, work = probe
    attempted = []
    trial = selection.upgrade.Trial

    def script(current, track, name, data):
        assert track == "internal" and data == (work / "wheels" / name).read_bytes()
        attempted.append(name)
        if name == WINDOWS:
            if problem == "residue":
                current.bin.parent.mkdir()
                current.bin.touch()
            if problem == "wrong-installed":
                return subprocess.CompletedProcess([], 0, PROMPT, b"")
            error = b"curl failed" if problem == "unrelated" else REJECTED
            return subprocess.CompletedProcess([], 1, b"", error)
        if problem == "timeout":
            raise subprocess.TimeoutExpired("install", 1)
        receipt = {
            "track": track,
            "installed_version": VERSION,
            "selected_version": VERSION,
            "wheel_asset_name": WINDOWS if problem == "wrong-receipt" else name,
            "wheel_sha256": sha256(data).hexdigest(),
        }
        current.record.parent.mkdir(parents=True)
        current.record.write_text(json.dumps({"install": receipt}))
        current.bin.parent.mkdir()
        current.bin.touch()
        release = current.root / "tools/mobe/lib/python3.12/site-packages/mobe/_gui/release.json"
        release.parent.mkdir(parents=True)
        source = "b" * 40 if problem == "wrong-build" else SHA
        release.write_text(json.dumps({"sourceCommit": source, "packageVersion": VERSION}))
        prompt = PROMPT
        if problem == "missing-platform":
            prompt = prompt.splitlines()[0]
        if problem == "wrong-version":
            prompt = prompt.replace(VERSION.encode(), b"0.5")
        return subprocess.CompletedProcess([], 0, prompt, b"")

    def interrupt(current, track, name, data, fault):
        assert (track, name, fault) == ("internal", LINUX, "download")
        assert not current.bin.exists()
        attempted.append("download")
        return problem != "no-interruption"

    def open_desktop(current, install, channel, version):
        assert not channel and version == VERSION
        if problem == "cleanup":
            raise selection.upgrade.CleanupError
        if problem != "no-browser":
            install["outcome"] = "PASS"

    monkeypatch.setattr(selection, "script", script)
    monkeypatch.setattr(trial, "install", interrupt)
    monkeypatch.setattr(trial, "cli", lambda self, *args: {"packageVersion": VERSION})
    monkeypatch.setattr(trial, "prepare", lambda self: None)
    monkeypatch.setattr(trial, "daemon", lambda self: nullcontext({"version": VERSION}))
    monkeypatch.setattr(trial, "desktop", open_desktop)
    root = work / "probe"
    root.mkdir()
    monkeypatch.setattr(selection.tempfile, "mkdtemp", lambda **kwargs: str(root))
    selection.main()
    row = execute.decode(work / "result.json", request)[CODE]
    expected = {**dict.fromkeys(CHECKS, "PASS"), **dict.fromkeys(MANUAL, "BLOCKED"), **changes}
    if problem in ("wrong-installed", "residue"):
        assert attempted == [WINDOWS]
        expected.update(dict.fromkeys(("outcome", "download", "recovery", "launch"), "BLOCKED"))
    else:
        assert attempted == [WINDOWS, "download", LINUX]
        if problem in ("timeout", "wrong-receipt"):
            expected.update(outcome="BLOCKED", launch="BLOCKED")
    assert row["checks"] == expected
    assert row["status"] == ("FAIL" if "FAIL" in expected.values() else "BLOCKED")


@pytest.mark.skipif(os.name != "posix", reason="requires the POSIX installer")
def test_real_script_rejects_foreign_manifest_and_detects_incomplete_download(tmp_path):
    from contract.e2e.product import package_selection as selection

    host = selection.platform_name()
    trial = selection.upgrade.Trial(tmp_path)
    trial.env.update(UV_OFFLINE="1", TMPDIR=str(tmp_path))
    mismatch = selection.script(trial, "internal", WINDOWS, b"x" * 4096)
    assert mismatch.returncode == 1
    assert f"Expected exactly one wheel for {host} in track internal; found 0".encode() in mismatch.stderr
    native = PREFIX + selection.TAGS[host] + ".whl"
    assert trial.install("internal", native, b"y" * 4096, "download")
    assert not trial.record.exists() and not trial.bin.exists()
