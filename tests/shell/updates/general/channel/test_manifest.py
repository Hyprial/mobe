"""Manifest fetch and platform wheel selection on the script-install channel."""

from __future__ import annotations

import io
from pathlib import Path
import urllib.error
from typing import Any

import pytest

import mobe.core.app.updates as updates

DIGEST = "ab" * 32


def _manifest(*names: str, digest: str = DIGEST) -> str:
    return "".join(f"{digest}  {name}\n" for name in names)


def _opener(body: str, seen: list[tuple[str, float]] | None = None) -> Any:
    def open_url(url: str, timeout: float) -> io.BytesIO:
        if seen is not None:
            seen.append((url, timeout))
        return io.BytesIO(body.encode("utf-8"))

    return open_url


def _failing_opener(error: BaseException) -> Any:
    def open_url(url: str, timeout: float) -> io.BytesIO:
        del url, timeout
        raise error

    return open_url


@pytest.mark.parametrize(
    ("system", "machine", "accepted"),
    (
        ("Darwin", "arm64", "macosx_13_0_arm64"),
        ("Darwin", "x86_64", "macosx_13_0_x86_64"),
        ("Linux", "x86_64", "manylinux_2_17_x86_64.manylinux2014_x86_64"),
        ("Linux", "aarch64", "manylinux_2_28_aarch64"),
        ("Windows", "AMD64", "win_amd64"),
    ),
)
def test_each_supported_platform_selects_only_its_own_wheel(
    system: str, machine: str, accepted: str
) -> None:
    others = [
        "macosx_13_0_arm64",
        "macosx_13_0_x86_64",
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        "manylinux_2_28_aarch64",
        "win_amd64",
    ]
    manifest = _manifest(*(f"mobe-0.5.5.6-cp312-abi3-{tag}.whl" for tag in others))
    selected = updates.select_wheel(manifest, updates.platform_pattern(system, machine))
    assert selected == [(DIGEST, f"mobe-0.5.5.6-cp312-abi3-{accepted}.whl")]


@pytest.mark.parametrize(
    ("system", "machine"),
    (("Linux", "armv7l"), ("Windows", "ARM64"), ("FreeBSD", "x86_64"), ("Darwin", "ppc")),
)
def test_unsupported_platform_is_refused(system: str, machine: str) -> None:
    with pytest.raises(updates.UpdateProbeError, match="unsupported platform"):
        updates.platform_pattern(system, machine)


def test_selection_follows_the_installer_line_rules() -> None:
    linux = updates.platform_pattern("Linux", "x86_64")
    good = "mobe-0.5.5.6+g940c665-cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    assert updates.select_wheel(f"{DIGEST}  {good}\r\n", linux) == [(DIGEST, good)]
    assert updates.select_wheel(f"{DIGEST} *{good}\n", linux) == [(DIGEST, good)]
    assert updates.select_wheel(f"{DIGEST.upper()}  {good}\n", linux) == [(DIGEST, good)]
    for line in (
        f"{DIGEST[:-1]}  {good}",
        f"{DIGEST}g  {good}",
        f"{DIGEST}  {good} extra",
        f"{DIGEST}  ../{good}",
        f"{DIGEST}  {good}.sig",
        f"{DIGEST}  mobe-0.5.5.6-cp311-cp311-manylinux_2_17_x86_64.whl",
        f"{DIGEST}  mobe-latest-py3-none-manylinux_2_17_x86_64.whl",
        f"{DIGEST}  mobe-0.5.5.6-py3-none-manylinux_2_17_x86_64_extra.whl",
    ):
        assert updates.select_wheel(line + "\n", linux) == [], line


def test_resolve_requires_exactly_one_platform_wheel() -> None:
    name = "mobe-0.5.5.6-py3-none-manylinux_2_17_x86_64.whl"
    for body, count in (("", 0), (_manifest(name, name), 2)):
        with pytest.raises(updates.UpdateProbeError, match=f"found {count}"):
            updates.resolve_channel_wheel(
                "stable", opener=_opener(body), system="Linux", machine="x86_64"
            )


def test_resolve_reads_the_track_manifest_and_encodes_the_wheel_url() -> None:
    seen: list[tuple[str, float]] = []
    name = "mobe-0.5.5.6+g940c665-cp312-abi3-manylinux_2_17_x86_64.whl"
    wheel = updates.resolve_channel_wheel(
        "nightly",
        environ={"MOBE_DL_BASE": "http://127.0.0.1:9/mirror/"},
        opener=_opener(_manifest(name), seen),
        system="Linux",
        machine="x86_64",
    )
    assert seen == [("http://127.0.0.1:9/mirror/wheel/nightly/SHA256SUMS", 120.0)]
    assert wheel == updates.ChannelWheel(
        track="nightly",
        url="http://127.0.0.1:9/mirror/wheel/nightly/"
        "mobe-0.5.5.6%2Bg940c665-cp312-abi3-manylinux_2_17_x86_64.whl",
        name=name,
        sha256=DIGEST,
        version="0.5.5.6+g940c665",
    )


def test_channel_base_defaults_and_honours_an_explicit_value() -> None:
    assert updates.channel_base({}) == "https://dl.hyprial.com"
    assert updates.track_url("stable", {}) == "https://dl.hyprial.com/wheel/stable"
    assert updates.channel_base({"MOBE_DL_BASE": ""}) == ""


@pytest.mark.parametrize(
    ("error", "message"),
    (
        (
            urllib.error.HTTPError("u", 404, "missing", {}, None),  # type: ignore[arg-type]
            "SHA256SUMS missing for track stable \\(HTTP 404\\)",
        ),
        (
            urllib.error.HTTPError("u", 503, "busy", {}, None),  # type: ignore[arg-type]
            "SHA256SUMS download failed for track stable \\(HTTP 503\\)",
        ),
        (OSError("connection refused"), "download failed for track stable: connection refused"),
    ),
)
def test_manifest_failures_are_update_probe_errors(error: BaseException, message: str) -> None:
    with pytest.raises(updates.UpdateProbeError, match=message):
        updates.fetch_manifest("stable", opener=_failing_opener(error))


def test_wheel_version_is_cut_like_the_installer() -> None:
    assert updates.wheel_version("mobe-0.5.5.6+g940c665-cp312-abi3-win_amd64.whl") == (
        "0.5.5.6+g940c665"
    )


def test_windows_reads_v2_manifest_first() -> None:
    seen: list[tuple[str, float]] = []
    name = "mobe-0.5.6.4-cp312-abi3-win_amd64.whl"
    wheel = updates.resolve_channel_wheel(
        "stable",
        environ={"MOBE_DL_BASE": "http://127.0.0.1:9/mirror/"},
        opener=_opener(_manifest(name), seen),
        system="Windows",
        machine="AMD64",
    )
    assert seen == [("http://127.0.0.1:9/mirror/wheel/stable/SHA256SUMS.v2", 120.0)]
    assert wheel.name == name
    assert wheel.sha256 == DIGEST
    assert wheel.version == "0.5.6.4"


def test_windows_falls_back_to_sha256sums_on_clean_404() -> None:
    seen: list[str] = []
    name = "mobe-0.5.6.4-cp312-abi3-win_amd64.whl"

    def open_url(url: str, timeout: float) -> io.BytesIO:
        del timeout
        seen.append(url)
        if url.endswith("/SHA256SUMS.v2"):
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)  # type: ignore[arg-type]
        return io.BytesIO(_manifest(name).encode("utf-8"))

    wheel = updates.resolve_channel_wheel(
        "stable",
        environ={"MOBE_DL_BASE": "http://127.0.0.1:9"},
        opener=open_url,
        system="Windows",
        machine="AMD64",
    )
    assert seen == [
        "http://127.0.0.1:9/wheel/stable/SHA256SUMS.v2",
        "http://127.0.0.1:9/wheel/stable/SHA256SUMS",
    ]
    assert wheel.name == name


@pytest.mark.parametrize(
    ("error", "match"),
    (
        (
            urllib.error.HTTPError("u", 503, "busy", {}, None),  # type: ignore[arg-type]
            "SHA256SUMS\\.v2 download failed for track stable \\(HTTP 503\\)",
        ),
        (OSError("connection refused"), "SHA256SUMS\\.v2 download failed for track stable: connection refused"),
    ),
)
def test_windows_does_not_fall_back_on_non_404_or_transport_error(
    error: BaseException, match: str
) -> None:
    seen: list[str] = []

    def open_url(url: str, timeout: float) -> io.BytesIO:
        del timeout
        seen.append(url)
        raise error

    with pytest.raises(updates.UpdateProbeError, match=match):
        updates.fetch_manifest("stable", opener=open_url, names=updates.channel.manifest_names("win_amd64"))
    assert seen == ["https://dl.hyprial.com/wheel/stable/SHA256SUMS.v2"]


@pytest.mark.parametrize(("system", "machine"), (("Linux", "x86_64"), ("Darwin", "arm64")))
def test_non_windows_platforms_only_read_sha256sums(system: str, machine: str) -> None:
    seen: list[str] = []

    def open_url(url: str, timeout: float) -> io.BytesIO:
        del timeout
        seen.append(url)
        raise urllib.error.HTTPError(url, 404, "missing", {}, None)  # type: ignore[arg-type]

    with pytest.raises(updates.UpdateProbeError, match="SHA256SUMS missing for track stable \\(HTTP 404\\)"):
        updates.resolve_channel_wheel("stable", opener=open_url, system=system, machine=machine)
    assert seen == ["https://dl.hyprial.com/wheel/stable/SHA256SUMS"]


def test_windows_frozen_fallback_declines_downgrade_without_installing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mobe.cli.runtime.entry  # noqa: F401
    from mobe.cli.commands.common.services import get_services

    frozen_digest = "426dc22e34038f6384bc1033a99b9919af22a5ee09da260e3507b2c117ae2a0c"
    frozen_name = "mobe-0.5.5.7-cp312-abi3-win_amd64.whl"
    other_name = "mobe-0.5.6.4-cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    frozen_manifest = f"{DIGEST}  {other_name}\n{frozen_digest}  {frozen_name}\n"

    def open_url(url: str, timeout: float) -> io.BytesIO:
        del timeout
        if url.endswith("/SHA256SUMS.v2"):
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)  # type: ignore[arg-type]
        return io.BytesIO(frozen_manifest.encode("utf-8"))

    wheel = updates.resolve_channel_wheel(
        "stable",
        environ={"MOBE_DL_BASE": "http://127.0.0.1:9"},
        opener=open_url,
        system="Windows",
        machine="AMD64",
    )
    assert wheel.version == "0.5.5.7"
    assert wheel.sha256 == frozen_digest

    installed = updates.Installation(
        version="0.5.6.3",
        url="file:///tmp/mobe-0.5.6.3-cp312-abi3-win_amd64.whl",
        archive=True,
        archive_sha256="11" * 32,
    )
    receipt = updates.InstallReceipt(
        path=Path("/tmp/install.json"),
        track="stable",
        installed_version="0.5.6.3",
        wheel_asset_name="mobe-0.5.6.3-cp312-abi3-win_amd64.whl",
        wheel_sha256="11" * 32,
        record={},
    )
    assert updates.channel_decision(installed, receipt, wheel) == updates.DECISION_DOWNGRADE

    monkeypatch.setattr(updates, "read_installation", lambda dist_name="mobe": installed)
    monkeypatch.setattr(updates, "read_install_receipt", lambda environ=None: receipt)
    monkeypatch.setattr(updates, "locate_uv", lambda environ=None: "uv")
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track, **_kw: updates.channel.resolve_channel_wheel(
            track,
            environ={"MOBE_DL_BASE": "http://127.0.0.1:9"},
            opener=open_url,
            system="Windows",
            machine="AMD64",
        ),
    )
    monkeypatch.setattr(
        updates,
        "download_wheel",
        lambda *_a, **_kw: pytest.fail("frozen older wheel must not be downloaded"),
    )
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)

    result = get_services()._perform_upgrade(force=False)
    assert result["ok"] is True
    assert result["upgraded"] is False
    assert result["declinedDowngrade"] is True
    assert result["resolvedVersion"] == "0.5.5.7"
