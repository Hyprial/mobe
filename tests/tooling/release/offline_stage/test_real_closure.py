"""Real uv.lock closure and end-to-end offline dry-run tests on macOS arm64."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.tooling.release.offline_stage.support import (
    COMMIT,
    LOCK_PATH,
    OFFLINE_SEED_DIR,
    PINS_PATH,
    ROOT,
    TARGET,
    load_offline_module,
    make_mobe_wheel,
    write_mock_helpers,
)


def test_real_uv_lock_arm64_closure_has_required_core_and_no_extras_or_sdists() -> None:
    inputs_mod = load_offline_module("inputs")
    pins = inputs_mod.load_pins(PINS_PATH)
    closure = inputs_mod.resolve_lock_closure(
        LOCK_PATH,
        python_version=pins["python"]["version"],
        target=TARGET,
    )
    names = {item.package for item in closure}
    assert {"mcp", "typesafe-sdk", "lark-oapi"}.issubset(names)
    for forbidden in (
        "pytest",
        "pytest-xdist",
        "ruff",
        "dingtalk-stream",
        "matrix-nio",
        "vodozemac",
        "wecom-aibot-python-sdk",
        "pywin32",
        "colorama",
        "httpx2-jsfetch",
    ):
        assert forbidden not in names, forbidden
    for sdk in inputs_mod.FORBIDDEN_HARNESS_SDKS:
        assert sdk not in names, sdk
    for item in closure:
        assert item.filename.endswith(".whl")
        assert item.size > 0
        assert len(item.sha256) == 64
        assert item.url.startswith("https://files.pythonhosted.org/")


@pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="native macOS arm64 execution check",
)
def test_real_cli_stage_and_dry_offline_uv_against_real_closure(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    pins = inputs_mod.load_pins(PINS_PATH)
    cache_path = os.environ.get("MOBE_TEST_SEED_CACHE")
    if not cache_path:
        pytest.skip("set MOBE_TEST_SEED_CACHE to a local directory with the pinned arm64 inputs")
    cache = Path(cache_path)
    uv_cached = cache / "downloads" / f"uv-{pins['uv']['version']}-{TARGET}.tar.gz"
    pbs_name = pins["python"]["url"].rsplit("/", 1)[1].replace("%2B", "+")
    pbs_cached = cache / "downloads" / pbs_name
    wheels_cached = cache / "wheels"

    assert uv_cached.is_file() and pbs_cached.is_file() and wheels_cached.is_dir()

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    mobe_wheel = make_mobe_wheel(
        tmp_path / "dist",
        version=version,
        commit=COMMIT,
        requires_dist=list(pyproject["project"]["dependencies"]),
    )
    helpers_dir = write_mock_helpers(tmp_path / "helpers")
    out = tmp_path / "offline-seed"

    env = dict(os.environ)
    env["UV_NO_CONFIG"] = "1"
    env["UV_CACHE_DIR"] = str(tmp_path / "uv-cache")
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    completed = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "python",
            str(OFFLINE_SEED_DIR / "stage.py"),
            "--wheel",
            str(mobe_wheel),
            "--out",
            str(out),
            "--source-commit",
            COMMIT,
            "--uv-archive",
            str(uv_cached),
            "--python-archive",
            str(pbs_cached),
            "--wheels-dir",
            str(wheels_cached),
            "--helpers-dir",
            str(helpers_dir),
            "--offline",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    summary = json.loads(completed.stdout)
    assert summary["ok"] is True
    assert summary["target"] == TARGET
    assert summary["sourceCommit"] == COMMIT
    assert summary["dryRun"]["ok"] is True
    expected_count = 1 + len(inputs_mod.resolve_lock_closure(LOCK_PATH, python_version=pins["python"]["version"], target=TARGET))
    assert summary["dryRun"]["resolvedCount"] == expected_count

    staged_inputs = json.loads((out / "inputs.json").read_text(encoding="utf-8"))
    assert staged_inputs["target"] == TARGET
    assert staged_inputs["sourceCommit"] == COMMIT
    assert staged_inputs["pythonVersion"] == pins["python"]["version"]
    assert staged_inputs["uvVersion"] == pins["uv"]["version"]
    assert staged_inputs["wheel"] == mobe_wheel.name
    assert len(staged_inputs["provenance"]["wheels"]) == expected_count
    assert not (out / "manifest.json").exists()
    assert not (out / "SHA256SUMS").exists()
    assert (out / "python" / "lib" / "libpython3.12.dylib").is_file()
    assert (out / "python" / "lib" / "python3.12" / "LICENSE.txt").is_file()
    assert list((out / "python").rglob("*.a")) == []
    assert list((out / "python").rglob("*.pyc")) == []
    assert list((out / "python").rglob("__pycache__")) == []
    assert list((out / "python").rglob("*tkinter*")) == []
    assert list((out / "python").rglob("*libtcl*")) == []
    assert list((out / "python").rglob("*libtk*")) == []

    omitted = {entry["path"]: entry for entry in staged_inputs["provenance"]["python"]["omitted"]}
    assert omitted["python/lib/itcl4.3.8/libitclstub.a"] == {
        "path": "python/lib/itcl4.3.8/libitclstub.a",
        "reason": "static-library",
        "sha256": "a0f7d4132bf84a81abf9721c1239c37512cf47d848c7fde8e1d3e52a722239a5",
        "size": 1840,
    }
    assert omitted["python/lib/itcl4.3.8/libitclstub4.3.8.a"] == {
        "path": "python/lib/itcl4.3.8/libitclstub4.3.8.a",
        "reason": "static-library",
        "sha256": "a0f7d4132bf84a81abf9721c1239c37512cf47d848c7fde8e1d3e52a722239a5",
        "size": 1840,
    }
    assert omitted["python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz"] == {
        "path": "python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz",
        "reason": "tcl-tk",
        "sha256": "22b8b49a17178863832dbbb646946b38f0f879cb1cd5cb3e7490e62a055fc623",
        "size": 70835,
    }
    assert omitted["python/lib/python3.12/lib-dynload/_tkinter.cpython-312-darwin.so"]["reason"] == "tcl-tk"
    assert omitted["python/lib/libtcl9.0.dylib"]["reason"] == "tcl-tk"
    assert omitted["python/lib/libtcl9tk9.0.dylib"]["reason"] == "tcl-tk"
    assert omitted["python/lib/python3.12/tkinter/__init__.py"]["reason"] == "tcl-tk"

    signing_dir = str(ROOT / "packaging" / "clients" / "signing")
    if signing_dir not in sys.path:
        sys.path.insert(0, signing_dir)
    import archives

    report = archives.scan_archives(out)
    assert not archives.blocking(report), report

    incomplete_mobe = make_mobe_wheel(
        tmp_path / "incomplete",
        version=version,
        commit=COMMIT,
        requires_dist=list(pyproject["project"]["dependencies"]) + ["nonexistent-offline-dep==9.9.9"],
    )
    failed_out = tmp_path / "offline-seed-fail"
    failed = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "python",
            str(OFFLINE_SEED_DIR / "stage.py"),
            "--wheel",
            str(incomplete_mobe),
            "--out",
            str(failed_out),
            "--source-commit",
            COMMIT,
            "--uv-archive",
            str(uv_cached),
            "--python-archive",
            str(pbs_cached),
            "--wheels-dir",
            str(wheels_cached),
            "--helpers-dir",
            str(helpers_dir),
            "--offline",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1
    assert not failed_out.exists()
    fail_payload = json.loads(failed.stdout)
    assert fail_payload["ok"] is False
    assert "dry offline uv" in fail_payload["error"]
