"""F08.02 uses three members and a separate, never-admitted invitation observer."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4


def prepare(lab, org, actors):
    owner = "user:" + actors["peers"][0]["account"]
    helper = lab.a.request("agent.create", {"name": "project-reader"})["agent"]["agentId"]
    created = lab.a.request("conversations.create", {
        "from": owner, "members": [helper], "title": "移除核对群", "idempotencyKey": uuid4().hex,
    })
    sender = {"from": owner, "conversationId": created["conversationId"]}
    for actor in actors["peers"][1:]:
        seat = lab.a.request("conversations.members.add", {
            **sender, "member": f"org/{org}/user:{actor['account']}", "idempotencyKey": uuid4().hex,
        })
        if not seat.get("ok") or not seat.get("entryId"):
            raise RuntimeError("verified admission required")
        actor["join"] = seat["entryId"]
    text = "移除前原文 " + uuid4().hex
    post = lab.a.request("conversations.post", {
        **sender, "message": text, "summary": text, "idempotencyKey": uuid4().hex,
    })
    if not post.get("ok") or not post.get("messageId"):
        raise RuntimeError("original post missing")
    actors.update(group=sender["conversationId"], marker=text, original=post["messageId"])


def observer(lab, helpers, folder, ca, issuer):
    from _service_grant_runtime import ServiceGrantDaemon, require_role_profile
    from _service_grant_scenario import wait

    path = folder / "accounts.json"
    helpers["signin"]["write_accounts"](path, issuer)
    accounts = helpers["grant"]["load_verified_invite_accounts"]({
        "MOBE_E2E_ISSUER": issuer.origin,
        "MOBE_E2E_CA_FILE": str(ca),
        "MOBE_E2E_ACCOUNTS_FILE": str(path),
    }, count=1)
    accounts.require_reachable()
    visitor = ServiceGrantDaemon(lab.a.executable, lab.root / "d", "d", tailcat_forwarding=True)
    if "d" in lab.daemons or visitor.root.exists():
        raise RuntimeError("invitation observer home already in use")
    lab.daemons["d"] = visitor
    lab.attempted_roles.add("d")
    visitor.prepare_role_environment()
    identity = accounts.login(visitor, 0, lab.binary, lab.derp, protected=lab.protected, protect_identity=False)
    require_role_profile(visitor, accounts.profile)
    visitor.start()
    wait("preview observer sidecar", lambda: helpers["TAILCAT"]["_read_address"](visitor),
         lambda address: isinstance(address, str), timeout=helpers["TAILCAT"]["ADDRESS_WAIT_SECONDS"])
    return {"root": str(visitor.root), "device": identity.device_id, "account": identity.owner.removeprefix("user:")}


def main():
    if os.getenv("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    folder = Path(__file__).resolve().parents[1]
    helpers = runpy.run_path(str(folder / "_local_members.py"))
    roles = runpy.run_path(str(folder / "roles" / "verify.py"))
    signin = helpers["signin"]
    with helpers["members"]() as lab, TemporaryDirectory(dir=lab.root) as temp:
        payload = roles["participants"](lab, helpers["ORG"])
        prepare(lab, helpers["ORG"], payload)
        directory = Path(temp)
        ca, cert, key = signin["write_certificates"](directory)
        issuer = signin["stand_in"]()
        with signin["Server"](issuer, cert, key, None):
            payload["observer"] = observer(lab, helpers, directory, ca, issuer)
            return subprocess.run(
                ["node", "gui/tests/acceptance/product/removal/verify.mjs"],
                cwd=helpers["ROOT"], input=json.dumps(payload), text=True, timeout=530,
            ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print("F08.02 prerequisites", type(error).__name__, file=sys.stderr)
        sys.exit(2)
