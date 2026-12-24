"""A track can move backwards, and nothing about that reads as an error.

Withdraw a bad release, repoint a track's manifest at an earlier wheel, and a
check that only asks "is it different?" installs the older build on every
machine on that track.  So the channel decision has a direction: an older
public version is a downgrade, declined unless a person asks for it with
``--allow-downgrade`` (also the path after ``mobe config set updateTrack
stable`` from a newer nightly).

The control group matters as much as the refusal: a deliberate downgrade must
still install, or "never downgrade" would pass every rollback test here while
removing the one lever a person has when a release turns out bad.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import mobe.core.app.updates as updates
from mobe.cli.commands.common.services import get_services as _cli_get_services
from tests.shell.cli.installation.restart.support import _fake_upgrade
from tests.support.upgrade_channel import (
    channel_wheel,
    fake_script_channel,
    script_installation,
    script_receipt,
)


def _decide(
    installed: str | None,
    offered: str,
    *,
    receipt_sha: str | None = None,
    offered_sha: str | None = None,
    with_receipt: bool = True,
) -> str:
    installation = (
        script_installation(installed)
        if installed is not None
        else updates.Installation(version=None, url=None)
    )
    receipt = (
        script_receipt(installed or "0", sha256=receipt_sha) if with_receipt else None
    )
    wheel = channel_wheel(offered)
    if offered_sha is not None:
        wheel = updates.ChannelWheel(
            track=wheel.track, url=wheel.url, name=wheel.name, sha256=offered_sha,
            version=wheel.version,
        )
    return updates.channel_decision(installation, receipt, wheel)


def test_a_rolled_back_track_is_a_downgrade() -> None:
    assert _decide("0.5.5.6", "0.5.5.5") == updates.DECISION_DOWNGRADE


def test_a_rolled_back_track_is_a_downgrade_across_a_dev_version() -> None:
    """``0.4.2.dev7`` is newer than ``0.4.1``, and the decision has to agree."""

    assert _decide("0.4.2.dev7", "0.4.1") == updates.DECISION_DOWNGRADE


def test_nightly_to_an_older_stable_is_a_downgrade() -> None:
    """The local ``+g<sha>`` label is ignored; the public version decides."""

    assert _decide("0.5.5.6+g940c665", "0.5.5.5") == updates.DECISION_DOWNGRADE


def test_a_real_upgrade_is_an_upgrade() -> None:
    assert _decide("0.5.5.5", "0.5.5.6") == updates.DECISION_UPGRADE
    assert _decide("0.5.5.5", "0.5.5.6+g940c665") == updates.DECISION_UPGRADE


def test_the_installed_digest_is_current_whatever_the_version_says() -> None:
    """The manifest decides: the receipt's digest equal to the track's is current."""

    assert (
        _decide("0.5.5.6+g940c665", "0.5.5.6+g940c665", receipt_sha="e" * 64, offered_sha="e" * 64)
        == updates.DECISION_CURRENT
    )


def test_a_rebuilt_nightly_with_the_same_public_version_is_an_upgrade() -> None:
    """Two nightlies of one X.Y.Z.N differ only by ``+g<sha>`` and digest."""

    assert (
        _decide("0.5.5.6+g940c665", "0.5.5.6+gabcdef0", receipt_sha="e" * 64, offered_sha="f" * 64)
        == updates.DECISION_UPGRADE
    )


def test_same_full_version_does_not_reinstall_on_digest_change() -> None:
    assert (
        _decide("0.5.5.6+g940c665", "0.5.5.6+g940c665", receipt_sha="e" * 64, offered_sha="f" * 64)
        == updates.DECISION_CURRENT
    )


def test_an_unreadable_version_does_not_become_a_refusal() -> None:
    """"Cannot tell" must not turn into "refuse": a machine that stops
    upgrading because it cannot parse its own version goes quiet unnoticed."""

    assert _decide(None, "0.4.1", with_receipt=False) == updates.DECISION_UPGRADE
    assert _decide("not-a-version", "0.4.1") == updates.DECISION_UPGRADE
    assert _decide("0.4.2", "not-a-version") == updates.DECISION_UPGRADE


def test_no_receipt_digest_still_reinstalls_the_same_version() -> None:
    assert _decide("0.4.2", "0.4.2", with_receipt=False) == updates.DECISION_UPGRADE


@pytest.fixture
def channel_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    return _fake_upgrade(monkeypatch, tmp_path)


def test_the_cli_declines_a_rolled_back_track_and_says_so(
    monkeypatch: pytest.MonkeyPatch, channel_home: list[str]
) -> None:
    """A declined downgrade is its own outcome, never "already current"."""

    channel = fake_script_channel(monkeypatch, before="0.4.2", after="0.4.2", offered="0.4.1")
    monkeypatch.setattr(
        _cli_get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 1, "epoch": "ep", "version": "0.4.2"},
    )

    result = _cli_get_services()._perform_upgrade(force=False, restart=False)

    assert result["ok"] is True
    assert result["upgraded"] is False
    assert result["declinedDowngrade"] is True
    assert "refusing to move backwards" in result["reason"]
    assert "--allow-downgrade" in result["reason"]
    assert result["resolvedVersion"] == "0.4.1"
    assert result["installedVersion"] == "0.4.2"
    assert result["restartRequired"] is False
    assert channel.downloads == []
    assert channel.receipts_written == []
    assert not any(event.startswith("shutdown") for event in channel_home)


def test_force_does_not_turn_into_a_downgrade(
    monkeypatch: pytest.MonkeyPatch, channel_home: list[str]
) -> None:
    channel = fake_script_channel(monkeypatch, before="0.4.2", after="0.4.2", offered="0.4.1")

    result = _cli_get_services()._perform_upgrade(force=True, restart=False)

    assert result["declinedDowngrade"] is True
    assert channel.downloads == []


def test_an_operator_who_allows_the_downgrade_still_gets_it(
    monkeypatch: pytest.MonkeyPatch, channel_home: list[str]
) -> None:
    """The control group: without it, a blanket refusal passes this file."""

    channel = fake_script_channel(monkeypatch, before="0.4.2", after="0.4.1")

    result = _cli_get_services()._perform_upgrade(
        force=False, allow_downgrade=True, restart=False
    )

    assert result["upgraded"] is True
    assert result["resolvedVersion"] == "0.4.1"
    assert channel.downloads == [channel_wheel("0.4.1").name]
    assert [entry["installed_version"] for entry in channel.receipts_written] == ["0.4.1"]
    assert result["restartRequired"] is True


def test_the_installed_wheel_is_a_no_op_without_a_download(
    monkeypatch: pytest.MonkeyPatch, channel_home: list[str]
) -> None:
    channel = fake_script_channel(monkeypatch, before="0.4.2", after="0.4.2")
    installed = script_receipt("0.4.2")
    monkeypatch.setattr(
        _cli_get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 1, "epoch": "ep", "version": "0.4.2"},
    )
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track, **_: updates.ChannelWheel(
            track=track, url="https://dl.example.test/x", name=installed.wheel_asset_name,
            sha256=installed.wheel_sha256, version="0.4.2",
        ),
    )

    result = _cli_get_services()._perform_upgrade(force=False, restart=False)

    assert result["upgraded"] is False
    assert "declinedDowngrade" not in result
    assert result["reason"] == "already at the track's wheel"
    assert channel.downloads == []


def test_a_rebuilt_nightly_installs(
    monkeypatch: pytest.MonkeyPatch, channel_home: list[str]
) -> None:
    channel = fake_script_channel(
        monkeypatch, before="0.4.2+g940c665", after="0.4.2+gabcdef0"
    )

    result = _cli_get_services()._perform_upgrade(force=False, restart=False)

    assert result["upgraded"] is True
    assert channel.downloads == [channel_wheel("0.4.2+gabcdef0").name]
