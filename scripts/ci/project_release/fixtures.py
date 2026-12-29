"""Prepare E2E-033 test tools at install time, before the isolated cases run.

The relay belongs to the test controller. The CLI and sidecar come only from
the selected product wheel. Magpie pins match contract/identity/device-tools.md.
"""

import os
from pathlib import Path
import platform
import subprocess
import tempfile

from .catalog import ROOT, digest

VERSION = "0.1.7042"
MAGPIE = {
    "amd64": (113876768, "edc04d793ba001e7559e1a18e44f8f3bdb22e9f795a2b17bc23cdd043d1afd8e"),
    "arm64": (105395586, "521b52a921af043535179706e18e7948761d855a56e2d2bed8c2491a2bc41fbd"),
}
ASSETS = {"arm64": 917189382, "amd64": 917189384}


def _relay(output: Path) -> str:
    subprocess.run(
        ["go", "build", "-mod=readonly", "-trimpath", "-o", str(output), "./cmd/mobe-tailcat-labrelay"],
        cwd=ROOT / "sidecar/mobe-tailcat",
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=300,
    )
    return digest(output)


def _download(arch: str, output: Path, size: int) -> None:
    release = f"https://github.com/yetone/magpie-releases/releases/download/v{VERSION}/magpie-cli-darwin-{arch}"
    asset = f"https://api.github.com/repos/yetone/magpie-releases/releases/assets/{ASSETS[arch]}"
    stalled = 0
    attempts = 5
    for attempt in range(attempts):
        before = output.stat().st_size if output.exists() else 0
        try:
            subprocess.run(
                [
                    "curl", "-q", "--fail", "--silent", "--location", "--http1.1",
                    "--proto", "=https", "--proto-redir", "=https", "--max-filesize", str(size),
                    "--connect-timeout", "15", "--max-time", "170", "--continue-at", "-",
                    "-H", "Accept: application/octet-stream", "-o", str(output), asset if attempt else release,
                ],
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=180,
            )
            return
        except subprocess.CalledProcessError as exc:
            after = output.stat().st_size if output.exists() else 0
            if exc.returncode not in {6, 7, 16, 18, 22, 28, 52, 55, 56, 92} or after < before or after >= size:
                raise
            stalled = stalled + 1 if after == before else 0
            if stalled == 2 or attempt + 1 == attempts:
                raise


def _magpie(output: Path) -> str:
    arch = {"arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    if platform.system() != "Darwin" or not arch:
        raise ValueError("unsupported host")
    size, sha = MAGPIE[arch]
    _download(arch, output, size)
    if output.stat().st_size != size or digest(output) != sha:
        raise ValueError("unverified Magpie CLI")
    return sha


def prepare(work: Path, suite: str) -> None:
    if suite not in {"all", "3180", "3181"}:
        return
    tools = work / "test-tools"
    tools.mkdir(mode=0o700)
    for name, build in (("mobe-tailcat-labrelay", _relay), ("magpie", _magpie)):
        if name == "magpie" and suite == "3181":
            break
        with tempfile.TemporaryDirectory(dir=tools) as tmp:
            candidate = Path(tmp) / name
            try:
                fingerprint = build(candidate)
                candidate.chmod(0o700)
                os.replace(candidate, tools / name)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                print(f"::warning::Unavailable test tool {name} ({type(exc).__name__}). Check dependent cases for BLOCKED.")
                break
            print(f"Prepared test tool {name} sha256={fingerprint}")
