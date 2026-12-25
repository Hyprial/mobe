#!/usr/bin/env python3
"""Run one command against the sign-in stand-in: ``run-with-signin-stand-in.py [--log FILE] -- <command…>``.

The command gets ``MOBE_E2E_ISSUER``, ``MOBE_E2E_CA_FILE``, ``MOBE_E2E_ACCOUNTS_FILE`` and
``MOBE_E2E_SIGNIN_STAND_IN=1``. The CA, the server certificate and two accounts with random passwords are made for this
command alone and deleted when it ends, together with the service. The exit status is the command's.

The stand-in is described in ``_signin_stand_in``. A pass against it does not show that the real sign-in service works.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

from _signin_stand_in import Issuer, Server, write_certificates
from _signin_stand_in_orgs import Mailboxes, Registry


def stand_in() -> Issuer:
    issuer = Issuer()
    Registry(issuer)
    Mailboxes(issuer)
    return issuer


def write_accounts(path: Path, issuer: Issuer) -> None:
    path.touch(mode=0o600)
    path.write_text(json.dumps({"origin": issuer.origin, "accounts": [
        {"email": account.email, "password": account.password, "username": account.username}
        for account in issuer.accounts
    ]}), encoding="utf-8")


def run(command: list[str], log: Any) -> int:
    with tempfile.TemporaryDirectory(prefix="signin-stand-in-") as temp:
        folder = Path(temp)
        ca, certificate, key = write_certificates(folder)
        issuer = stand_in()
        with Server(issuer, certificate, key, log):
            accounts = folder / "accounts.json"
            write_accounts(accounts, issuer)
            env = {**os.environ, "MOBE_E2E_ISSUER": issuer.origin, "MOBE_E2E_CA_FILE": str(ca),
                   "MOBE_E2E_ACCOUNTS_FILE": str(accounts), "MOBE_E2E_SIGNIN_STAND_IN": "1"}
            child: list[subprocess.Popen] = []

            def forward(signum: int, _frame: Any) -> None:
                if not child:
                    raise SystemExit(128 + signum)
                child[0].send_signal(signum)

            previous = {name: signal.signal(name, forward) for name in (signal.SIGTERM, signal.SIGINT)}
            try:
                child.append(subprocess.Popen(command, env=env))
                status = child[0].wait()
            finally:
                for name, handler in previous.items():
                    signal.signal(name, handler)
    return status if status >= 0 else 128 - status


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Run a command against the sign-in stand-in.")
    parser.add_argument("--log", help="append the request log to this file instead of standard error")
    parser.add_argument("command", nargs="+")
    options = parser.parse_args(argv)
    if not options.log:
        return run(options.command, sys.stderr)
    with open(options.log, "a", encoding="utf-8") as log:
        return run(options.command, log)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
