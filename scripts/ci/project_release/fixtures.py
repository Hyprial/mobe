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


def _relay(output: Path) -> str:
    subprocess.run(
        ["go", "build", "-mod=readonly", "-trimpath", "-o", str(output), "./cmd/mobe-tailcat-labrelay"],
        cwd=ROOT / "sidecar/mobe-tailcat",
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=300,
    )
    return digest(output)


def _magpie(output: Path) -> str:
    arch = {"arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    if platform.system() != "Darwin" or not arch:
        raise ValueError("unsupported host")
    size, sha = MAGPIE[arch]
    url = f"https://github.com/yetone/magpie-releases/releases/download/v{VERSION}/magpie-cli-darwin-{arch}"
    subprocess.run(
        [
            "curl", "-q", "--fail", "--silent", "--location", "--http1.1",
            "--proto", "=https", "--proto-redir", "=https", "--max-filesize", str(size),
            "--retry", "2", "--retry-all-errors", "--retry-max-time", "190",
            "--connect-timeout", "15", "--max-time", "180",
            "-o", str(output), url,
        ],
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=390,
    )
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
