"""F06.06 checks a lost final receipt in a second organization with the first one still present."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from uuid import uuid4


def setup(lab, existing):
    if not lab.recipients_ready:
        raise RuntimeError("original organization unavailable")
    owner, member = lab.devices["a"], lab.devices["b"]
    if owner.owner == member.owner or owner.device_id == member.device_id:
        raise RuntimeError("independent participants required")
    if lab.b.request("org.use", {"org": existing}).get("current") != existing:
        raise RuntimeError("original selection unavailable")
    space = str(uuid4())
    name = "飞桥协作组"
    created = lab.a.command("org", "create", name, "--space-id", space, "--json")
    org = "group-" + space
    if org == existing or created.get("org") != org or created.get("devicePublished") is not True:
        raise RuntimeError("target organization unavailable")
    issued = lab.a.request("org.invite", {"org": org, "verifyAccount": True})
    if issued.get("org") != org or issued.get("spaceId") != space or not issued.get("link", "").startswith("mobe://join#v4."):
        raise RuntimeError("verified invitation unavailable")
    lab.protected.add(issued["link"])
    if issued.get("invite"):
        lab.protected.add(issued["invite"])
    return {
        "ownerRoot": str(lab.a.root), "root": str(lab.b.root),
        "owner": owner.owner.removeprefix("user:"), "member": member.owner.removeprefix("user:"),
        "ownerUid": "u." + lab.subjects["a"].user_id, "memberUid": "u." + lab.subjects["b"].user_id,
        "device": member.device_id, "existing": existing, "spaceId": space, "org": org,
        "name": name, "link": issued["link"],
    }


def main():
    if os.getenv("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_local_members.py"))
    with helpers["members"]() as lab:
        payload = setup(lab, helpers["ORG"])
        return subprocess.run(
            ["node", "gui/tests/acceptance/product/verify-join/receipt.mjs"],
            cwd=helpers["ROOT"], input=json.dumps(payload), text=True, timeout=440,
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print("F06.06 prerequisites", type(error).__name__, file=sys.stderr)
        sys.exit(2)
