"""F06.08. Exercise expiry and replacement in one owned, temporary organization.

The clock boundary is synthetic. No invitation is actively revoked. The
authority and recipient keep their original organization as a control.
"""

from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4


CODE = "F06.08"
CHECKS = ("action", "outcome", "recovery")


@dataclass(frozen=True)
class Peer:
    username: str
    uid: str
    device: str


def replaced(old, fresh, space, now):
    return (old.address.org_id == fresh.address.org_id == space
            and old.address.issuer == fresh.address.issuer
            and old.address.authority_server_public == fresh.address.authority_server_public
            and 0 < old.expires_at_ms <= now < fresh.expires_at_ms and old.secret != fresh.secret)


def expiry(request, refusal, recipient, link):
    try:
        request(recipient, "org.join", {"link": link})
    except refusal as error:
        if error.response_missing or error.code in {"REQUEST_PENDING", "SERVICE_UNAVAILABLE", "UNVERIFIED"}:
            return None
        return error.code == "INVITE_EXPIRED"
    return False


def seated(peer, login, device, rows, space, role):
    org = "group-" + space
    matches = [row for row in rows if row.get("org") == org or row.get("spaceId") == space]
    if len(matches) != 1:
        return False
    row = matches[0]
    return (login.get("authenticated") is True and login.get("deviceReady") is True and not login.get("loginExpired")
            and login.get("owner") == device.get("owner") == peer.username and device.get("deviceId") == peer.device
            and row.get("org") == org and row.get("spaceId") == space and row.get("state") == "active"
            and row.get("role") == role and row.get("authorityDevice") is (role == "owner"))


def verdict(report, safe):
    def verified(*fields):
        return all(report.get(field) is True for field in fields)

    refused = verified("refused", "expired", "redacted", "noAdmission")
    clean = verified("beforeClose", "cancelled", "clean")
    transferred = (safe and verified("joined", "original") and type(report.get("receipts")) is int
                   and report["receipts"] == 1)
    recovery = "BLOCKED" if report.get("preview") is not True else (
        "PASS" if transferred and clean and verified("identity", "checked", "rechecked") else "FAIL"
    )
    return ("PASS" if refused else "FAIL", "PASS" if clean and transferred else "FAIL", recovery)


STAGES = ("expired", "beforeClose", "cancelled", "beforeConfirmation")


def checkpoint(observations, state, unchanged):
    writes = state.get("writes")
    read_only = unchanged and type(writes) is int and writes == 0
    observations.append(state.get("step") if read_only else None)
    return tuple(observations) == STAGES[:len(observations)]


def complete(observations):
    return tuple(observations) == STAGES


def participant(lab, role):
    device = lab.devices[role]
    subject = lab.subjects[role]
    if not subject.user_id or not device.device_id or subject.device_uid != device.device_uid:
        raise RuntimeError("unverified test device")
    return Peer(device.owner.removeprefix("user:"), subject.user_id, device.device_id)


def roster(node, space):
    result = node.request("orgfs.members", {"spaceId": space})
    if result.get("identityError"):
        raise RuntimeError("unverified member identity")
    members = result["members"]
    if any(row.get("space_id") != space for row in members):
        return ()
    return tuple(sorted((row["user"], row["uidRef"]) for row in members))


def listed(node, org):
    result = node.request("org.list", {})
    if not isinstance(result["leftOrgs"], list):
        raise RuntimeError("unverified organization exits")
    return () if org in result["leftOrgs"] else result["orgs"]


def organizations(rows):
    return tuple(sorted(row["org"] for row in rows))


def exercise(api, lab, existing, checks):
    owner, member = participant(lab, "a"), participant(lab, "b")
    if (not lab.recipients_ready or lab.a.root == lab.b.root or owner.username == member.username
            or owner.uid == member.uid or owner.device == member.device):
        raise RuntimeError("independent test accounts required")
    space = str(uuid4())
    org = "group-" + space
    created = lab.a.command("org", "create", api.ORGANIZATION, "--space-id", space, "--json")
    if (created.get("org") != org or created.get("devicePublished") is not True or existing == org
            or lab.a.request("org.use", {"org": org}).get("current") != org):
        raise RuntimeError("target organization unavailable")

    def seat(node, person, role, rows):
        login = node.request("onboarding.status", {})
        device = node.request("org.network", {"org": org})["self"]
        return seated(person, login, device, rows, space, role)

    def before_join():
        return roster(lab.a, space), organizations(listed(lab.b, org))

    before = before_join()
    if (not seat(lab.a, owner, "owner", listed(lab.a, org)) or before[0] != (("user:" + owner.username, "u." + owner.uid),)
            or existing not in before[1] or org in before[1]):
        raise RuntimeError("initial seats unverified")
    _, group = api.group_fixture(lab.a, "ReissueProject")
    initial = group()

    def unchanged():
        return before_join() == before and org in organizations(listed(lab.a, org)) and group() == initial

    receipt = lab.a.request("org.invite", {"org": org, "verifyAccount": True})
    link = receipt["link"]
    lab.protected.add(link)
    if receipt.get("invite"):
        lab.protected.add(receipt["invite"])
    if receipt.get("org") != org or receipt.get("spaceId") != space or not link.startswith("mobe://join#v4."):
        raise RuntimeError("old invitation unavailable")
    source = api.open_invitation(link)
    if source.address.org_id != space or source.expires_at_ms <= time.time_ns() // 1_000_000:
        raise RuntimeError("old invitation not issued for target")
    old = replace(source, expires_at_ms=1)
    lab.protected.add(old.link)
    refused = expiry(api.daemon_request, api.RequestPortError, lab.b, old.link)
    if not unchanged() or refused is False:
        checks["action"] = "FAIL"
        return
    if refused is None:
        return
    print(CODE, "expired invitation refused before reissue, membership unchanged")
    issued = api.browser(lab.a, "publish", org=org)
    if not issued:
        return
    fresh = issued.get("link")
    if not (issued.get("matches") is True and issued.get("cancelled") is True and isinstance(fresh, str)
            and fresh.startswith("mobe://join#v4.")):
        checks["action"] = "FAIL"
        return
    lab.protected.add(fresh)
    if not replaced(old, api.open_invitation(fresh), space, time.time_ns() // 1_000_000) or not unchanged():
        checks["action"] = "FAIL"
        return

    observations = []

    def observe(state):
        passed = checkpoint(observations, state, unchanged())
        if not passed:
            checks["action" if state.get("step") == "expired" else "outcome"] = "FAIL"
        return passed

    report = api.browser(lab.b, "invite", org=org, username=member.username, inviter=owner.username,
                         expired=old.link, link=fresh, checkpoint=observe)
    if not report or "FAIL" in checks.values():
        return
    if not complete(observations):
        checks["outcome"] = "FAIL"
        return
    joined = listed(lab.b, org)
    expected = [("user:" + peer.username, "u." + peer.uid) for peer in (owner, member)]
    safe = (report.get("joined") is True and organizations(joined) == tuple(sorted((*before[1], org)))
            and api.checked_once(roster(lab.a, space), roster(lab.b, space), expected, report["receipts"], report["original"])
            and group() == initial and seat(lab.a, owner, "owner", listed(lab.a, org))
            and seat(lab.b, member, "member", joined))
    checks.update(zip(CHECKS, verdict(report, safe), strict=True))
    if checks["recovery"] == "BLOCKED":
        print(CODE, "no authoritative replacement preview")


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    if job["cases"] != {CODE: list(CHECKS)} or os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise ValueError("isolated single-case request required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import identity
    from _local_members import ORG, members

    checks = dict.fromkeys(CHECKS, "BLOCKED")
    try:
        with members() as lab:
            exercise(identity, lab, ORG, checks)
    except (AssertionError, KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError,
            identity.RequestPortError) as error:
        print(CODE, "incomplete", type(error).__name__)
        for key in CHECKS:
            if checks[key] != "FAIL":
                checks[key] = "BLOCKED"
    output = {key: job[key] for key in ("token", "sha", "batch")}
    output["results"] = {CODE: checks}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(output, stream)


if __name__ == "__main__":
    main()
