"""Only a script install upgrades itself; developer installs are reported and left alone."""

from __future__ import annotations

import json
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common.root import app
from mobe.cli.commands.upgrade import commands
from mobe.cli.commands.common.services import get_services
from mobe.core.app import updates

VERSION = "0.5.5.5"
WHEEL = f"mobe-{VERSION}-cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
SCRIPT_ORIGIN = {"url": f"file:///tmp/mobe-install.abcd/{WHEEL}", "archive_info": {}}


@pytest.fixture
def dist_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    info = tmp_path / f"mobe-{VERSION}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: mobe\nVersion: {VERSION}\n")
    monkeypatch.setattr(
        updates.installation,
        "package_distribution",
        lambda name: PathDistribution(info),
    )
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return info


def write_receipt(tmp_path: Path, *, wheel: str = WHEEL, version: str = VERSION) -> None:
    receipt = tmp_path / "config/mobe/install.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(
        json.dumps(
            {
                "schema": 1,
                "install": {
                    "track": "nightly",
                    "method": "wheel",
                    "wheel_asset_name": wheel,
                    "wheel_sha256": "a" * 64,
                    "installed_version": version,
                },
            }
        )
    )


def forbid_upgrade(*args: object, **kwargs: object) -> None:
    pytest.fail("a developer install must return before entering the update path")


DEVELOPER_ORIGINS = [
    pytest.param(None, False, updates.INSTALL_KIND_INDEX, id="index"),
    pytest.param(None, True, updates.INSTALL_KIND_INDEX, id="index-with-receipt"),
    pytest.param(
        {
            "url": "https://example.test/mobe.git",
            "vcs_info": {"vcs": "git", "commit_id": "1" * 40},
        },
        True,
        updates.INSTALL_KIND_VCS,
        id="vcs",
    ),
    pytest.param(
        {"url": "file:///src/mobe", "dir_info": {"editable": True}},
        True,
        updates.INSTALL_KIND_LOCAL,
        id="editable-checkout",
    ),
    pytest.param(
        {"url": "git+file:///src/mobe", "vcs_info": {"vcs": "git", "commit_id": "2" * 40}},
        True,
        updates.INSTALL_KIND_LOCAL,
        id="git-file",
    ),
    pytest.param(SCRIPT_ORIGIN, False, updates.INSTALL_KIND_LOCAL, id="wheel-without-receipt"),
    pytest.param(
        {**SCRIPT_ORIGIN, "archive_info": {"hashes": {"sha256": "b" * 64}}},
        True,
        updates.INSTALL_KIND_LOCAL,
        id="wheel-digest-differs-from-receipt",
    ),
    pytest.param(
        {**SCRIPT_ORIGIN, "archive_info": {"hash": "sha256=" + "b" * 64}},
        True,
        updates.INSTALL_KIND_LOCAL,
        id="legacy-wheel-digest-differs-from-receipt",
    ),
    pytest.param(
        {"url": f"file:///build/{WHEEL.replace(VERSION, '0.5.5.4')}", "archive_info": {}},
        True,
        updates.INSTALL_KIND_LOCAL,
        id="wheel-not-the-receipts",
    ),
]


@pytest.mark.parametrize(("origin", "receipt", "kind"), DEVELOPER_ORIGINS)
def test_developer_install_prints_hint_before_init_or_resolution(
    dist_info, tmp_path, monkeypatch, origin, receipt, kind
):
    if origin is not None:
        (dist_info / "direct_url.json").write_text(json.dumps(origin))
    if receipt:
        write_receipt(tmp_path)
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", forbid_upgrade)
    monkeypatch.setattr(commands, "_resolve_channel_target", forbid_upgrade)
    monkeypatch.setattr(commands, "_run_upgrade_steps", forbid_upgrade)
    monkeypatch.setattr(updates, "resolve_channel_wheel", forbid_upgrade)
    monkeypatch.setattr(updates, "download_wheel", forbid_upgrade)

    result = CliRunner().invoke(app, ["daemon", "upgrade", "--force"])
    assert result.exit_code == 0, result.exception
    assert result.stdout.strip() == updates.DEVELOPER_UPGRADE_HINTS[kind]

    result = CliRunner().invoke(app, ["daemon", "upgrade", "--force", "--json"])
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["skipped"] is True and payload["upgraded"] is False
    assert payload["installKind"] == kind
    assert payload["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[kind]
    assert not (tmp_path / "home").exists()


def test_script_install_enters_the_update_path(dist_info, tmp_path, monkeypatch):
    (dist_info / "direct_url.json").write_text(json.dumps(SCRIPT_ORIGIN))
    write_receipt(tmp_path)
    reached: list[str] = []

    def stop_at_home_check() -> None:
        reached.append("home")
        raise get_services().CliError("REACHED", "update path entered")

    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", stop_at_home_check)
    assert updates.current_install_kind() == updates.INSTALL_KIND_SCRIPT

    result = CliRunner().invoke(app, ["daemon", "upgrade", "--json"])
    assert result.exit_code == 1, result.exception
    assert json.loads(result.stdout)["code"] == "REACHED"
    assert reached == ["home"]


def test_daemon_scheduler_child_records_developer_install_hint(
    dist_info, tmp_path, monkeypatch
):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "settings.json").write_text('{"autoUpgrade":true}')
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setattr(get_services(), "_perform_upgrade_and_report", forbid_upgrade)
    monkeypatch.setattr(get_services(), "_lark_auth_timer_check", forbid_upgrade)
    result = CliRunner().invoke(app, ["daemon", "upgrade", "run", "--json"])
    assert result.exit_code == 0, result.exception
    record = json.loads(result.stdout)
    assert record["ok"] and record["skipped"] and not record["upgraded"]
    assert record["installKind"] == updates.INSTALL_KIND_INDEX
    assert record["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[updates.INSTALL_KIND_INDEX]
    assert record == json.loads((tmp_path / "state/autoupdate-last.json").read_text())


@pytest.mark.parametrize(
    "origin",
    [
        SCRIPT_ORIGIN,
        {"url": "file:///src/mobe", "dir_info": {"editable": True}},
        {
            "url": "https://example.test/mobe.git",
            "vcs_info": {"vcs": "git", "commit_id": "1" * 40},
        },
    ],
)
def test_direct_wheel_editable_and_git_provenance_preserved(dist_info, origin):
    (dist_info / "direct_url.json").write_text(json.dumps(origin))
    installed = updates.read_installation()
    assert not installed.from_package_index
    assert installed.url == origin["url"]
    assert installed.archive is ("archive_info" in origin)
    assert installed.vcs is ("vcs_info" in origin)
