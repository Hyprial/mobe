"""Provide three verified directory identities, including two distinct providers with the same name."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from _local_members import ORG, ROOT, Unavailable, members


def main(script: Path) -> int:
    with members() as lab:
        directory = script.name == "agent-directory.mjs"
        origin = script.name == "service-origin.mjs"
        identities = []
        grant_id = None
        if directory:
            lab.phase_expose(keep_recipient_mapping=True)
            grant_id = lab._grant(lab._device_target("b"), "desk-port", credential=False)["grant"]["grantId"]
        elif origin:
            lab.phase_expose(keep_recipient_mapping=True)
            lab._grant(lab._device_target("c"), "other-desk", credential=False)
        for device in ((lab.a,) if directory else (lab.a, lab.b, lab.c)):
            name = "project-helper" if directory else "shared-desk"
            agent = device.request("agent.create", {"name": name})["agent"]
            identities.append({"uri": agent["uri"], "owner": agent["owner"], "id": agent["agentId"]})
        if not directory and (len({r["owner"] for r in identities}) != 3 or len({r["uri"] for r in identities}) != 3):
            raise RuntimeError("expected three independent addresses")
        for _ in range(45):
            rows = lab.b.request("targets", {"kind": "agent"})["targets"]
            active = {row["targetUri"] for row in rows
                      if row.get("displayName") == name and row.get("deliverable")}
            if all(i["uri"] in active for i in identities):
                break
            time.sleep(1)
        else:
            raise RuntimeError("same-name targets did not converge")
        if not directory and lab.b.request("org.use", {"org": ORG}).get("current") != ORG:
            raise Unavailable("same-name fixture could not select its test organisation")
        private = {
            "grant": grant_id, "people": identities, "org": ORG, "root": str(lab.b.root),
            "others": [str(lab.a.root), str(lab.c.root)],
        }
        if directory:
            private["rosterMappings"] = [lab.bob_mapping_port, lab.carol_mapping_port]
        elif origin:
            private["sourceMappings"] = [lab.carol_mapping_port, lab.bob_mapping_port]
        return subprocess.run(
            ["node", str(script), "view"], cwd=ROOT, input=json.dumps(private), text=True, timeout=230,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
