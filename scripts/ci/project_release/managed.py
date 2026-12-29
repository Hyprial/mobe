"""Admission and local configuration for the two private, disposable runners.

The hosted controller chooses a trusted dev revision. Neither dispatch inputs
nor the ticket select a host, command, browser path or private network address.
The runner owner provides a port for A's local listener or B's authorized
service mapping. Both endpoints stay on loopback.
"""

import os
from pathlib import Path
import platform
import re
import subprocess
import sys

from . import source

SYSTEM = {"A": "darwin", "B": "linux"}
SUITES = {"3176", "3181"}
ARCH = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}
BROWSERS = {
    "darwin": ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",),
    "linux": (
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ),
}


def requested() -> bool:
    return os.environ.get("PAIR_MANAGED", "false") == "true"


def check_dispatch() -> None:
    if (
        not requested()
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.environ.get("GITHUB_REPOSITORY") != source.REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/dev"
    ):
        raise ValueError("managed devices require a manual dev run")


def admit() -> None:
    check_dispatch()
    if os.environ.get("MOBE_PRODUCT_MANAGED_PAIR") != "enabled":
        raise ValueError("managed devices have not been enabled")
    if os.environ.get("PRODUCT_SUITE") not in SUITES:
        raise ValueError("choose one desktop module (3176 or 3181)")
    requested_sha = os.environ.get("TARGET_SHA", "")
    if not source.SHA.fullmatch(requested_sha):
        raise ValueError("pin the full green dev commit")
    control = os.environ["GITHUB_SHA"]
    target = source.select_target(control, requested_sha)
    if control != requested_sha:
        source.select_target(control, control)
    source.parse_manifest(os.environ.get("PRODUCT_MANIFEST", ""))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        print(f"sha={requested_sha}", file=out)
        print(f"version={target['version']}+g{requested_sha[:7]}", file=out)


def target(role: str) -> str:
    system = platform.system().lower()
    arch = ARCH.get(platform.machine().lower())
    if (
        system != SYSTEM[role]
        or not arch
        or os.environ.get("RUNNER_OS") != {"A": "macOS", "B": "Linux"}[role]
        or os.environ.get("RUNNER_ARCH") != {"arm64": "ARM64", "amd64": "X64"}[arch]
    ):
        raise ValueError("runner and native platform must agree with the role")
    return f"{system}/{arch}"


def endpoint() -> str:
    port = os.environ.get("MOBE_PRODUCT_LAB_PORT", "")
    if not re.fullmatch("[1-9][0-9]{3,4}", port) or not 1024 <= int(port) <= 65535:
        raise ValueError("missing or invalid local lab port")
    return f"127.0.0.1:{port}"


def configure() -> None:
    check_dispatch()
    if os.environ.get("PAIR_RUNNER") != "self-hosted":
        raise ValueError("managed devices require dedicated runners")
    role = os.environ["PAIR_ROLE"]
    native = target(role)
    address = endpoint()
    browser = next(
        (
            p
            for p in BROWSERS[SYSTEM[role]]
            if Path(p).is_file() and os.access(p, os.X_OK)
        ),
        None,
    )
    if not browser:
        raise ValueError("managed browser not installed")
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as out:
        print(f"MOBE_PRODUCT_LAB_ENDPOINT={address}", file=out)
        print(f"MOBE_BROWSER_EXECUTABLE={browser}", file=out)
    print(f"Managed role {role} requires {native}")


def main() -> int:
    try:
        if sys.argv[1:] == ["admit"]:
            admit()
        elif sys.argv[1:] == ["configure"]:
            configure()
        else:
            raise ValueError("unknown managed device step")
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"::error::Managed pair BLOCKED ({detail})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
