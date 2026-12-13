"""Manifest fetch and platform wheel selection on the script-install channel."""

from __future__ import annotations

import io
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
