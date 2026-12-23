"""Commit one controlled test identity inside an owned E2E-001 container."""

import json
import os
import sys
from pathlib import Path

from _daemon_runner import IsolatedDaemon
from _org_network_membership_auth import PrerequisiteUnavailable, StagingAccount, VerifiedInviteAccounts
from mobe.core.app.configuration.network_profile import NetworkProfile


def main() -> int:
    root = Path("/data")
    issuer, client_id, account, certificate = json.load(sys.stdin)
    ca_file = root / "issuer-ca.pem"
    ca_file.write_text(certificate, encoding="utf-8")
    accounts = VerifiedInviteAccounts(
        NetworkProfile(org="e2e-verified-invite", issuer=issuer, client_id=client_id),
        ca_file,
        (StagingAccount(**account),),
    )
    try:
        accounts.require_reachable()
        node = os.environ["MOBE_NODE_ID"]
        daemon = IsolatedDaemon(Path("/app/.venv/bin/mobe"), root, node, tailcat_forwarding=True)
        accounts.login(
            daemon, 0, os.environ["MOBE_TAILCAT_BINARY"], json.loads(os.environ["MOBE_TAILCAT_DERP"]),
            fixture_node_id=node,
        )
    except PrerequisiteUnavailable:
        return 2
    (root / "login-complete").touch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
