"""Wheel download verification and the current / upgrade / downgrade decision."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

import pytest

import mobe.core.app.updates as updates
import mobe.core.app.updates.channel as channel_module
from tests.support.upgrade_channel import script_installation, script_receipt

BODY = b"wheel bytes"


def _wheel(*, sha256: str, version: str = "0.5.5.7") -> updates.ChannelWheel:
    name = f"mobe-{version}-py3-none-manylinux_2_17_x86_64.whl"
    return updates.ChannelWheel(
        track="stable", url=f"http://127.0.0.1:9/wheel/stable/{name}", name=name,
        sha256=sha256, version=version,
    )


def _opener(body: bytes) -> Any:
    def open_url(url: str, timeout: float) -> io.BytesIO:
        assert timeout == channel_module.WHEEL_TIMEOUT
        return io.BytesIO(body)

    return open_url


def test_a_verified_download_is_kept(tmp_path: Path) -> None:
    wheel = _wheel(sha256=hashlib.sha256(BODY).hexdigest())
    path = updates.download_wheel(wheel, tmp_path, opener=_opener(BODY))
    assert path == tmp_path / wheel.name
    assert path.read_bytes() == BODY


def test_a_digest_mismatch_deletes_the_file_and_installs_nothing(tmp_path: Path) -> None:
    wheel = _wheel(sha256="0" * 64)
    with pytest.raises(updates.UpdateProbeError, match="SHA-256 mismatch.*nothing installed"):
        updates.download_wheel(wheel, tmp_path, opener=_opener(BODY))
    assert list(tmp_path.iterdir()) == []


def test_a_transport_failure_is_an_update_probe_error(tmp_path: Path) -> None:
    def refuse(url: str, timeout: float) -> io.BytesIO:
        raise OSError("reset by peer")

    with pytest.raises(updates.UpdateProbeError, match="wheel download failed.*reset by peer"):
        updates.download_wheel(_wheel(sha256="0" * 64), tmp_path, opener=refuse)


def test_the_same_digest_as_the_receipt_is_current() -> None:
    receipt = script_receipt("0.5.5.6", sha256="c" * 64)
    decision = updates.channel_decision(
        script_installation("0.5.5.6"), receipt, _wheel(sha256="c" * 64, version="0.5.5.6")
    )
    assert decision == updates.DECISION_CURRENT


def test_a_higher_public_version_is_an_upgrade() -> None:
    decision = updates.channel_decision(
        script_installation("0.5.5.6"),
        script_receipt("0.5.5.6", sha256="c" * 64),
        _wheel(sha256="d" * 64, version="0.5.5.7"),
    )
    assert decision == updates.DECISION_UPGRADE


def test_the_same_public_version_with_a_new_digest_is_an_upgrade() -> None:
    """A nightly rebuild keeps X.Y.Z.N and changes only ``+g<sha>``: the manifest decides."""

    decision = updates.channel_decision(
        script_installation("0.5.5.6+g940c665"),
        script_receipt("0.5.5.6+g940c665", sha256="c" * 64),
        _wheel(sha256="d" * 64, version="0.5.5.6+g1234567"),
    )
    assert decision == updates.DECISION_UPGRADE


def test_a_lower_public_version_is_a_downgrade() -> None:
    """Switching nightly to stable must not move backwards by itself."""

    decision = updates.channel_decision(
        script_installation("0.5.5.6+g940c665"),
        script_receipt("0.5.5.6+g940c665", track="stable", sha256="c" * 64),
        _wheel(sha256="d" * 64, version="0.5.5.5"),
    )
    assert decision == updates.DECISION_DOWNGRADE


def test_an_unreadable_installed_version_is_never_a_downgrade() -> None:
    decision = updates.channel_decision(
        updates.Installation(version=None, url=None),
        None,
        _wheel(sha256="d" * 64, version="0.5.5.5"),
    )
    assert decision == updates.DECISION_UPGRADE
