"""F02.04 verifies local organization reads after sign-in, with no remote discovery in isolation."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _login_issuer import LoginIssuer, VerificationPage
from _signin_stand_in import CLIENT_ID, Reject, Server, write_certificates
from _signin_stand_in_orgs import Mailboxes, Registry


ROOT = Path(__file__).resolve().parents[4]
CHECKS = ("action", "outcome", "recovery")


class HomeIssuer(LoginIssuer):
    def __init__(self):
        super().__init__("home")
        self.witness["expired"] = False

    def device_code(self, request):
        status, result = super().device_code(request)
        if self.witness["attempts"] == 3:
            self.devices[result["device_code"]]["attempt"] = 2
        return status, result

    def device_approve(self, request):
        entry = self.pending_device(request.fields("userCode")[0])
        result = super().device_approve(request)
        if self.witness["attempts"] == 2 and entry["attempt"] == 2:
            entry["expires"] = self.clock() - 1
        return result

    def token(self, request):
        try:
            return super().token(request)
        except Reject as error:
            if error.body == {"error": "expired_token"} and self.witness["attempts"] == 2:
                self.witness["expired"] = True
            raise


def verdict(proof, issuer):
    """An isolated local read cannot prove remote default discovery. Preserve any observed failure."""
    def merge(*values):
        if any(value is False for value in values):
            return "FAIL"
        return "PASS" if all(value is True for value in values) else "BLOCKED"

    known, fresh = proof.get("known", {}), proof.get("fresh", {})
    exchange = issuer["attempts"] == 3 and issuer["grants"] == ["old", "current"] and issuer["expired"]
    remote_discovery = None
    return {
        "action": merge(known.get("outage"), fresh.get("outage")),
        "outcome": merge(known.get("assistant"), fresh.get("assistant"),
                         known.get("restored"), fresh.get("restored"), remote_discovery),
        "recovery": merge(fresh.get("renewed"), exchange if fresh.get("renewed") is not None else None,
                          fresh.get("assistant"), fresh.get("restored")),
    }


def exercise():
    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise RuntimeError("isolated product runner required")
    from mobe.core.app.configuration.network_profile import NetworkProfile, write_profile
    from _runner_shared.artifacts import short_temp_root

    issuer = HomeIssuer()
    Registry(issuer)
    Mailboxes(issuer)
    with tempfile.TemporaryDirectory(dir=short_temp_root(), prefix="org-") as folder:
        root = Path(folder)
        ca, cert, key = write_certificates(root)
        server = Server(issuer, cert, key)
        server.RequestHandlerClass = VerificationPage
        with server:
            profile = NetworkProfile(org="e2e-home", client_id=CLIENT_ID, issuer=issuer.origin)
            for seat in ("known", "fresh"):
                home = root / seat / "home"
                write_profile(profile, mobe_home=home)
                (home / "node-id").write_text("d." + uuid4().hex + "\n", encoding="utf-8")
            request = {"root": folder, "ca": str(ca), "issuer": issuer.origin,
                       "accounts": [account.username for account in issuer.accounts]}
            env = {key: os.environ[key] for key in (
                "PATH", "LANG", "MOBE_BIN", "MOBE_NETWORK_ISOLATED", "MOBE_BROWSER_EXECUTABLE",
            ) if key in os.environ}
            env.update(HOME=folder, TMPDIR=folder, CI="true")
            child = subprocess.run(
                ["node", "gui/tests/acceptance/product/login-home/journey.mjs"],
                cwd=ROOT, input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                env=env, check=True, timeout=760,
            )
            proof = json.loads(child.stdout)
            if not isinstance(proof, dict):
                raise RuntimeError("missing browser proof")
            for name in ("known", "fresh"):
                entry = proof.get(name, {})
                stage = entry.get("stage")
                if stage not in ("begin", "approval", "fixture", "localRead"):
                    stage = "startup"
                print(name, stage, {key: entry[key] for key in ("outage", "assistant", "restored", "renewed")
                                    if type(entry.get(key)) is bool})
            print("Remote default organization discovery BLOCKED in isolated mode")
            return verdict(proof, issuer.witness)


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    if job["cases"] != {"F02.04": list(CHECKS)}:
        raise ValueError("unexpected assertion list")
    response = {key: job[key] for key in ("token", "sha", "batch")}
    try:
        result = exercise()
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print("F02.04", type(error).__name__)
        result = dict.fromkeys(CHECKS, "BLOCKED")
    response["results"] = {"F02.04": result}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(response, stream)


if __name__ == "__main__":
    main()
