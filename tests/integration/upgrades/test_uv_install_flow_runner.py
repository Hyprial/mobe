"""Focused tests for the E2E-005 isolated install/upgrade/uninstall runner."""

from __future__ import annotations

import hashlib
import importlib.util
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from mobe.core.app import updates
from mobe.core.app.configuration.daemon_proxy.policy import resolve as resolve_proxy

ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = ROOT / "contract" / "e2e" / "run-uv-install-flow.py"
DOC_PATH = ROOT / "contract" / "e2e" / "05-uv-install-flow.md"


def _load_runner(name: str = "e2e005_uv_install_flow") -> Any:
    spec = importlib.util.spec_from_file_location(name, RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    before = sys.path[:]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = before
    return module


def test_runner_is_executable_and_removes_retired_git_tag_upgrade_path() -> None:
    assert RUNNER_PATH.is_file()
    assert os.access(RUNNER_PATH, os.X_OK)
    source = RUNNER_PATH.read_text(encoding="utf-8")

    assert "resolvedTag" not in source
    assert "dependencyLock" not in source
    assert "git+" not in source


def test_scenario_doc_matches_supported_script_channel_contract() -> None:
    doc = DOC_PATH.read_text(encoding="utf-8")

    for heading in ("## Preconditions", "## Steps", "## Assertions"):
        assert heading in doc
    assert "[REAL ENV]" not in doc

    assert "SHA256SUMS" in doc and "install.json" in doc
    assert "resolvedTag" not in doc


def test_build_isolated_environment_scrubs_leaks_and_keeps_uv_and_loopback(
    tmp_path: Path,
) -> None:
    runner = _load_runner()
    uv_path = tmp_path / "host-bin" / "uv"
    uv_path.parent.mkdir(parents=True)
    uv_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv_path.chmod(0o755)
    base_env = {
        "PATH": "/usr/bin:/bin",
        "MOBE_HOME": "/tmp/leaked-home",
        "HARNESS_STATE_DIR": "/tmp/leaked-state",
        "HARNESS_E2E_HOME": "/tmp/leaked-e2e",
        "HARNESS_SOCKET_PATH": "/tmp/leaked.sock",
        "PYTHONPATH": "/tmp/leaked-pythonpath",
        "MOBE_TAILCAT_BINARY": "/tmp/leaked-tailcat",
        "MOBE_BUILD_SKIP_NATIVE": "1",
        "MOBE_BUILD_ALLOW_GLIBC_RAISE": "1",
        "MOBE_TAILCAT_ALLOW_MISSING": "1",
        "MOBE_TRACK": "internal",
        "MOBE_DL_BASE": "/tmp/leaked-base",
        "MOBE_PROXY": "direct",
        "MOBE_AUTOUPDATE_IN_PROCESS_CHILD": "1",
        "XDG_CONFIG_HOME": "/tmp/leaked-xdg-config",
        "XDG_DATA_HOME": "/tmp/leaked-xdg-data",
        "XDG_BIN_HOME": "/tmp/leaked-xdg-bin",
        "UV_INSTALL_DIR": "/tmp/leaked-uv-install",
    }

    run_root = tmp_path / "run"
    env = runner.build_isolated_environment(run_root, uv=str(uv_path), base_env=base_env)

    assert env["HOME"] == str(run_root / "home")
    assert env["XDG_CONFIG_HOME"] == str(run_root / "home" / ".config")
    assert env["UV_NO_CONFIG"] == "1"
    assert env["UV_TOOL_DIR"] == str(run_root / "tools")
    assert env["UV_TOOL_BIN_DIR"] == str(run_root / "bin")
    assert env["UV_CACHE_DIR"] == str(run_root / "cache")
    assert env["UV_PYTHON_DOWNLOADS"] == "never"
    assert env["MOBE_NETWORK_ISOLATED"] == "1"
    assert "MOBE_BUILD_ALLOW_GLIBC_RAISE" not in env
    assert env["MOBE_OWNER"] == "e2e"
    assert env["MOBE_NODE_ID"] == "e2e-uv-install-flow"
    mandatory = resolve_proxy("off", None, (), environ={}, system=lambda: {}).no_proxy
    for entry in mandatory:
        assert entry in env["NO_PROXY"].split(",")
        assert entry in env["no_proxy"].split(",")
    path_entries = env["PATH"].split(os.pathsep)
    assert str(run_root / "bin") in path_entries
    assert str(Path(sys.executable).resolve().parent) in path_entries
    assert str(uv_path.parent.resolve()) in path_entries
    assert not any("/tmp/leaked" in value for value in env.values())


def test_check_install_prerequisites_requires_uv_curl_sh_git_and_hash_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _load_runner()
    monkeypatch.setattr(runner.shutil, "which", lambda name: f"/bin/{name}")
    present = runner.check_install_prerequisites()
    assert set(present) == {"uv", "git", "curl", "sh"}

    monkeypatch.setattr(
        runner.shutil,
        "which",
        lambda name: None if name == "curl" else f"/usr/bin/{name}",
    )
    with pytest.raises(AssertionError, match="missing: curl"):
        runner.check_install_prerequisites()

    monkeypatch.setattr(
        runner.shutil,
        "which",
        lambda name: None if name in ("sha256sum", "shasum") else f"/usr/bin/{name}",
    )
    with pytest.raises(AssertionError, match="sha256sum or shasum"):
        runner.check_install_prerequisites()


@pytest.mark.parametrize(
    ("platform_name", "opt_in", "marker", "expected"),
    [
        ("linux", "1", None, "1"),
        ("linux", "0", None, None),
        ("linux", None, None, None),
        ("linux", "1", "CI", None),
        ("linux", "1", "GITHUB_ACTIONS", None),
        ("linux", "1", "FORGEJO_ACTIONS", None),
        ("linux", "1", "MOBE_BUILD_SOURCE_REMOTE", None),
        ("darwin", "1", None, None),
    ],
)
def test_only_explicit_local_linux_builds_can_tag_the_actual_glibc_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
    opt_in: str | None,
    marker: str | None,
    expected: str | None,
) -> None:
    _load_runner()
    channel = sys.modules["_runner_shared.wheel_channel"]
    flag = "MOBE_BUILD_ALLOW_GLIBC_RAISE"
    for key in (flag, "CI", "GITHUB_ACTIONS", "FORGEJO_ACTIONS", "MOBE_BUILD_SOURCE_REMOTE"):
        monkeypatch.delenv(key, raising=False)
    if opt_in:
        monkeypatch.setenv(flag, opt_in)
    if marker:
        monkeypatch.setenv(marker, "1")
    monkeypatch.setattr(sys, "platform", platform_name)
    runtime = {"HOME": str(tmp_path), "MOBE_CARGO": "cargo"}
    if marker:
        runtime[flag] = "1"
    before = runtime.copy()
    out = tmp_path / "wheels"

    def build(*command: str, env: dict[str, str]) -> str:
        assert command[:2] == ("uv", "build")
        assert env.get(flag) == expected
        assert env["MOBE_CARGO"] == "cargo"
        (out / "mobe-test.whl").write_bytes(b"local")
        return ""

    monkeypatch.setattr(channel, "run", build)
    channel.build_wheel("uv", tmp_path, out, runtime)
    assert runtime == before


def test_loopback_channel_interoperates_with_updates_and_refusals(
    tmp_path: Path,
) -> None:
    runner = _load_runner()
    wheel_v1 = tmp_path / "mobe-0.4.0.dev0-cp312-abi3-macosx_14_0_arm64.whl"
    wheel_v2 = tmp_path / "mobe-0.4.0+g1234567-cp312-abi3-macosx_14_0_arm64.whl"
    wheel_v1.write_bytes(b"wheel-bytes-v1")
    wheel_v2.write_bytes(b"wheel-bytes-v2")
    sha_v1 = hashlib.sha256(wheel_v1.read_bytes()).hexdigest()
    sha_v2 = hashlib.sha256(wheel_v2.read_bytes()).hexdigest()

    def direct_opener(url: str, timeout: float) -> Any:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            url, timeout=timeout
        )

    with runner.LoopbackWheelChannel() as channel:
        parts = urlsplit(channel.base_url)
        assert parts.scheme == "http"
        assert parts.hostname is not None and ipaddress.ip_address(parts.hostname).is_loopback
        assert parts.port is not None and parts.port > 0

        channel.publish("stable", wheel_v1)
        channel.publish("nightly", wheel_v2)
        env = {"MOBE_DL_BASE": channel.base_url}

        dl_dir = tmp_path / "downloads"
        dl_dir.mkdir()
        resolved_v1 = updates.resolve_channel_wheel(
            "stable", environ=env, opener=direct_opener, system="Darwin", machine="arm64"
        )
        assert resolved_v1.name == wheel_v1.name and resolved_v1.sha256 == sha_v1
        assert updates.download_wheel(resolved_v1, dl_dir, environ=env, opener=direct_opener).read_bytes() == b"wheel-bytes-v1"

        resolved_v2 = updates.resolve_channel_wheel(
            "nightly", environ=env, opener=direct_opener, system="Darwin", machine="arm64"
        )
        assert resolved_v2.name == wheel_v2.name and resolved_v2.sha256 == sha_v2
        assert updates.download_wheel(resolved_v2, dl_dir, environ=env, opener=direct_opener).read_bytes() == b"wheel-bytes-v2"

        with pytest.raises(updates.UpdateProbeError, match="HTTP 404"):
            updates.resolve_channel_wheel(
                "internal", environ=env, opener=direct_opener, system="Darwin", machine="arm64"
            )

        channel.publish("nightly", wheel_v2, digest_override="0" * 64)
        tampered = updates.resolve_channel_wheel(
            "nightly", environ=env, opener=direct_opener, system="Darwin", machine="arm64"
        )
        tamper_dir = tmp_path / "tampered"
        tamper_dir.mkdir()
        with pytest.raises(updates.UpdateProbeError, match="SHA-256 mismatch"):
            updates.download_wheel(tampered, tamper_dir, environ=env, opener=direct_opener)
        assert list(tamper_dir.iterdir()) == []


def test_main_preserves_blocked_and_refused_release_gate_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _load_runner()
    monkeypatch.setattr(runner, "check_install_prerequisites", lambda: {"uv": sys.executable})
    monkeypatch.delenv("MOBE_TAILCAT_BINARY", raising=False)
    assert runner.main() == 2
    assert "RESULT BLOCKED E2E-005 uv-install-flow needs MOBE_TAILCAT_BINARY" in capsys.readouterr().out

    non_exec = tmp_path
    monkeypatch.setenv("MOBE_TAILCAT_BINARY", str(non_exec))
    assert runner.main() == 2

    monkeypatch.setattr(runner, "refuse_unisolatable_daemon", lambda *_args, **_kwargs: 3)
    assert runner.main() == 3


def test_receipt_rejects_a_different_track(tmp_path: Path) -> None:
    runner = _load_runner()
    tool_dir = tmp_path / "tools"
    tool_dir.mkdir()
    receipt = tmp_path / "install.json"
    receipt.write_text(
        json.dumps(
            {
                "schema": 1,
                "install": {
                    "track": "stable",
                    "method": "wheel",
                    "installed_version": "0.4.0.dev0",
                    "wheel_asset_name": "mobe-0.4.0.dev0-cp312-abi3-macosx_14_0_arm64.whl",
                    "wheel_sha256": "a" * 64,
                    "wheel_sha256_index": "a" * 64,
                    "digest_verification": "pass",
                    "tool_dir": str(tool_dir),
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    runner.assert_install_receipt(
        receipt,
        track="stable",
        installed_version="0.4.0.dev0",
        wheel_name="mobe-0.4.0.dev0-cp312-abi3-macosx_14_0_arm64.whl",
        wheel_sha256="a" * 64,
        tool_dir=tool_dir,
    )
    with pytest.raises(AssertionError, match="receipt"):
        runner.assert_install_receipt(
            receipt,
            track="nightly",
            installed_version="0.4.0.dev0",
            wheel_name="mobe-0.4.0.dev0-cp312-abi3-macosx_14_0_arm64.whl",
            wheel_sha256="a" * 64,
            tool_dir=tool_dir,
        )


def test_real_install_sh_installs_from_loopback_channel_and_writes_receipt(
    tmp_path: Path,
) -> None:
    runner = _load_runner()
    system, machine = platform.system(), platform.machine()
    if system == "Darwin" and machine in ("arm64", "x86_64"):
        plat = f"macosx_14_0_{machine}"
    elif system == "Linux" and machine in ("x86_64", "aarch64"):
        plat = f"manylinux_2_17_{machine}"
    else:
        pytest.skip(f"install.sh does not support {system}/{machine}")

    wheel = tmp_path / f"mobe-0.4.0.dev0-cp312-abi3-{plat}.whl"
    wheel.write_bytes(b"synthetic-wheel-bytes-for-install-sh")
    wheel_sha = hashlib.sha256(wheel.read_bytes()).hexdigest()

    fake_uv = tmp_path / "uv-shim" / "uv"
    fake_uv.parent.mkdir(parents=True)
    fake_uv.write_text(
        "\n".join(
            (
                "#!/bin/sh",
                "set -eu",
                'if [ "$1" = "tool" ] && [ "$2" = "dir" ]; then',
                '  printf "%s\\n" "$UV_TOOL_DIR"',
                "  exit 0",
                "fi",
                'if [ "$1" = "tool" ] && [ "$2" = "list" ]; then',
                '  printf "mobe v0.4.0.dev0\\n"',
                "  exit 0",
                "fi",
                'if [ "$1" = "tool" ] && [ "$2" = "install" ]; then',
                '  mkdir -p "$UV_TOOL_DIR/mobe/bin" "$UV_TOOL_BIN_DIR"',
                '  printf "#!/bin/sh\\nexit 0\\n" > "$UV_TOOL_DIR/mobe/bin/python"',
                '  chmod 755 "$UV_TOOL_DIR/mobe/bin/python"',
                '  printf "#!/bin/sh\\nexit 0\\n" > "$UV_TOOL_BIN_DIR/mobe"',
                '  chmod 755 "$UV_TOOL_BIN_DIR/mobe"',
                "  exit 0",
                "fi",
                "exit 1",
                "",
            )
        ),
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)

    run_root = tmp_path / "isolated-run"
    env = runner.build_isolated_environment(run_root, uv=str(fake_uv))
    sh_bin = shutil.which("sh")
    assert sh_bin is not None

    with runner.LoopbackWheelChannel() as channel:
        channel.publish("stable", wheel)
        completed = subprocess.run(
            [sh_bin, str(runner.INSTALL_SCRIPT)],
            env={**env, "MOBE_DL_BASE": channel.base_url, "MOBE_TRACK": "stable"},
            text=True,
            capture_output=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout

    receipt = run_root / "home" / ".config" / "mobe" / "install.json"
    runner.assert_install_receipt(
        receipt,
        track="stable",
        installed_version="0.4.0.dev0",
        wheel_name=wheel.name,
        wheel_sha256=wheel_sha,
        tool_dir=run_root / "tools",
    )
    assert (run_root / "bin" / "mobe").is_file()
