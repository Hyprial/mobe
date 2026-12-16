"""Offline script upgrades with real uv entry points and disposable tool roots."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

import mobe.cli.runtime.entry  # noqa: F401
import mobe.core.app.updates as updates
from mobe.cli.commands.common.services import get_services


def _wheel(directory: Path, version: str, mode: str = "ok") -> Path:
    path = directory / f"mobe-{version}-py3-none-any.whl"
    info = f"mobe-{version}.dist-info"
    reported = "0.0" if mode == "wrong-version" else version
    with ZipFile(path, "w") as archive:
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: mobe\nVersion: {version}\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        if mode != "no-entry":
            archive.writestr(
                f"{info}/entry_points.txt", "[console_scripts]\nmobe = mobe:main\n"
            )
        body = (
            "import json\ndef main():\n"
            f"    print(json.dumps(dict(ok=True, packageVersion={reported!r})))\n"
        )
        if mode == "broken":
            body = "def main():\n    raise SystemExit(1)\n"
        archive.writestr("mobe/__init__.py", body)
        archive.writestr(
            f"{info}/RECORD",
            "".join(f"{name},,\n" for name in archive.namelist())
            + f"{info}/RECORD,,\n",
        )
    return path


def _version(binary: Path) -> str:
    result = subprocess.run(
        [str(binary), "version", "--json"],
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    return json.loads(result.stdout)["packageVersion"]


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "isolated home"
    root.mkdir()
    for key, subdir in (
        ("HOME", ""),
        ("USERPROFILE", ""),
        ("UV_TOOL_DIR", "tools"),
        ("UV_TOOL_BIN_DIR", "bin"),
        ("UV_CACHE_DIR", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
    ):
        monkeypatch.setenv(key, str(root / subdir))
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    for key in ("UV_OFFLINE", "UV_NO_CONFIG"):
        monkeypatch.setenv(key, "1")
    old = _wheel(root, "0.5.6.1")
    subprocess.run(
        ["uv", "tool", "install", "--python", sys.executable, str(old)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    tools = root / "tools"
    updates.write_install_receipt(
        track="stable",
        wheel_asset_name=old.name,
        wheel_sha256=hashlib.sha256(old.read_bytes()).hexdigest(),
        installed_version="0.5.6.1",
        tool_dir=str(tools),
    )
    prefix = tools / "mobe"
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.syspath_prepend(str(next(prefix.glob("**/site-packages"))))
    monkeypatch.setattr(
        get_services(), "_running_daemon_before_upgrade", lambda _: None
    )
    monkeypatch.setattr(
        get_services(), "_prime_post_install_restart_imports", lambda: None
    )
    assert updates.current_install_kind() == "script"
    assert _version(_public(tools)) == "0.5.6.1"
    return tools


def _public(tools: Path) -> Path:
    return tools.parent / "bin" / ("mobe.exe" if os.name == "nt" else "mobe")


def _offer(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    body = path.read_bytes()
    wheel = updates.ChannelWheel(
        "stable",
        "https://example.test/" + path.name,
        path.name,
        hashlib.sha256(body).hexdigest(),
        updates.wheel_version(path.name),
    )
    monkeypatch.setattr(updates, "resolve_channel_wheel", lambda track: wheel)
    download = updates.download_wheel
    monkeypatch.setattr(
        updates,
        "download_wheel",
        lambda w, d: download(w, d, opener=lambda *_: io.BytesIO(body)),
    )


def test_exact_version_skips_even_if_manifest_digest_changed(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.1", "broken"))
    monkeypatch.setattr(
        updates, "download_wheel", lambda *_: pytest.fail("downloaded same version")
    )
    result = get_services()._perform_upgrade(
        force=False, restart=False, awaiting_confirmation=True
    )
    assert result["upgraded"] is False
    assert _version(_public(tools)) == "0.5.6.1"


@pytest.mark.parametrize("mode", ["no-entry", "broken", "wrong-version", "receipt"])
def test_failure_preserves_running_tool_and_receipt(
    mode: str, tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2", mode))
    old = updates.receipt_path().read_bytes()
    if mode == "receipt":

        def refuse(**kwargs):
            raise OSError("receipt unavailable")

        monkeypatch.setattr(updates, "write_install_receipt", refuse)
    with pytest.raises(get_services().CliError) as caught:
        get_services()._perform_upgrade(force=False, restart=False)
    assert caught.value.code in {
        "UPGRADE_FAILED",
        "UPGRADE_REPORT_FAILED",
        "UPGRADE_VERSION_MISMATCH",
    }
    assert _public(tools).is_file()
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old
    assert updates.current_install_kind() == "script"


@pytest.mark.parametrize("mode", ["timeout", "kill"])
def test_interrupted_install_cannot_remove_live_tool(
    mode: str, tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    run = subprocess.run
    child = """
import os, signal, sys, time
from pathlib import Path
tool = Path(os.environ["UV_TOOL_DIR"]) / "mobe"
link = Path(os.environ["UV_TOOL_BIN_DIR"]) / sys.argv[1]
if link.exists():
    link.rename(link.with_name("previous"))
if tool.exists():
    tool.rename(tool.with_name("previous"))
(Path(os.environ["HOME"]) / "started").touch()
if sys.argv[2] == "timeout":
    time.sleep(60)
else:
    os.kill(os.getpid(), signal.SIGTERM)
"""

    def interrupt(argv, **kwargs):
        if argv[1:3] == ["tool", "install"]:
            argv = [sys.executable, "-c", child, _public(tools).name, mode]
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", interrupt)
    monkeypatch.setattr(updates, "UV_INSTALL_TIMEOUT", 2)
    old = updates.receipt_path().read_bytes()
    with pytest.raises(
        get_services().CliError, match="timed out" if mode == "timeout" else "exit -?15"
    ):
        get_services()._perform_upgrade(force=False, restart=False)
    assert (tools.parent / "started").exists()
    assert _public(tools).is_file()
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old


def test_verified_install_keeps_uv_and_both_entry_points_working(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    result = get_services()._perform_upgrade(force=False, restart=False)
    assert result["upgraded"] is True
    assert _version(_public(tools)) == "0.5.6.2"
    assert (
        _version(
            tools / "mobe" / ("Scripts/mobe.exe" if os.name == "nt" else "bin/mobe")
        )
        == "0.5.6.2"
    )
    assert updates.current_install_kind() == "script"
    assert updates.read_install_receipt().tool_dir == str(tools)
    receipt = tomllib.loads(
        (tools / "mobe/uv-receipt.toml").read_text(encoding="utf-8")
    )
    assert Path(receipt["tool"]["entrypoints"][0]["install-path"]) == _public(tools)
    assert "mobe v0.5.6.2" in subprocess.check_output(
        ["uv", "tool", "list"], text=True, timeout=15
    )


def test_explicit_force_can_replace_same_version_and_requests_restart(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel = _wheel(tmp_path, "0.5.6.1")
    with ZipFile(wheel, "a") as archive:
        archive.writestr("mobe/data.txt", "rebuilt")
    _offer(monkeypatch, wheel)
    monkeypatch.setattr(
        get_services(), "_running_daemon_before_upgrade", lambda _: {"pid": 123}
    )
    result = get_services()._perform_upgrade(force=True, restart=False)
    assert result["upgraded"] is True
    assert result["restartRequired"] is True
    assert (
        updates.read_install_receipt().wheel_sha256
        == hashlib.sha256(wheel.read_bytes()).hexdigest()
    )
    assert _version(_public(tools)) == "0.5.6.1"


def test_change_of_track_during_install_stops_publication(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    download = updates.download_wheel

    def switch_track(wheel, directory):
        updates.write_receipt_track("internal")
        return download(wheel, directory)

    monkeypatch.setattr(updates, "download_wheel", switch_track)
    with pytest.raises(get_services().CliError, match="track changed"):
        get_services()._perform_upgrade(force=False, restart=False)
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.read_install_receipt().track == "internal"


def test_active_entry_failure_rolls_back_before_writing_receipt(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    old = updates.receipt_path().read_bytes()
    check = updates.staging._check
    observed = []

    def check_entry(prefix: Path, version: str):
        check(prefix, version)
        observed.append(_version(_public(tools)))
        if prefix == tools / "mobe":
            raise OSError("active check failed")

    monkeypatch.setattr(updates.staging, "_check", check_entry)
    with pytest.raises(get_services().CliError, match="active check failed"):
        get_services()._perform_upgrade(force=False, restart=False)
    assert observed == ["0.5.6.1", "0.5.6.2"]
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old
