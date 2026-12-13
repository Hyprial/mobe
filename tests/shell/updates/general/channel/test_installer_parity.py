"""Upgrades select the wheel exactly as the shipped install.sh and install.ps1 do.

The installer rules are read from the scripts' own bytes, so a later change to
either installer that the upgrade path does not follow turns this file red.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

import mobe.core.app.updates as updates

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "install.sh").is_file())
DIGEST = "0123456789abcdef" * 4
TAGS = (
    "macosx_13_0_arm64",
    "macosx_13_0_x86_64",
    "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "win_amd64",
)
POSIX_PLATFORMS = (("Darwin", "arm64"), ("Darwin", "x86_64"), ("Linux", "x86_64"), ("Linux", "aarch64"))


def _lines(tag: str) -> list[str]:
    good = f"mobe-0.5.5.6+g940c665-cp312-abi3-{tag}.whl"
    return [
        f"{DIGEST}  {good}",
        f"{DIGEST.upper()} *mobe-0.5.5.7-py3-none-{tag}.whl\r",
        f"{DIGEST[:-1]}  {good}",
        f"{DIGEST}x  {good}",
        f"{DIGEST}  {good} trailing",
        f"{DIGEST}  ../{good}",
        f"{DIGEST}  {good}.asc",
        f"{DIGEST}  mobe-0.5.5.6-cp311-cp311-{tag}.whl",
        f"{DIGEST}  mobe-v0.5.5.6-py3-none-{tag}.whl",
        f"{DIGEST}  other-0.5.5.6-py3-none-{tag}.whl",
        f"{DIGEST}  mobe-0.5.5.6-py3-none-{tag}_x.whl",
        f"{DIGEST}\tmobe-0.5.5.8-py3-none-{tag}.whl",
        "",
    ]


def _manifests() -> list[str]:
    every = [line for tag in TAGS for line in _lines(tag)]
    return [
        "\n".join(every) + "\n",
        "\r\n".join(line.removesuffix("\r") for line in every),
        "\n".join(f"{DIGEST}  mobe-0.5.5.6-py3-none-{tag}.whl" for tag in TAGS),
        "",
    ]


def _install_sh() -> str:
    return (ROOT / "install.sh").read_text(encoding="utf-8")


def _awk_program() -> str:
    found = re.search(r"awk -v platform=\"\$platform\" '(.*?)' \"\$tmp/SHA256SUMS\"", _install_sh(), re.S)
    assert found is not None, "install.sh no longer selects with the awk program this test reads"
    return found.group(1)


def _ps1_pattern() -> str:
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    found = re.findall(r"\$line -cmatch '([^']+)'", text)
    assert len(found) == 1, found
    return found[0]


@pytest.mark.parametrize(("system", "machine"), POSIX_PLATFORMS)
def test_platform_patterns_are_the_install_sh_patterns(system: str, machine: str) -> None:
    found = re.search(
        rf"{system}:{machine}(?:\|[A-Za-z]+:[A-Za-z0-9_]+)*\) platform=\"([^\"]+)\"", _install_sh()
    )
    assert found is not None
    assert updates.platform_pattern(system, machine) == found.group(1).replace("${arch}", machine)


@pytest.mark.skipif(shutil.which("awk") is None, reason="install.sh needs awk; this host has none")
@pytest.mark.parametrize(("system", "machine"), POSIX_PLATFORMS)
@pytest.mark.parametrize("manifest_index", range(len(_manifests())))
def test_selection_matches_the_install_sh_awk_program(
    tmp_path: Path, system: str, machine: str, manifest_index: int
) -> None:
    manifest = _manifests()[manifest_index]
    sums = tmp_path / "SHA256SUMS"
    sums.write_bytes(manifest.encode("utf-8"))
    pattern = updates.platform_pattern(system, machine)
    completed = subprocess.run(
        ["awk", "-v", f"platform={pattern}", _awk_program(), str(sums)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    installer = [tuple(line.split(" ", 1)) for line in completed.stdout.splitlines()]
    assert updates.select_wheel(manifest, pattern) == installer


@pytest.mark.parametrize("manifest_index", range(len(_manifests())))
def test_windows_selection_matches_the_install_ps1_rule(manifest_index: int) -> None:
    """Get-Content drops the line ending; -cmatch is a case-sensitive .NET regex."""

    manifest = _manifests()[manifest_index]
    rule = re.compile(_ps1_pattern())
    installer = []
    for line in manifest.replace("\r\n", "\n").split("\n"):
        matched = rule.search(line.removesuffix("\r"))
        if matched:
            installer.append((matched.group(1).lower(), matched.group(2)))
    selected = updates.select_wheel(manifest, updates.platform_pattern("Windows", "AMD64"))
    assert selected == installer


def test_the_fixtures_exercise_both_accepting_and_rejecting_lines() -> None:
    pattern = updates.platform_pattern("Linux", "x86_64")
    selected = updates.select_wheel(_manifests()[0], pattern)
    assert [name for _digest, name in selected] == [
        "mobe-0.5.5.6+g940c665-cp312-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "mobe-0.5.5.7-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "mobe-0.5.5.8-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    ]
    assert len(_lines("x")) > len(selected)


def test_posix_and_powershell_receipt_schemas_include_tool_dir() -> None:
    """Compare source schemas only; this is not a Windows execution result."""

    posix = re.search(r"printf '(\{\"schema\":1,.*?\})\\n'", _install_sh(), re.S)
    assert posix is not None
    posix_fields = set(re.findall(r'"([a-z0-9_]+)":', posix.group(1)))
    posix_fields -= {"schema", "install"}
    powershell = re.search(
        r"\$receipt = @\{ schema = 1; install = @\{(.*?)\n    \} \}",
        (ROOT / "install.ps1").read_text(encoding="utf-8"),
        re.S,
    )
    assert powershell is not None
    powershell_fields = set(re.findall(r"\b([a-z][a-z0-9_]*)\s*=", powershell.group(1)))
    assert "tool_dir" in posix_fields
    assert powershell_fields == posix_fields
