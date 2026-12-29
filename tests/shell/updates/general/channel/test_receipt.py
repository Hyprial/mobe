"""The installer receipt is the single source of truth for the update track."""

from __future__ import annotations

import json
import multiprocessing
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

import mobe.core.app.updates as updates
from mobe.cli.commands.common import pending_restart
from mobe.kernel import ProcessFileLock
from tests.support.upgrade_channel import stub_tool_activation

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "install.sh").is_file())


def _env(tmp_path: Path) -> dict[str, str]:
    return {"XDG_CONFIG_HOME": str(tmp_path / "config")}


def _install(track: str = "nightly", **overrides: Any) -> dict[str, Any]:
    install = {
        "track": track,
        "method": "wheel",
        "installed_at": "2026-12-10T00:00:00Z",
        "selected_version": "0.5.5.6+g940c665",
        "installed_version": "0.5.5.6+g940c665",
        "wheel_version": "0.5.5.6+g940c665",
        "wheel_asset_name": "mobe-0.5.5.6+g940c665-cp312-abi3-manylinux_2_17_x86_64.whl",
        "wheel_sha256": "AB" * 32,
        "wheel_sha256_index": "ab" * 32,
        "wheel_sha256_match": "true",
        "digest_verification": "pass",
        "degraded": "false",
    }
    install.update(overrides)
    return install


def _write(tmp_path: Path, record: Any) -> Path:
    path = tmp_path / "config" / "mobe" / "install.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_receipt_lives_where_the_installers_write_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert updates.receipt_path(_env(tmp_path)) == tmp_path / "config" / "mobe" / "install.json"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    assert updates.receipt_path({}) == tmp_path / "home" / ".config" / "mobe" / "install.json"


def test_a_valid_receipt_is_read_with_a_lowercase_digest(tmp_path: Path) -> None:
    _write(tmp_path, {"schema": 1, "install": _install()})
    receipt = updates.read_install_receipt(_env(tmp_path))
    assert receipt is not None
    assert receipt.track == "nightly"
    assert receipt.wheel_sha256 == "ab" * 32
    assert receipt.installed_version == "0.5.5.6+g940c665"
    assert receipt.tool_dir is None


def test_an_absolute_tool_dir_is_read_from_the_receipt(tmp_path: Path) -> None:
    tool_dir = tmp_path / "uv" / "tools"
    _write(tmp_path, {"schema": 1, "install": _install(tool_dir=str(tool_dir))})
    receipt = updates.read_install_receipt(_env(tmp_path))
    assert receipt is not None
    assert receipt.tool_dir == str(tool_dir)


@pytest.mark.parametrize("tool_dir", ["relative/tools", "", None, 17])
def test_a_malformed_tool_dir_invalidates_the_receipt(tmp_path: Path, tool_dir: Any) -> None:
    _write(tmp_path, {"schema": 1, "install": _install(tool_dir=tool_dir)})
    assert updates.read_install_receipt(_env(tmp_path)) is None


@pytest.mark.parametrize("tool_dir", ["relative/tools", "", 17])
def test_the_writer_rejects_a_malformed_tool_dir(tmp_path: Path, tool_dir: Any) -> None:
    with pytest.raises(ValueError, match="tool_dir.*absolute"):
        updates.write_install_receipt(
            track="stable",
            wheel_asset_name="mobe-0.5.5.7-py3-none-win_amd64.whl",
            wheel_sha256="CD" * 32,
            installed_version="0.5.5.7",
            tool_dir=tool_dir,
            environ=_env(tmp_path),
        )
    assert not updates.receipt_path(_env(tmp_path)).exists()


@pytest.mark.parametrize(
    "record",
    (
        "not json",
        [],
        {"schema": 2, "install": _install()},
        {"schema": 1, "install": _install(method="git")},
        {"schema": 1, "install": _install(track="beta")},
        {"schema": 1, "install": _install(wheel_sha256="")},
        {"schema": 1, "install": _install(installed_version=None)},
        {"schema": 1, "install": _install(tool_dir="/uv/tools", wheel_asset_name="")},
        {"schema": 1},
    ),
)
def test_anything_but_a_schema_1_wheel_receipt_reads_as_none(tmp_path: Path, record: Any) -> None:
    path = tmp_path / "config" / "mobe" / "install.json"
    path.parent.mkdir(parents=True)
    path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    assert updates.read_install_receipt(_env(tmp_path)) is None


def test_receipt_contract_shared_with_native_launcher(tmp_path: Path) -> None:
    fixtures = json.loads((ROOT / "contract/cli/install-receipt-fixtures.json").read_text())
    for case in fixtures["cases"]:
        base = fixtures["legacy"]
        record = {
            "schema": case.get("schema", base["schema"]),
            "install": {**base["install"], **case.get("install", {})},
        }
        locator = record["install"].get("tool_dir")
        if isinstance(locator, str):
            record["install"]["tool_dir"] = locator.replace("$TOOL_DIR", str(tmp_path / "tools"))
        _write(tmp_path, record)
        assert (updates.read_install_receipt(_env(tmp_path)) is not None) == case["valid"], case["name"]


def test_a_missing_receipt_reads_as_none(tmp_path: Path) -> None:
    assert updates.read_install_receipt(_env(tmp_path)) is None


def test_the_upgrade_receipt_has_exactly_the_install_sh_schema(tmp_path: Path) -> None:
    template = re.search(r"printf '(\{\"schema\":1,.*?\})\\n'", (ROOT / "install.sh").read_text())
    assert template is not None
    installer_keys = re.findall(r'"([a-z0-9_]+)":', template.group(1))
    updates.write_install_receipt(
        track="stable",
        wheel_asset_name="mobe-0.5.5.7-py3-none-win_amd64.whl",
        wheel_sha256="CD" * 32,
        installed_version="0.5.5.7",
        tool_dir=str(tmp_path / "uv" / "tools"),
        environ=_env(tmp_path),
    )
    path = updates.receipt_path(_env(tmp_path))
    written = json.loads(path.read_text(encoding="utf-8"))
    assert ["schema", "install", *written["install"]] == installer_keys
    assert written["install"]["wheel_sha256"] == "cd" * 32
    assert written["install"]["method"] == "wheel"
    parsed = updates.read_install_receipt(_env(tmp_path))
    assert parsed is not None
    assert parsed.tool_dir == str(tmp_path / "uv" / "tools")
    assert [item.name for item in path.parent.iterdir()] == ["install.json"]


def test_changing_the_track_rewrites_only_the_track(tmp_path: Path) -> None:
    original = _install(tool_dir=str(tmp_path / "uv" / "tools"))
    _write(tmp_path, {"schema": 1, "install": original, "extra": {"kept": True}})
    updated = updates.write_receipt_track("stable", _env(tmp_path))
    assert updated.track == "stable"
    assert updated.tool_dir == original["tool_dir"]
    written = json.loads(updates.receipt_path(_env(tmp_path)).read_text(encoding="utf-8"))
    assert written["install"] == {**original, "track": "stable"}
    assert written["extra"] == {"kept": True}


def test_every_track_save_advances_the_generation_without_changing_the_schema(tmp_path):
    env = _env(tmp_path)
    record = {"schema": 1, "install": _install(), "extra": {"kept": True}}
    path = _write(tmp_path, record)
    generation = path.with_name(".track-generation")
    seen = set()
    for track in ("nightly", "nightly", "stable", "nightly"):
        updated = updates.write_receipt_track(track, env)
        assert updated.record == {**record, "install": {**record["install"], "track": track}}
        value = generation.read_bytes()
        assert value and value not in seen
        seen.add(value)


@pytest.mark.parametrize("legacy", [False, True])
def test_receipt_snapshot_expires_after_a_round_trip_track_change(tmp_path, legacy):
    env = _env(tmp_path)
    path = _write(tmp_path, {"schema": 1, "install": _install()})
    if not legacy:
        updates.write_receipt_track("nightly", env)
    snapshot = updates.read_install_receipt(env)
    before = path.read_bytes()
    assert snapshot is not None and snapshot == updates.read_install_receipt(env)
    for track in ("stable", "nightly"):
        if legacy:
            replacement = path.with_name("old-writer")
            replacement.write_bytes(before.replace(b"nightly", track.encode()))
            os.replace(replacement, path)
            assert not path.with_name(".track-generation").exists()
        else:
            updates.write_receipt_track(track, env)
    assert path.read_bytes() == before
    assert snapshot != updates.read_install_receipt(env)


def test_invalid_generation_cannot_validate_a_snapshot_but_allows_a_fresh_save(tmp_path):
    env = _env(tmp_path)
    path = _write(tmp_path, {"schema": 1, "install": _install()})
    path.with_name(".track-generation").write_bytes(b"corrupt")
    snapshot = updates.read_install_receipt(env)
    assert snapshot is not None and snapshot != updates.read_install_receipt(env)
    saved = updates.write_receipt_track("stable", env)
    assert saved == updates.read_install_receipt(env)


def test_generation_failure_prevents_an_untracked_track_change(tmp_path):
    env = _env(tmp_path)
    path = _write(tmp_path, {"schema": 1, "install": _install()})
    before = path.read_bytes()
    path.with_name(".track-generation").mkdir()
    with pytest.raises(OSError):
        updates.write_receipt_track("stable", env)
    assert path.read_bytes() == before


def test_changing_the_track_needs_a_receipt_and_a_known_track(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no installer receipt"):
        updates.write_receipt_track("stable", _env(tmp_path))
    _write(tmp_path, {"schema": 1, "install": _install()})
    with pytest.raises(ValueError, match="updateTrack must be one of"):
        updates.write_receipt_track("beta", _env(tmp_path))
    assert updates.read_install_receipt(_env(tmp_path)).track == "nightly"  # type: ignore[union-attr]


@pytest.mark.parametrize("pending", ["file", "directory", "before-lock"])
def test_pending_recovery_prevents_track_commit(tmp_path, monkeypatch, pending):
    env = _env(tmp_path)
    path = _write(tmp_path, {"schema": 1, "install": _install(), "extra": {"kept": True}})
    expected = path.read_bytes()
    marker = path.with_name(".recovery-pending")
    if pending == "directory":
        marker.mkdir()
    elif pending == "file":
        marker.write_text("damaged", encoding="utf-8")
    else:
        acquire = ProcessFileLock.acquire

        def begin(lock, *args, **kwargs):
            if lock.path == path.with_name(".upgrade.lock"):
                marker.touch()
            acquire(lock, *args, **kwargs)

        monkeypatch.setattr(ProcessFileLock, "acquire", begin)
    with pytest.raises(OSError, match="(?i)recover"):
        updates.write_receipt_track("stable", env)
    assert path.read_bytes() == expected
    if pending == "before-lock":
        monkeypatch.setattr(ProcessFileLock, "acquire", acquire)
    if marker.is_dir():
        marker.rmdir()
    else:
        marker.unlink()
    assert updates.write_receipt_track("stable", env).track == "stable"


def _prepare_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, SimpleNamespace]:
    stub_tool_activation(monkeypatch)
    tool_dir = tmp_path / "uv" / "tools"
    wheel = SimpleNamespace(
        track="stable",
        name="mobe-0.5.5.7-py3-none-manylinux_2_17_x86_64.whl",
        sha256="EF" * 32,
        version="0.5.5.7",
    )
    monkeypatch.setattr(pending_restart, "get_services", lambda: SimpleNamespace(CliError=RuntimeError))
    interpreter = tool_dir / "mobe" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    interpreter.chmod(0o700)
    monkeypatch.setattr(pending_restart.sys, "prefix", str(tmp_path / "unrelated-prefix"))
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "unrelated-tools"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    def fake_download(_wheel: Any, directory: Path) -> Path:
        path = directory / wheel.name
        path.write_bytes(b"verified fake wheel")
        return path

    monkeypatch.setattr(updates, "download_wheel", fake_download)
    monkeypatch.setattr(
        pending_restart.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(updates, "read_installation", lambda: SimpleNamespace(version=wheel.version))
    return tool_dir, wheel


def test_successful_upgrade_rewrites_the_guarded_tool_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool_dir, wheel = _prepare_upgrade(tmp_path, monkeypatch)
    completed, installed = pending_restart._install_channel_wheel(
        uv="uv", wheel=wheel, resolved={"track": wheel.track}, tool_dir=str(tool_dir)
    )

    assert completed.returncode == 0
    assert installed.version == wheel.version
    install = json.loads(updates.receipt_path().read_text(encoding="utf-8"))["install"]
    assert install["tool_dir"] == str(tool_dir)
    assert install["wheel_asset_name"] == wheel.name
    assert install["wheel_sha256"] == "ef" * 32
    assert install["installed_version"] == wheel.version


@pytest.fixture
def recovery_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tool_dir, wheel = _prepare_upgrade(tmp_path, monkeypatch)
    path = _write(tmp_path, {"schema": 1, "install": _install(wheel.track, tool_dir=str(tool_dir))})
    activate = Mock(wraps=updates.staging.activate)
    monkeypatch.setattr(updates.staging, "activate", activate)

    def publish():
        return pending_restart._install_channel_wheel(
            uv="uv", wheel=wheel, resolved={"track": wheel.track},
            tool_dir=str(tool_dir), receipt=updates.read_install_receipt(),
        )

    return path, activate, publish


def _hold_recovery_lock(path: Path, ready: Any, finish: Any) -> None:
    with ProcessFileLock(path) as lock:
        lock.acquire(timeout=0)
        ready.set()
        finish.wait(60)


def _assert_publication_stopped(path: Path, activate: Mock, publish: Any) -> None:
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="(?i)recover|恢复"):
        publish()
    activate.assert_not_called()
    assert path.read_bytes() == before


def test_publisher_observes_recovery_started_while_waiting_for_installation_lock(
    recovery_upgrade, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, activate, publish = recovery_upgrade
    acquire = ProcessFileLock.acquire

    def start_recovery(lock: ProcessFileLock, *args: Any, **kwargs: Any) -> None:
        if lock.path == path.with_name(".upgrade.lock"):
            path.with_name(".recovery-pending").write_bytes(b"incomplete")
        acquire(lock, *args, **kwargs)

    monkeypatch.setattr(ProcessFileLock, "acquire", start_recovery)
    _assert_publication_stopped(path, activate, publish)


def test_one_remaining_recovery_command_prevents_publication(recovery_upgrade) -> None:
    path, activate, publish = recovery_upgrade
    users = path.with_name(".recovery-users")
    users.mkdir(mode=0o700)
    context = multiprocessing.get_context("spawn")
    ready, finish = context.Event(), context.Event()
    other = context.Process(
        target=_hold_recovery_lock, args=(users / ("b" * 32 + ".lock"), ready, finish),
    )
    other.start()
    try:
        with ProcessFileLock(users / ("a" * 32 + ".lock")) as first:
            first.acquire(timeout=0)
            assert ready.wait(30)
        _assert_publication_stopped(path, activate, publish)
    finally:
        finish.set()
        other.join(10)
        if other.is_alive():
            other.kill()
            other.join(10)
        other.close()


def test_own_recovery_lock_permits_track_edits_but_not_publication(recovery_upgrade) -> None:
    path, activate, publish = recovery_upgrade
    users = path.with_name(".recovery-users")
    users.mkdir(mode=0o700)
    with ProcessFileLock(users / ("a" * 32 + ".lock")) as lock:
        lock.acquire(timeout=0)
        assert updates.write_receipt_track("nightly").track == "nightly"
        assert updates.write_receipt_track("stable").track == "stable"
        _assert_publication_stopped(path, activate, publish)


def test_unverifiable_recovery_lock_prevents_publication(recovery_upgrade) -> None:
    path, activate, publish = recovery_upgrade
    users = path.with_name(".recovery-users")
    users.mkdir(mode=0o700)
    (users / ("a" * 32 + ".lock")).mkdir(mode=0o700)
    _assert_publication_stopped(path, activate, publish)


def test_released_recovery_locks_and_delegate_allow_publication(recovery_upgrade) -> None:
    path, activate, publish = recovery_upgrade
    users = path.with_name(".recovery-users")
    users.mkdir(mode=0o700)
    with ProcessFileLock(users / ("a" * 32 + ".lock")) as lock:
        lock.acquire(timeout=0)
    path.with_name(".recovery-delegate").touch(mode=0o600)
    _, installed = publish()
    activate.assert_called_once()
    assert updates.read_install_receipt().installed_version == installed.version
