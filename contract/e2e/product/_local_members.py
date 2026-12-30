"""Isolated E2E-033 participants for product checks.

Use the installed wheel and the repository's loopback relay. A prepared
product package directory can carry test-tools/mobe-tailcat-labrelay;
otherwise build the test relay using the checkout's Go module. No real
sign-in service, credentials, existing home or user daemon is involved.
"""
from __future__ import annotations

import json
import os
import runpy
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from uuid import uuid4

import mobe

E2E = Path(__file__).resolve().parents[1]
ROOT = E2E.parents[1]
sys.path.insert(0, str(E2E))
grant = runpy.run_path(str(E2E / "run-service-grant.py"))
signin = runpy.run_path(str(E2E / "run-with-signin-stand-in.py"))

from _service_grant_scenario import ORG, TAILCAT, Scenario  # noqa: E402
from _signin_stand_in import Account  # noqa: E402


class Unavailable(RuntimeError):
    """A prerequisite is missing. Do not turn it into a failing product assertion."""


def test_tool(name: str) -> Path:
    return Path(os.environ["MOBE_PRODUCT_PACKAGES"]) / "test-tools" / name


def relay_binary(directory: Path) -> Path:
    relay = test_tool("mobe-tailcat-labrelay")
    if relay.is_file() and os.access(relay, os.X_OK):
        return relay
    output = directory / "mobe-tailcat-labrelay"
    try:
        result = subprocess.run(
            ["go", "build", "-mod=readonly", "-trimpath", "-o", str(output), "./cmd/mobe-tailcat-labrelay"],
            env={**os.environ, "GOPROXY": "off", "GOTOOLCHAIN": "local"},
            cwd=ROOT / "sidecar" / "mobe-tailcat", stdin=subprocess.DEVNULL, capture_output=True, timeout=150,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("local relay build unavailable") from exc
    if result.returncode:
        raise Unavailable("prebuild labrelay or provision the offline Go cache")
    return output


@contextmanager
def members(*, magpie: str | None = None, scenario_type: type[Scenario] = Scenario):
    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1" or not grant["supports_unix_bridge"]():
        raise Unavailable("isolated product runner required")
    executable = ROOT / ".venv/bin/mobe"
    if Path(os.environ["MOBE_BIN"]).resolve() != executable.resolve():
        raise Unavailable("installation does not match the product runner")
    binary = Path(mobe.__file__).parent / "_bin/mobe-tailcat"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise Unavailable("installed sidecar unavailable")
    with tempfile.TemporaryDirectory(prefix="case-", dir=grant["short_temp_root"]()) as tmp:
        directory = Path(tmp)
        relay_path = relay_binary(directory)
        issuer = signin["Issuer"]()
        third = Account(str(uuid4()), "tester-3@example.com", secrets.token_urlsafe(24), "standin-" + secrets.token_hex(4))
        issuer.accounts = (*issuer.accounts, third)
        signin["Registry"](issuer)
        signin["Mailboxes"](issuer)
        ca, cert, key = signin["write_certificates"](directory)
        with signin["Server"](issuer, cert, key, None):
            path = directory / "accounts.json"
            signin["write_accounts"](path, issuer)
            account_env = {
                "MOBE_E2E_ISSUER": issuer.origin,
                "MOBE_E2E_CA_FILE": str(ca),
                "MOBE_E2E_ACCOUNTS_FILE": str(path),
            }
            accounts = grant["load_verified_invite_accounts"](account_env)
            accounts.require_reachable()
            relay, address = grant["_start_relay"](str(relay_path))
            try:
                if address.get("host") != "127.0.0.1":
                    raise Unavailable("expected the owned loopback relay")
                root = Path(tempfile.mkdtemp(prefix="mobe-033-", dir=grant["short_temp_root"]()))
                closed = False
                try:
                    scenario = scenario_type(root, executable, str(binary), address, accounts.profile, magpie)
                    try:
                        scenario.login(accounts)
                        scenario.phase_org()
                        if not scenario.space_id or scenario.space_id != ORG.removeprefix("group-"):
                            raise Unavailable("fixture membership incomplete")
                        yield scenario
                    finally:
                        failed = scenario.close()
                        if failed:
                            raise RuntimeError("owned daemon shutdown unverified")
                        closed = True
                finally:
                    if closed:
                        shutil.rmtree(root)
            finally:
                try:
                    TAILCAT["_stop_labrelay"](relay)
                finally:
                    for stream in (relay.stdin, relay.stdout, relay.stderr):
                        if stream:
                            stream.close()
                if relay.returncode:
                    raise RuntimeError("owned relay shutdown unverified")


if __name__ == "__main__":
    output = sys.stdout
    with redirect_stdout(sys.stderr), members() as lab:
        fixture = {
            "root": str(lab.a.root),
            "org": ORG,
            "peers": [lab.devices[role].owner.removeprefix("user:") for role in ("b", "c")],
            "peerRoots": [str(lab.daemons[role].root) for role in ("b", "c")],
        }
        print(json.dumps(fixture), file=output, flush=True)
        sys.stdin.buffer.read(1)
