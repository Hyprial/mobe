"""Prepare empty product groups using public CLI and IPC, never by copying state."""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
import hashlib
from uuid import uuid4

from . import fixtures
from .fixtures import check, wait


def invite(sender, org):
    link = sender.command("org", "invite", org, "--verify-account", "--json")["link"]
    check(link.startswith("mobe://join#v4."))
    return link


def join(member, org, link):
    check(link.startswith("mobe://join#v4."))
    row = member.command("org", "join", "-", "--json", stdin=link, timeout=120)
    check(row["org"] == org and row["spaceId"] == org.removeprefix("group-"))
    check(
        [s["kind"] for s in row["steps"] if s["ok"]]
        == ["connect-inviter", "join-org", "register-device", "connect-members"]
        and len(row["steps"]) == 4
    )


def roster(daemon, org, devices):
    from _service_grant_fixture import directory_rows

    expected = {r["deviceId"]: r["owner"] for r in devices}

    def complete(rows):
        return (
            len(rows) == 3
            and {r["deviceId"]: r["owner"] for r in rows} == expected
            and all(
                r.get("encryptionPublicKey") and r.get("encryptionKeyId") for r in rows
            )
        )

    wait(lambda: directory_rows(daemon, org), complete)
    check(daemon.request("org.use", {"org": org})["current"] == org)


def groups(sender, org, creator, member):
    from mobe.kernel import canonical_user_uri

    owner = canonical_user_uri(creator["owner"])
    target = "org/" + org + "/" + canonical_user_uri(member["owner"])
    ids = []
    for n in range(2):
        agent = sender.request("agent.create", {"name": f"lab-member-{n}"})["agent"][
            "agentId"
        ]
        group = sender.request(
            "conversations.create",
            {
                "from": owner,
                "members": [agent],
                "title": f"Acceptance {n + 1}",
                "idempotencyKey": uuid4().hex,
            },
        )["conversationId"]
        sender.request(
            "conversations.members.add",
            {
                "from": owner,
                "member": target,
                "conversationId": group,
                "idempotencyKey": uuid4().hex,
            },
        )
        ids.append(group)
    check(len(set(ids)) == 2)
    return ids


def empty(entries):
    """Joining an empty group creates membership notices, never user content."""
    return isinstance(entries, list) and all(
        isinstance(row, dict) and row.get("messageClass") == "system" for row in entries
    )


def check_rooms(member, identity, ids):
    from mobe.kernel import canonical_user_uri

    user = canonical_user_uri(identity["owner"])
    check(len(ids) == len(set(ids)) == 2)
    for cid in ids:
        params = {"from": user, "conversationId": cid}
        wait(
            lambda: member.request("conversations.get", params),
            lambda result: (
                result["conversationId"] == cid
                and result["self"] == user
                and result["kind"] == "group"
                and result["createdBy"] != user
            ),
        )
        check(
            empty(
                member.request(
                    "conversations.history", {**params, "mode": "tail", "limit": 20}
                )["entries"]
            )
        )


def home(member, identity, session):
    """Observe the default personal space. Never join or synthesize one here."""
    from mobe.kernel import canonical_user_uri

    user = canonical_user_uri(identity["owner"])
    homes = [
        s["space_id"]
        for s in member.request("orgfs.spaces", {})["spaces"]
        if s["name"] == "mobe-home" and s["owner"] == user
    ]
    if not homes:
        return None
    chosen = min(homes)
    rows = member.request("orgfs.members", {"spaceId": chosen})["members"]
    if len(rows) != 1 or rows[0]["user"] != user or rows[0]["space_id"] != chosen:
        return None
    return hashlib.sha256(f"{session}/{chosen}".encode()).hexdigest()


def create(ctl, sender, member, creator, left, group_required):
    org = f"group-{uuid4()}"
    result = sender.command(
        "org", "create", "Paired test", "--space-id", org[6:], "--json"
    )
    check(result.get("devicePublished") is True and result.get("spaceId") == org[6:])
    join(member, org, invite(sender, org))
    right = ctl.receive("identity")
    fixtures.verify_devices(creator, left, right)
    ctl.send(
        "invite", dict(org=org, link=invite(sender, org), creator=creator, member=left)
    )
    check(ctl.receive("joined") == {})
    roster(sender, org, [creator, left, right])
    roster(member, org, [creator, left, right])
    ids = groups(sender, org, creator, left) if group_required else []
    ctl.send("groups", {"ids": ids})
    return org, ids


def accept(ctl, member, right):
    ctl.send("identity", right)
    invitation = ctl.receive("invite")
    creator, left = invitation["creator"], invitation["member"]
    fixtures.verify_devices(creator, left, right)
    org = invitation["org"]
    join(member, org, invitation["link"])
    ctl.send("joined", {})
    roster(member, org, [creator, left, right])
    return org, ctl.receive("groups")["ids"]


@contextmanager
def ready(ctl, base, role, accounts, derp, group_required, progress):
    with ExitStack() as stack:
        progress["step"] = "account"
        member, identity = stack.enter_context(
            fixtures.actor(
                base, "member", accounts, derp, int(role == "A"), progress["pending"]
            )
        )
        if role == "A":
            progress["step"] = "sender"
            sender, creator = stack.enter_context(
                fixtures.actor(base, "sender", accounts, derp, 0, progress["pending"])
            )
            progress["step"] = "groups"
            org, ids = create(ctl, sender, member, creator, identity, group_required)
        else:
            progress["step"] = "groups"
            org, ids = accept(ctl, member, identity)
        if group_required:
            check_rooms(member, identity, ids)
        else:
            check(not ids)
        progress["step"] = "account"
        local = home(member, identity, ctl.session)
        ctl.send("ready", {"home": local})
        remote = ctl.receive("ready")["home"]
        progress["sameSpace"] = bool(local and remote and local == remote)
        yield org, ids
