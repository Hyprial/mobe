"""F08.01 uses one new isolated organization for this invocation only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys


def participants(lab, org):
    if not lab.recipients_ready:
        raise RuntimeError("incomplete membership")
    actors = []
    for role in ("a", "b", "c"):
        daemon, device = lab.daemons[role], lab.devices[role]
        root = daemon.root.resolve(strict=True)
        if not root.is_relative_to(lab.root.resolve(strict=True)):
            raise RuntimeError("unowned test home")
        if daemon.request("org.use", {"org": org}).get("current") != org:
            raise RuntimeError("organization unavailable")
        actors.append({
            "root": str(root),
            "device": device.device_id,
            "account": device.owner,
            "role": "owner" if role == "a" else "member",
        })
    return {"org": org, "spaceId": lab.space_id, "peers": actors}


def main():
    if os.getenv("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_local_members.py"))
    with helpers["members"]() as lab:
        payload = participants(lab, helpers["ORG"])
        return subprocess.run(
            ["node", "gui/tests/acceptance/product/roles/verify.mjs"],
            cwd=helpers["ROOT"], input=json.dumps(payload), text=True, timeout=460,
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print("F08.01 prerequisites", type(error).__name__, file=sys.stderr)
        sys.exit(2)
