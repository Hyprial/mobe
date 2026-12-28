"""Check the shared three-session prerequisites with the exact installed wheel.

Only the owned loopback issuer and relay are used. E2E-033 owns daemon startup,
directory convergence and teardown. This diagnostic never returns a team verdict.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
RELAY = "mobe-tailcat-labrelay"


def complete(data: dict) -> bool:
    if data.get("scenario") != "E2E-033-invitation" or data.get("result") != "PASS":
        return False
    steps = data.get("steps")
    if (
        not isinstance(steps, list)
        or len(steps) != 2
        or any(not isinstance(s, dict) or s.get("status") != "PASS" for s in steps)
    ):
        return False
    login, org = steps
    ok = dict.fromkeys("abc", True)
    return (
        login.get("step") == "login"
        and login.get("distinctUsersAndDevices") is True
        and org.get("step") == "01-org-and-device-keys"
        and org.get("joinStepCounts") == {"b": 4, "c": 4}
        and org.get("directoryMatchesCommittedDevices") == ok
        and org.get("committedRoleSubjects") == ok
        and data.get("teardown")
        == {
            "unconfirmedDaemonRoles": [],
            "labrelayReady": True,
            "labrelayExitCode": 0,
            "shutdownUnconfirmed": False,
            "rootRetained": False,
        }
    )


def relay(work: Path, temp: Path, env: dict) -> Path:
    for base in (work / "test-tools", work / "tools/bin"):
        tool = base / RELAY
        if tool.is_file() and not tool.is_symlink() and os.access(tool, os.X_OK):
            return tool
    tool = temp / RELAY
    subprocess.run(
        [
            "go",
            "build",
            "-mod=readonly",
            "-trimpath",
            "-o",
            str(tool),
            "./cmd/" + RELAY,
        ],
        cwd=ROOT / "sidecar/mobe-tailcat",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=300,
        check=True,
    )
    return tool


def probe(work: Path) -> str:
    """Run in an empty HOME, keep raw state outside the artifact and erase it."""
    binary = ROOT / ".venv/bin"
    if not (binary / "mobe").is_file() or not (binary / "python").is_file():
        return "BLOCKED"
    try:
        with tempfile.TemporaryDirectory(prefix="check-users-") as tmp:
            temp = Path(tmp)
            env = {
                k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG") if k in os.environ
            }
            env.update(
                HOME=tmp,
                MOBE_BIN=str(binary / "mobe"),
                MOBE_DAEMON_AUTOSTART="0",
                MOBE_SERVICE_AUTOINSTALL="0",
                MOBE_NETWORK_ISOLATED="1",
                CI="true",
                MOBE_E2E_ARTIFACTS=str(temp / "evidence"),
                MOBE_E2E_SIGNIN_STAND_IN="1",
            )
            env["MOBE_TAILCAT_LABRELAY"] = str(relay(work, temp, env))
            run = subprocess.run(
                [str(binary / "python"), "-I", str(Path(__file__).resolve())],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=720,
            )
            artifacts = list((temp / "evidence").glob("*/e2e-033-evidence.json"))
            if len(artifacts) != 1 or artifacts[0].is_symlink():
                return "BLOCKED"
            data = json.loads(artifacts[0].read_text())
            if isinstance(data, dict):
                if run.returncode == 0 and complete(data):
                    return "PASS"
                if run.returncode == 1 and data.get("result") == "FAIL":
                    return "FAIL"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "BLOCKED"
    return "BLOCKED"


def invitation() -> int:
    """Entry point for the isolated wheel interpreter only."""
    import mobe

    if (
        os.environ.get("MOBE_NETWORK_ISOLATED") != "1"
        or os.environ.get("MOBE_E2E_SIGNIN_STAND_IN") != "1"
    ):
        return 3
    package = Path(mobe.__file__).resolve().parent
    if not package.is_relative_to(Path(sys.prefix).resolve()):
        return 3
    e2e = Path.cwd() / "contract/e2e"
    home = Path(os.environ["HOME"])
    signin = runpy.run_path(str(e2e / "run-with-signin-stand-in.py"))
    from _signin_stand_in import Account

    issuer = signin["Issuer"]()
    third = Account(
        str(uuid4()),
        "tester-3@example.com",
        secrets.token_urlsafe(24),
        "standin-" + secrets.token_hex(4),
    )
    issuer.accounts = (*issuer.accounts, third)
    signin["Registry"](issuer)
    signin["Mailboxes"](issuer)
    ca, certificate, key = signin["write_certificates"](home)
    with signin["Server"](issuer, certificate, key):
        accounts = home / "accounts.json"
        signin["write_accounts"](accounts, issuer)
        os.environ.update(
            MOBE_E2E_ISSUER=issuer.origin,
            MOBE_E2E_CA_FILE=str(ca),
            MOBE_E2E_ACCOUNTS_FILE=str(accounts),
            MOBE_TAILCAT_BINARY=str(package / "_bin/mobe-tailcat"),
        )
        grant = runpy.run_path(str(e2e / "run-service-grant.py"))
        return grant["main"](["--invitation-only"])


if __name__ == "__main__":
    raise SystemExit(invitation())
