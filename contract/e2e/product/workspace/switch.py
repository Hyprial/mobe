"""F05.03 starts only repository-owned, isolated E2E-033 test participants."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from uuid import uuid4


def fixture(lab, org):
    owner = "user:" + lab.devices["a"].owner.removeprefix("user:")
    member = "user:" + lab.devices["b"].owner.removeprefix("user:")
    if owner == member or not lab.recipients_ready:
        raise RuntimeError("independent test participants required")
    for device in (lab.a, lab.b):
        if device.request("org.use", {"org": org}).get("current") != org:
            raise RuntimeError("original organization unavailable")
    agent = lab.a.request("agent.create", {"name": "project-assistant"})["agent"]["agentId"]
    group = lab.a.request("conversations.create", {
        "from": owner, "members": [agent], "title": "项目协作群", "idempotencyKey": uuid4().hex,
    })["conversationId"]
    sender = {"from": owner, "conversationId": group}
    seat = lab.a.request("conversations.members.add", {
        **sender, "member": f"org/{org}/{member}", "idempotencyKey": uuid4().hex,
    })
    marker = "项目原文 " + uuid4().hex
    post = lab.a.request("conversations.post", {
        **sender, "message": marker, "summary": marker, "idempotencyKey": uuid4().hex,
    })
    if not seat.get("ok") or not seat.get("entryId") or not post.get("ok") or not post.get("messageId"):
        raise RuntimeError("original group unavailable")
    space = str(uuid4())
    target = lab.b.command("org", "create", "测试切换空间", "--space-id", space, "--json")
    if target.get("devicePublished") is not True or target.get("org") != "group-" + space:
        raise RuntimeError("second organization unavailable")
    if lab.b.request("org.use", {"org": org}).get("current") != org:
        raise RuntimeError("could not restore original selection")
    return {
        "root": str(lab.b.root), "writer": str(lab.a.root), "owner": owner,
        "source": {"org": org, "spaceId": lab.space_id, "from": member,
                   "conversationId": group, "joinId": seat["entryId"]},
        "target": {"org": target["org"], "spaceId": space},
        "marker": marker, "original": post["messageId"],
    }


def main():
    if os.getenv("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_local_members.py"))
    with helpers["members"]() as lab:
        payload = fixture(lab, helpers["ORG"])
        return subprocess.run(
            ["node", "gui/tests/acceptance/product/workspace/switch.mjs"],
            input=json.dumps(payload), text=True, timeout=235, cwd=helpers["ROOT"],
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print("F05.03 prerequisites", type(error).__name__, file=sys.stderr)
        sys.exit(2)
