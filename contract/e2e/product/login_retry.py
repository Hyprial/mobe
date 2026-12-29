"""#3176. Exercise the installed client against a private, disposable sign-in service.

A closed window and a rejected device request are separate attempts. For
recovery the old window approves another account after a new request starts.
Only the second account may receive a token. Interrupt its exchange before
the issuer consumes the grant, then reconnect without restarting sign-in.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4


CHECKS = ("action", "outcome", "recovery")
MODES = {"F02.03": ("recover",), "F02.06": ("deny", "close")}
ROOT = Path(__file__).resolve().parents[3]


def verdict(mode, proof, issuer):
    def verified(*fields):
        return all(proof.get(field) is True for field in fields)

    action = verified("opened", "exit", "retired")
    recovery = verified("renewed") and issuer["attempts"] == 2
    if mode in {"deny", "close"}:
        recovery = recovery and verified("welcomeRetry")
    if mode == "deny":
        action = action and issuer["denied"]
    if mode == "recover":
        action = action and verified("offlinePending") and issuer["interrupted"]
        recovery = recovery and verified("staleIgnored") and issuer["lateApproval"] and issuer["pendingAfterLate"]
    outcome = not proof.get("landingTimeout") and verified("assistant", "identity") and issuer["grants"] == ["current"]
    if mode == "recover":
        outcome = outcome and issuer["resumed"]
    return {
        key: "PASS" if passed is True else "FAIL"
        for key, passed in (("action", action), ("outcome", outcome), ("recovery", recovery))
    }


def combine(rows, modes):
    return {
        check: next(status for status in ("FAIL", "BLOCKED", "PASS")
                    if any(rows[mode][check] == status for mode in modes))
        for check in CHECKS
    }


def exercise(mode):
    from mobe.core.app.configuration.network_profile import NetworkProfile, write_profile

    sys.path.insert(0, str(ROOT / "contract/e2e"))
    from _runner_shared.artifacts import short_temp_root
    from _signin_stand_in import CLIENT_ID, Server, write_certificates
    from _signin_stand_in_orgs import Mailboxes, Registry
    from _login_issuer import LoginIssuer, VerificationPage

    issuer = LoginIssuer(mode)
    Registry(issuer)
    Mailboxes(issuer)
    with tempfile.TemporaryDirectory(dir=short_temp_root(), prefix="sign-") as folder:
        root = Path(folder)
        ca, cert, key = write_certificates(root)
        server = Server(issuer, cert, key)
        server.RequestHandlerClass = VerificationPage
        with server:
            profile = NetworkProfile(org="e2e-retry", client_id=CLIENT_ID, issuer=issuer.origin)
            write_profile(profile, mobe_home=root / "home")
            (root / "home/node-id").write_text("d." + uuid4().hex + "\n", encoding="utf-8")
            request = {
                "root": folder, "mode": mode, "issuer": issuer.origin, "ca": str(ca),
                "username": issuer.accounts[1].username,
            }
            env = {key: os.environ[key] for key in ("PATH", "MOBE_BIN", "MOBE_BROWSER_EXECUTABLE", "LANG")
                   if key in os.environ}
            env.update(HOME=folder, TMPDIR=folder, CI="true")
            child = subprocess.run(
                ["node", "gui/tests/acceptance/product/login-retry.mjs"],
                cwd=ROOT, input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                env=env, check=True, timeout=290,
            )
            proof = json.loads(child.stdout)
            if not isinstance(proof, dict) or proof.get("ready") is not True:
                raise RuntimeError("browser prerequisites")
            if proof.get("landingTimeout"):
                flags = ("authenticated", "expectedOwner", "expectedUsername", "deviceReady", "initialized",
                         "chatPage", "assistantCard", "loginReturn")
                print("assistant timeout", {key: proof.get(key) is True for key in flags})
            return verdict(mode, proof, issuer.witness)


def run_cases(cases):
    results = {}
    for code, checks in cases.items():
        if tuple(checks) != CHECKS:
            raise ValueError("unexpected assertion list")
        rows = {}
        for mode in MODES[code]:
            try:
                rows[mode] = exercise(mode)
            except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                print(code, mode, type(error).__name__)
                rows[mode] = dict.fromkeys(CHECKS, "BLOCKED")
            print(code, mode, rows[mode])
        results[code] = combine(rows, MODES[code])
    return results


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    response = {key: job[key] for key in ("token", "sha", "batch")}
    response["results"] = run_cases(job["cases"])
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(response, stream)


if __name__ == "__main__":
    main()
