"""Install kind, the autoUpgrade default and where upgrades find uv."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import mobe.core.app.updates as updates
import mobe.core.app.updates.installation as installation_module
from tests.support.upgrade_channel import script_installation, script_receipt, wheel_name


def test_a_receipt_matched_file_wheel_is_a_script_install() -> None:
    kind = updates.installation_kind(script_installation("0.5.5.6"), script_receipt("0.5.5.6"))
    assert kind == updates.INSTALL_KIND_SCRIPT


def test_a_percent_encoded_wheel_url_still_matches_the_receipt() -> None:
    version = "0.5.5.6+g940c665"
    installation = updates.Installation(
        version=version,
        url=f"file:///tmp/mobe-install.x/{wheel_name(version).replace('+', '%2B')}",
        archive=True,
    )
    assert updates.installation_kind(installation, script_receipt(version)) == updates.INSTALL_KIND_SCRIPT


@pytest.mark.parametrize(
    ("installation", "receipt", "kind"),
    (
        (updates.Installation(version="0.5.5.6", url=None, from_package_index=True),
         script_receipt("0.5.5.6"), updates.INSTALL_KIND_INDEX),
        (updates.Installation(version="0.5.5.6", url="git+https://example.test/mobe.git", vcs=True),
         script_receipt("0.5.5.6"), updates.INSTALL_KIND_VCS),
        (script_installation("0.5.5.6"), None, updates.INSTALL_KIND_LOCAL),
        (script_installation("0.5.5.6"), script_receipt("0.5.5.5"), updates.INSTALL_KIND_LOCAL),
        (updates.Installation(version="0.5.5.6", url="file:///src/mobe", editable=True),
         script_receipt("0.5.5.6"), updates.INSTALL_KIND_LOCAL),
        (updates.Installation(version="0.5.5.6", url=f"https://example.test/{wheel_name('0.5.5.6')}", archive=True),
         script_receipt("0.5.5.6"), updates.INSTALL_KIND_LOCAL),
    ),
    ids=("index", "vcs", "wheel-without-receipt", "receipt-of-other-wheel", "editable-checkout", "remote-archive"),
)
def test_everything_else_is_a_developer_install(
    installation: updates.Installation, receipt: updates.InstallReceipt | None, kind: str
) -> None:
    assert updates.installation_kind(installation, receipt) == kind
    assert kind in updates.DEVELOPER_UPGRADE_HINTS


def test_pep_610_archive_metadata_is_read_as_installed_by_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"file:///tmp/mobe-install.x/{wheel_name('0.5.5.6+g940c665')}"
    dist = SimpleNamespace(
        version="0.5.5.6+g940c665",
        read_text=lambda name: json.dumps({"url": url, "archive_info": {}}),
    )
    monkeypatch.setattr(installation_module, "package_distribution", lambda name: dist)
    assert updates.read_installation() == updates.Installation(
        version="0.5.5.6+g940c665", url=url, archive=True
    )


def _settings(home: Path, text: str | None) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    if text is not None:
        (home / "settings.json").write_text(text, encoding="utf-8")
    return home


@pytest.mark.parametrize(
    ("text", "kind", "enabled"),
    (
        (None, updates.INSTALL_KIND_SCRIPT, True),
        ("{}", updates.INSTALL_KIND_SCRIPT, True),
        ('{"autoUpgrade": false}', updates.INSTALL_KIND_SCRIPT, False),
        ('{"autoUpgrade": true}', updates.INSTALL_KIND_SCRIPT, True),
        ('{"autoUpgrade": "yes"}', updates.INSTALL_KIND_SCRIPT, False),
        ("{not json", updates.INSTALL_KIND_SCRIPT, False),
        (None, updates.INSTALL_KIND_INDEX, False),
        ('{"autoUpgrade": true}', updates.INSTALL_KIND_VCS, False),
        ('{"autoUpgrade": true}', updates.INSTALL_KIND_LOCAL, False),
    ),
)
def test_auto_upgrade_defaults_on_only_for_script_installs(
    tmp_path: Path, text: str | None, kind: str, enabled: bool
) -> None:
    home = _settings(tmp_path / "home", text)
    assert updates.auto_upgrade_enabled(home, install_kind=kind) is enabled


def test_turning_auto_upgrade_off_is_remembered(tmp_path: Path) -> None:
    home = _settings(tmp_path / "home", '{"other": 1}')
    updates.write_auto_upgrade(False, home)
    assert json.loads((home / "settings.json").read_text()) == {"other": 1, "autoUpgrade": False}
    assert updates.auto_upgrade_enabled(home, install_kind=updates.INSTALL_KIND_SCRIPT) is False


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits; Windows uses uv.exe")
def test_uv_is_found_on_path_first(tmp_path: Path) -> None:
    on_path = _executable(tmp_path / "path" / "uv")
    _executable(tmp_path / "install" / "uv")
    found = updates.locate_uv({"PATH": str(on_path.parent), "UV_INSTALL_DIR": str(tmp_path / "install")})
    assert found == str(on_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits; Windows uses uv.exe")
def test_uv_falls_back_to_the_installer_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = _executable(tmp_path / "install" / "uv")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert updates.locate_uv({"PATH": str(empty), "UV_INSTALL_DIR": str(explicit.parent)}) == str(explicit)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    default = _executable(tmp_path / "home" / ".local" / "bin" / "uv")
    assert updates.locate_uv({"PATH": str(empty)}) == str(default)


def test_missing_uv_is_refused_without_guessing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(updates.UpdateProbeError, match="uv was not found on PATH or in"):
        updates.locate_uv({"PATH": str(empty)})


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits; Windows uses uv.exe")
def test_uv_falls_back_to_recorded_service_uv_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "empty"
    empty.mkdir()
    recorded = _executable(tmp_path / "custom" / "bin" / "uv")
    env = {"PATH": str(empty), updates.SERVICE_UV_PATH_ENV: str(recorded)}
    assert updates.locate_uv(env) == str(recorded)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits; Windows uses uv.exe")
def test_path_and_default_dir_take_precedence_over_recorded_service_uv_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    on_path = _executable(tmp_path / "path" / "uv")
    default = _executable(tmp_path / "home" / ".local" / "bin" / "uv")
    recorded = _executable(tmp_path / "custom" / "bin" / "uv")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert updates.locate_uv({"PATH": str(on_path.parent), updates.SERVICE_UV_PATH_ENV: str(recorded)}) == str(on_path)
    assert updates.locate_uv({"PATH": str(empty), updates.SERVICE_UV_PATH_ENV: str(recorded)}) == str(default)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits; Windows uses uv.exe")
def test_gone_non_executable_or_relative_service_uv_path_refuses_with_same_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "empty"
    empty.mkdir()
    non_exec = tmp_path / "nonexec" / "uv"
    non_exec.parent.mkdir(parents=True)
    non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
    non_exec.chmod(0o644)
    directory = tmp_path / "dir_uv"
    directory.mkdir()
    for bad in (str(tmp_path / "missing" / "uv"), str(non_exec), str(directory), "relative/uv"):
        with pytest.raises(updates.UpdateProbeError, match="uv was not found on PATH or in"):
            updates.locate_uv({"PATH": str(empty), updates.SERVICE_UV_PATH_ENV: bad})
