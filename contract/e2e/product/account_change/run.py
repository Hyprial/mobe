"""Verify an actual second identity attempt in one private installed home."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from uuid import uuid4


CHECKS = ("action", "outcome", "recovery")
ROOT = Path(__file__).resolve().parents[4]


def verdict(proof, grants, attempts):
    def verified(*fields):
        return all(proof.get(field) is True for field in fields)

    checks = dict.fromkeys(CHECKS, "BLOCKED")
    if not verified("prepared") or grants[:2] != [(1, 0), (2, 1)]:
        return checks
    checks["action"] = "PASS" if verified("logout", "welcome", "secondAttempt", "approved") else "FAIL"
    if not verified("observed"):
        return checks
    safe = verified("sameOperation", "bindingConflict", "guidance", "unsigned", "cleanLogout",
                    "cleanConflict", "cleanReload", "noWrites")
    if not safe or verified("preview"):
        checks["outcome"] = "PASS" if safe else "FAIL"
    if grants[2:] or attempts >= 3:
        restored = (grants[2:] == [(3, 0)] and attempts == 3
                    and verified("restored", "sameDevice", "history", "retired", "noWrites"))
        checks["recovery"] = "PASS" if restored else "FAIL"
    return checks


def accounts(mode, owner, other):
    if mode == "change":
        return owner, other, owner
    if mode == "logout":
        return owner, owner
    raise ValueError("unknown account flow")


def observe(mode):
    if mode not in ("change", "logout"):
        raise ValueError("unknown account flow")
    proof, grants, attempts = _session(mode)
    if not isinstance(proof, dict) or proof.get("mode") != mode:
        raise ValueError("missing or mismatched account evidence")
    return proof, grants, attempts


def _session(mode):
    from mobe.core.app.configuration.network_profile import NetworkProfile, write_profile

    sys.path.insert(0, str(ROOT / "contract/e2e"))
    sys.path.insert(0, str(ROOT / "contract/e2e/product"))
    from _runner_shared.artifacts import short_temp_root
    from _signin_stand_in import CLIENT_ID, DEVICE_GRANT, Server, write_certificates
    from _signin_stand_in_orgs import Mailboxes, Registry
    from _login_issuer import LoginIssuer, VerificationPage

    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise RuntimeError("isolation required")

    grants = []

    class SameHomeIssuer(LoginIssuer):
        def token(self, request):
            form = request.form()
            entry = self.devices.get(form.get("device_code"))
            response = super().token(request)
            if entry and form.get("grant_type") == DEVICE_GRANT and response[0] == 200:
                grants.append((entry["attempt"], self.accounts.index(entry["account"])))
            return response

    issuer = SameHomeIssuer(mode)
    owner, other = issuer.accounts
    if owner.uid == other.uid or owner.username == other.username:
        raise RuntimeError("two distinct synthetic accounts required")
    issuer.accounts = accounts(mode, owner, other)
    Registry(issuer)
    Mailboxes(issuer)
    with tempfile.TemporaryDirectory(dir=short_temp_root(), prefix="acct-") as folder:
        root = Path(folder)
        ca, cert, key = write_certificates(root)
        server = Server(issuer, cert, key)
        server.RequestHandlerClass = VerificationPage
        with server:
            profile = NetworkProfile(org="e2e-" + mode, client_id=CLIENT_ID, issuer=issuer.origin)
            write_profile(profile, mobe_home=root / "home")
            (root / "home/node-id").write_text("d." + uuid4().hex + "\n", encoding="utf-8")
            request = {
                "root": folder, "issuer": issuer.origin, "ca": str(ca),
                "mode": mode, "username": owner.username, "other": other.uid,
            }
            env = {key: os.environ[key] for key in ("PATH", "MOBE_BIN", "MOBE_BROWSER_EXECUTABLE", "LANG", "MOBE_NETWORK_ISOLATED")
                   if key in os.environ}
            env.update(HOME=folder, TMPDIR=folder, CI="true")
            child = subprocess.run(
                ["node", "gui/tests/acceptance/product/account-change/session.mjs"],
                cwd=ROOT, input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                env=env, check=True, timeout=540,
            )
            return json.loads(child.stdout), grants, issuer.witness["attempts"]


def exercise():
    proof, grants, attempts = observe("change")
    checks = verdict(proof, grants, attempts)
    if set(checks.values()) != {"PASS"}:
        site = proof.get("failureSite")
        if isinstance(site, str) and re.fullmatch(r"(?:workspace|change|session)\.mjs:\d+:\d+", site):
            print("F04.03 stopped at", site)
        diagnostics = (
            "ownerReady", "prepared", "preview", "logout", "cleanLogout", "welcome",
            "secondAttempt", "approved", "observed", "sameOperation", "bindingConflict",
            "unsigned", "guidance", "cleanConflict", "cleanReload", "noWrites",
            "restored", "sameDevice", "history", "retired", "timeout", "assertion", "interrupted",
        )
        print("F04.03", {key: proof.get(key) is True for key in diagnostics},
              {"issuedOther": grants[:2] == [(1, 0), (2, 1)], "reissuedOwner": grants[2:] == [(3, 0)]})
    return checks


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    if job["cases"] != {"F04.03": list(CHECKS)}:
        raise ValueError("unexpected assertion list")
    response = {key: job[key] for key in ("token", "sha", "batch")}
    try:
        result = exercise()
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print("F04.03", type(error).__name__)
        result = dict.fromkeys(CHECKS, "BLOCKED")
    response["results"] = {"F04.03": result}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(response, stream)


if __name__ == "__main__":
    main()
