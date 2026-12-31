"""F05.07. Create an unscoped person-to-person record before the second membership exists.

Only the two disposable peers exchange this one synthetic legacy message. The
browser may inspect both directories and edit drafts but cannot send a probe.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from uuid import uuid4


def allowed(rows, own, other, org):
    def exact(uri, state):
        matches = [row for row in rows if row.get("targetUri") == uri or row.get("actor") == uri]
        if len(matches) != 1:
            return False
        row = matches[0]
        return (row.get("actor") == row.get("targetUri") == uri and row.get("status") == state
                and row.get("targetKind") == "user" and row.get("deliverable") is True
                and (uri == own or row.get("orgs") == [org]))

    return (own != other and sum(row.get("status") == "local-inbox" for row in rows) == 1
            and exact(own, "local-inbox") and exact(other, "unknown"))


def joined(result, space):
    steps = result.get("steps")
    kinds = ["connect-inviter", "join-org", "register-device", "connect-members"]
    return (result.get("org") == "group-" + space and result.get("spaceId") == space
            and isinstance(steps, list) and len(steps) == len(kinds)
            and [row.get("kind") for row in steps if isinstance(row, dict) and row.get("ok") is True] == kinds)


def require(value):
    if not value:
        raise RuntimeError("isolated participant prerequisite unavailable")


def eventually(read, timeout=70):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(1)
    raise RuntimeError("test participants did not converge")


def identity(lab, role):
    device = lab.devices[role]
    subject = lab.subjects[role]
    require(device.device_uid == subject.device_uid and subject.user_id)
    return {"account": device.owner.removeprefix("user:"), "uid": "u." + subject.user_id,
            "device": device.device_id, "uri": "user:u." + subject.user_id}


def ready(daemon, source, own, peer, role):
    login = daemon.request("onboarding.status", {})
    rows = daemon.request("org.list", {})["orgs"]
    matches = [row for row in rows if row.get("org") == source["org"] or row.get("spaceId") == source["spaceId"]]
    if (not login.get("authenticated") or login.get("loginExpired") or not login.get("deviceReady")
            or login.get("owner") != own["account"] or len(matches) != 1
            or [row for row in rows if row.get("current")] != matches):
        return False
    active = matches[0]
    if (active.get("state") != "active" or active.get("role") != role
            or any(active.get(key) != source[key] for key in ("org", "spaceId"))):
        return False
    local = daemon.request("org.network", {"org": source["org"]})["self"]
    if local.get("owner") != own["account"] or local.get("deviceId") != own["device"]:
        return False
    roster = daemon.request("orgfs.members", {"spaceId": source["spaceId"]})
    if roster.get("identityError") or any(row["space_id"] != source["spaceId"] for row in roster["members"]):
        return False
    for person in (own, peer):
        matches = [row for row in roster["members"] if row.get("user") == "user:" + person["account"]
                   or row.get("uidRef") == person["uid"]]
        if (len(matches) != 1 or matches[0].get("uidRef") != person["uid"]
                or matches[0].get("user") != "user:" + person["account"]):
            return False
    targets = daemon.request("targets", {"kind": "user"})["targets"]
    return allowed(targets, own["uri"], peer["uri"], source["org"])


def legacy_record(daemon, reader, peer, marker, receipt):
    listing = daemon.request("conversations.list", {"from": reader, "kinds": ["direct"], "limit": 100})
    if (listing.get("participant") != reader or listing.get("recordAvailable") is not True
            or listing.get("nextCursor") is not None):
        return None
    heads = [row for row in listing["conversations"] if row.get("peer") == peer]
    if len(heads) != 1 or heads[0].get("legacyConversationId") != receipt["conversationId"]:
        return None
    doc = heads[0]["conversationId"]
    page = daemon.request("conversations.history", {
        "from": reader, "conversationId": doc, "mode": "tail", "limit": 50,
    })
    if (page.get("recordAvailable") is not True or page.get("pageCompleteness") != "complete"
            or page.get("conversationId") != doc or page.get("legacyConversationId") != receipt["conversationId"]
            or len(page["entries"]) != 1):
        return None
    row = page["entries"][0]
    if (row.get("messageId") != receipt["messageId"] or row.get("message") != marker
            or row.get("from") != receipt["actingPrincipal"] or row.get("to") != receipt["deliveries"][0]["target"]
            or row.get("conversationId") != receipt["conversationId"] or row.get("kind") != "message"):
        return None
    for item in (heads[0], page, row):
        require(not any(item.get(key) for key in ("org", "organization", "spaceId", "sourceOrg", "sourceOrgId")))
    return doc


def seed(lab, source, owner, member):
    eventually(lambda: ready(lab.a, source, owner, member, "owner")
               and ready(lab.b, source, member, owner, "member"))
    marker = "旧私聊-" + uuid4().hex
    key = uuid4().hex
    sent = lab.b.request("message.send", {
        "from": member["uri"], "to": [owner["uri"]], "message": marker, "summary": marker, "idempotencyKey": key,
    })
    require(sent.get("ok") is True and sent.get("actingPrincipal") == member["uri"]
            and sent.get("operationId") == key and sent.get("conversationId") and sent.get("messageId")
            and len(sent["deliveries"]) == 1)
    delivery = sent["deliveries"][0]
    require(delivery["target"] == owner["uri"] and delivery["accepted"] is True and not delivery.get("duplicate")
            and delivery["messageId"] == sent["messageId"] and delivery["conversationId"] == sent["conversationId"])
    local = eventually(lambda: legacy_record(lab.b, member["uri"], owner["uri"], marker, sent))
    remote = eventually(lambda: legacy_record(lab.a, owner["uri"], member["uri"], marker, sent))
    require(all(isinstance(doc, str) and doc.strip() and doc != sent["conversationId"] for doc in (local, remote)))
    return {"marker": marker, "id": sent["messageId"], "doc": local, "send": sent["conversationId"]}


def setup(lab, org):
    owner, member = identity(lab, "a"), identity(lab, "b")
    require(lab.recipients_ready and lab.a.root != lab.b.root and org == "group-" + lab.space_id)
    require(all(owner[key] != member[key] for key in ("account", "uid", "device")))
    source = {"org": org, "spaceId": lab.space_id}
    for daemon in (lab.a, lab.b):
        require(daemon.request("org.use", {"org": org}).get("current") == org)
    legacy = seed(lab, source, owner, member)
    space = str(uuid4())
    target = {"org": "group-" + space, "spaceId": space}
    created = lab.a.command("org", "create", "协作乙组", "--space-id", space, "--json")
    require(created.get("org") == target["org"] != org and created.get("spaceId") == space
            and created.get("devicePublished") is True)
    invite = lab.a.command("org", "invite", target["org"], "--verify-account", "--json")
    link = invite.get("link")
    require(invite.get("org") == target["org"] and isinstance(link, str) and link.startswith("mobe://join#v4."))
    lab.protected.add(link)
    require(joined(lab.b.command("org", "join", "-", "--json", stdin=link, timeout=120), space))
    for daemon in (lab.a, lab.b):
        require(daemon.request("org.use", {"org": org}).get("current") == org)
    return {"owner": owner, "member": member, "root": str(lab.b.root), "authority": str(lab.a.root),
            "source": source, "target": target, "legacy": legacy}


def main():
    require(os.environ.get("MOBE_NETWORK_ISOLATED") == "1")
    helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_local_members.py"))
    with helpers["members"]() as lab:
        payload = setup(lab, helpers["ORG"])
        return subprocess.run(
            ["node", "gui/tests/acceptance/product/direct-scope/contacts.mjs"],
            cwd=helpers["ROOT"], input=json.dumps(payload), text=True, timeout=300,
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print("F05.07 fixture", type(error).__name__, file=sys.stderr)
        sys.exit(2)
