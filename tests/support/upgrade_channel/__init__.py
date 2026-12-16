"""Fakes for a script install and its wheel update channel.

The upgrade path reads the installation, the installer receipt, uv and the
track manifest through ``mobe.core.app.updates``; these helpers replace exactly
those reads so CLI tests reach the install/restart logic without network or uv.
"""

from __future__ import annotations

import sys
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

import mobe.core.app.updates as updates
import mobe.core.app.updates.installation as installation_module
from mobe.kernel import file_modes_are_significant

WHEEL_PLATFORM = "cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64"


def wheel_name(version: str) -> str:
    return f"mobe-{version}-{WHEEL_PLATFORM}.whl"


def script_installation(version: str) -> updates.Installation:
    return updates.Installation(
        version=version,
        url=f"file:///tmp/mobe-install.test/{wheel_name(version)}",
        archive=True,
    )


def script_receipt(
    version: str, *, track: str = "nightly", sha256: str | None = None
) -> updates.InstallReceipt:
    digest = sha256 or (version.encode().hex() * 64)[:64]
    return updates.InstallReceipt(
        path=Path("/nonexistent/install.json"),
        track=track,
        wheel_asset_name=wheel_name(version),
        wheel_sha256=digest,
        installed_version=version,
        record={"schema": 1, "install": {"track": track, "method": "wheel"}},
    )


def channel_wheel(version: str, *, track: str = "nightly") -> updates.ChannelWheel:
    name = wheel_name(version)
    return updates.ChannelWheel(
        track=track,
        url=f"https://dl.example.test/wheel/{track}/{name}",
        name=name,
        sha256=(version.encode().hex() * 64)[:64][::-1],
        version=version,
    )


def stub_tool_activation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip directory exchange for fake uv runners that produce no tool."""
    monkeypatch.setattr(updates.staging, "activate", lambda *_: nullcontext())


def fake_uv_tool_install(monkeypatch: pytest.MonkeyPatch, tool_dir: Path) -> Path:
    """Place a test interpreter under uv's tool directory and align the process prefix."""
    stub_tool_activation(monkeypatch)
    prefix = tool_dir / "mobe"
    interpreter = prefix / ("bin/python" if file_modes_are_significant() else "Scripts/python.exe")
    interpreter.parent.mkdir(parents=True)
    interpreter.touch(mode=0o755)
    monkeypatch.setenv("UV_TOOL_DIR", str(tool_dir))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    return interpreter


def pin_install_kind(
    monkeypatch: pytest.MonkeyPatch, kind: str = updates.INSTALL_KIND_SCRIPT
) -> None:
    """Answer ``kind`` wherever the upgrade code asks which install this is."""

    monkeypatch.setattr(updates, "current_install_kind", lambda environ=None: kind)
    monkeypatch.setattr(installation_module, "current_install_kind", lambda environ=None: kind)


@dataclass
class FakeChannel:
    before: str
    after: str
    track: str
    installations: list[updates.Installation]
    receipts_written: list[dict[str, Any]] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)


def fake_script_channel(
    monkeypatch: pytest.MonkeyPatch,
    *,
    before: str = "0.4.0.dev1",
    after: str = "0.4.0.dev2",
    track: str = "nightly",
    offered: str | None = None,
) -> FakeChannel:
    """A script install at ``before`` whose track offers ``offered`` (default ``after``).

    ``read_installation`` answers ``before`` until the fake install ran, then
    ``after``; the receipt follows the same switch.
    """

    channel = FakeChannel(
        before=before,
        after=after,
        track=track,
        installations=[script_installation(before), script_installation(after)],
    )
    state = {"installed": False}

    def read_installation(dist_name: str = "mobe") -> updates.Installation:
        return channel.installations[1 if state["installed"] else 0]

    def read_install_receipt(environ: Any = None) -> updates.InstallReceipt:
        return script_receipt(after if channel.receipts_written else before, track=track)

    def download_wheel(wheel: updates.ChannelWheel, directory: Path, **_: Any) -> Path:
        target = Path(directory) / wheel.name
        target.write_bytes(b"wheel")
        channel.downloads.append(wheel.name)
        state["installed"] = True
        return target

    def write_install_receipt(**kwargs: Any) -> Path:
        channel.receipts_written.append(kwargs)
        return Path("/nonexistent/install.json")

    monkeypatch.setattr(updates, "read_installation", read_installation)
    monkeypatch.setattr(updates, "read_install_receipt", read_install_receipt)
    pin_install_kind(monkeypatch)
    monkeypatch.setattr(updates, "locate_uv", lambda environ=None: "uv")
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track_name, **_: channel_wheel(offered or after, track=track_name),
    )
    monkeypatch.setattr(updates, "download_wheel", download_wheel)
    monkeypatch.setattr(updates, "write_install_receipt", write_install_receipt)
    return channel
