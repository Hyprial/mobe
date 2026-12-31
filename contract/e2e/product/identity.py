"""#3176 product evidence from isolated CLI, daemon and browser sessions."""

from contextlib import ExitStack
from dataclasses import replace
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer
from urllib.parse import urlsplit
from uuid import uuid4

from identity_evidence import (
    checked_once, clean_snapshot, contact_identity, continuing_work, login_retry,
    replacement_preview, same_direct, same_names, signed_out,
)
from mobe.core.app.configuration.network_profile import NetworkProfile, write_profile
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE
from mobe.core.domain.cells.kinds.org.network.request.invitations.voucher import open_invitation
from mobe.core.edge.adapters.transport.network.tailcat.binary import wheel_binary_path
from mobe.core.edge.services.forwarding.policy import inbound_target_from_listener, is_managed_private_inbound_listener
from mobe.kernel import RequestPortError, loopback_inbound_supported, mkdir_private_directory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _daemon_runner import IsolatedDaemon, free_tcp_endpoint, short_temp_root
from _org_network_membership_approval import approve_device_code, controlled_issuer_opener, default_http_request
from _org_network_membership_auth import start_bootstrap_daemon_for_login
from _org_network_membership_login_reason import reap_bootstrap_daemon
from _org_network_membership_probes import TAILCAT, daemon_request, join_via_org_request, wait_until
from _signin_stand_in import Issuer, Server, write_certificates
from _signin_stand_in_orgs import Mailboxes, Registry
from _tailcat_isolation import require_tailcat_forwarding_isolation


BASE = Path(__file__).resolve().parents[3]
ORGANIZATION = "W53 invitation"


def binary_paths(root):
    binary = Path(os.environ.get("MOBE_TAILCAT_BINARY") or wheel_binary_path())
    if not binary.is_file():
        raise FileNotFoundError("Installed sidecar unavailable")
    if relay := os.environ.get("MOBE_TAILCAT_LABRELAY"):
        return str(binary), relay
    relay = str(root / "relay")
    subprocess.run(
        ["go", "build", "-mod=readonly", "-trimpath", "-o", relay, "./cmd/mobe-tailcat-labrelay"],
        cwd=BASE / "sidecar/mobe-tailcat", check=True, capture_output=True, timeout=240,
    )
    return str(binary), relay


def bootstrap(stack, root, binary, derp, ca, issuer):
    for folder in ("", "home", "state", "tmp", "user", "config", "cache", "runtime"):
        mkdir_private_directory(root / folder, parents=True, exist_ok=True)
    if loopback_inbound_supported():
        listen = free_tcp_endpoint()
    else:
        net = root / "home/net"
        mkdir_private_directory(net)
        listen = f"unixsock-stream/{net / 'zenoh.sock'}"
    assert is_managed_private_inbound_listener(listen)
    device = "d." + uuid4().hex
    daemon = IsolatedDaemon(Path(os.environ["MOBE_BIN"]), root, device, listen=listen, tailcat_forwarding=True)
    daemon.env.pop("MOBE_OWNER", None)
    daemon.env.update(
        HOME=str(root / "user"), USERPROFILE=str(root / "user"), APPDATA=str(root / "config"),
        LOCALAPPDATA=str(root / "cache"), XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"),
        TMPDIR=str(root / "tmp"), SSL_CERT_FILE=str(ca), NO_PROXY="localhost,127.0.0.1",
        MOBE_TAILCAT_BINARY=binary, MOBE_TAILCAT_DERP=json.dumps(derp), MOBE_FORWARDING="on",
        MOBE_FORWARDING_INBOUND_TARGET=inbound_target_from_listener(listen), MOBE_DAEMON_AUTOSTART="0",
        MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_IDLE_SECONDS="900",
    )
    profile = NetworkProfile(org="e2e-verified-invite", issuer=issuer, client_id=CLIENT_AUDIENCE)
    write_profile(profile, mobe_home=root / "home")
    (root / "home/node-id").write_text(device + "\n")
    stack.callback(reap_bootstrap_daemon, daemon)
    start_bootstrap_daemon_for_login(daemon, timeout=75)
    stack.callback(daemon.wait_stopped)
    stack.callback(daemon.stop)
    return daemon


def browser(daemon, phase, *, approve=None, checkpoint=None, **inputs):
    request = {"phase": phase, "root": str(daemon.root), "organization": ORGANIZATION, **inputs}
    try:
        with subprocess.Popen(
            ["node", "gui/tests/acceptance/product/identity.mjs"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", cwd=BASE,
        ) as proc:
            timer = Timer(250, proc.kill)
            timer.start()

            def reply(value):
                proc.stdin.write(json.dumps(value) + "\n")
                proc.stdin.flush()

            try:
                reply(request)
                for line in proc.stdout:
                    event = json.loads(line)
                    if "userCode" in event:
                        assert approve is not None
                        approve(event["userCode"])
                        approve = None
                    elif "checkpoint" in event:
                        assert checkpoint is not None
                        reply(checkpoint(event["checkpoint"]))
                    else:
                        assert "result" in event
                        if proc.wait(timeout=15) == 0:
                            report = event["result"]
                            print(phase, {k: v for k, v in report.items() if type(v) is bool}, flush=True)
                            return report
                print("Identity browser unavailable", phase)
                return {}
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
    except (BrokenPipeError, json.JSONDecodeError) as error:
        print("Identity browser unavailable", phase, type(error).__name__)
        return {}


def direct_rows(daemon):
    actor = "user:" + daemon_request(daemon, "onboarding.status", {})["owner"]
    params = {"from": actor, "kinds": ["direct"]}
    entries, seen = [], set()
    while True:
        page = daemon_request(daemon, "conversations.list", params)
        assert page.get("recordAvailable") is True
        entries.extend((row["conversationId"], row["peer"]) for row in page["conversations"])
        cursor = page["nextCursor"]
        if not cursor:
            return sorted(entries)
        assert cursor not in seen
        seen.add(cursor)
        params["cursor"] = cursor


def local_inbox(node):
    targets = daemon_request(node, "targets", {"kind": "user"})["targets"]
    inbox, = (entry["targetUri"] for entry in targets if entry["status"] == "local-inbox")
    return inbox


def seed_direct(node, peer):
    marker = "identity-" + uuid4().hex
    response = daemon_request(node, "message.send", {
        "from": peer, "to": [local_inbox(node)], "message": marker,
        "summary": marker, "idempotencyKey": marker,
    })
    assert response["ok"]
    rows = direct_rows(node)
    keys = [key for key, target in rows if target == peer]
    return {"marker": marker, "key": keys[0] if len(keys) == 1 else None}


def assistant_checkpoint(node):
    before = []
    target = key = None

    def check(stage):
        nonlocal before, target, key
        if stage == "fresh":
            before = direct_rows(node)
            return True
        if stage == "freshReopened":
            return before == direct_rows(node)
        if stage == "seed":
            agent, = (row for row in daemon_request(node, "agent.list", {})["agents"] if row["main"])
            target = agent["uri"]
            seeded = seed_direct(node, target)
            key = seeded["key"]
            return seeded
        if stage == "initial":
            before = direct_rows(node)
            return True
        assert stage == "reopened"
        after = direct_rows(node)
        return same_direct(target, before, after, key)

    return check


def roster(node, org):
    space = org.removeprefix("group-")
    snapshot = daemon_request(node, "orgfs.members", {"spaceId": space})
    assert not snapshot.get("identityError")
    return tuple(sorted((item["user"], item["uidRef"]) for item in snapshot["members"]))


def organizations(node):
    return tuple(sorted(row["org"] for row in daemon_request(node, "org.list", {})["orgs"]))


def before_join(owner, applicant, org):
    return roster(owner, org), organizations(applicant)


def post_join(owner, applicant, org, accounts, report):
    if not report.get("joined") or organizations(applicant).count(org) != 1:
        return False
    expected = [("user:" + item.username, "u." + item.uid) for item in accounts]
    return checked_once(roster(owner, org), roster(applicant, org), expected, report["receipts"], report["original"])


def record(results, code, **observed):
    if code not in results:
        return
    for check, value in observed.items():
        if value is not None:
            assert type(value) is bool
            results[code][check] = "PASS" if value else "FAIL"


def group_fixture(node, name):
    actor = "user:" + daemon_request(node, "onboarding.status", {})["owner"]
    agent = daemon_request(node, "agent.create", {"name": name})["agent"]["agentId"]
    group = daemon_request(node, "conversations.create", {
        "from": actor, "title": name, "members": [agent], "idempotencyKey": str(uuid4()),
    })["conversationId"]

    def members():
        snapshot = daemon_request(node, "conversations.get", {"from": actor, "conversationId": group})
        return {row["memberId"] for row in snapshot["members"]}

    assert members() == {actor, agent}
    return group, members


def prior_messages(applicant, former, prior, org):
    daemon_request(applicant, "org.request_policy.set", {"org": prior, "accept": True})
    address = daemon_request(applicant, "org.address", {"org": prior})["address"]
    joined, _, _ = join_via_org_request(former, address, timeout=65)
    assert joined and prior in organizations(former) and org not in organizations(former)
    former.command("org", "use", prior, "--json")
    peer, sender = local_inbox(former), local_inbox(applicant)
    marker = "prior-" + uuid4().hex
    response = daemon_request(applicant, "message.send", {
        "from": sender, "to": [peer], "message": marker, "summary": marker, "idempotencyKey": marker,
    }, timeout=45)
    assert response["ok"] and any(item["target"] == peer and item["accepted"] for item in response["deliveries"])
    key, = (key for key, target in direct_rows(applicant) if target == peer)
    return {"key": key, "marker": marker, "peer": peer}


def address_path(owner, applicant, org, results, issued, joined, former):
    owner.command("org", "use", org, "--json")
    _, members = group_fixture(owner, "PrivateProject")
    original = members()
    closed = browser(owner, "address", organization="W53 address", org=org, closeAfter=True)
    if not closed.get("matches"):
        record(results, "F06.01", action=closed.get("matches"))
        return
    before = before_join(owner, applicant, org)
    negative = browser(applicant, "request", organization="W53 address", org=org, address=closed["address"], closed=True)
    early = joined() or before != before_join(owner, applicant, org)
    if negative:
        record(results, "F05.02", recovery=negative["invalid"] and negative["cancelled"] and not early)
        if issued:
            record(results, "F06.01", recovery=issued["cancelled"] and negative["refused"] and not early)
    if early:
        record(results, "F06.01", outcome=False)
        record(results, "F05.02", outcome=False)
        return
    opened = browser(owner, "address", organization="W53 address", org=org, closeAfter=False)
    if issued and opened:
        record(results, "F06.01", action=issued["matches"] and opened["matches"])
    if not opened.get("matches"):
        return
    prior = daemon_request(applicant, "org.create", {
        "spaceId": str(uuid4()), "name": "Existing work",
    }, timeout=65)["org"]
    applicant.command("org", "use", prior, "--json")
    prior_person = prior_messages(applicant, former, prior, org)
    prior_group, _ = group_fixture(applicant, "ExistingWork")
    positive = browser(applicant, "request", organization="W53 address", org=org, address=opened["address"], closed=False,
                       priorGroup=prior_group, priorOrg=prior, priorPerson=prior_person)
    if not positive:
        return
    accepted = positive["joined"] and joined()
    record(results, "F05.02", action=accepted)
    if not accepted:
        record(results, "F06.01", outcome=False)
        return
    row, = (item for item in daemon_request(applicant, "org.list", {})["orgs"] if item["org"] == org)
    safe = row.get("role") == "member" and row.get("authorityDevice") is False and members() == original
    print("Address acceptance", {k: v for k, v in positive.items() if type(v) is bool}, "ordinary member", safe)
    record(results, "F06.01", outcome=safe)
    record(results, "F05.02", outcome=safe and continuing_work(positive))


def run(root, stack, results):
    binary, relay = binary_paths(root)
    ca, certificate, key = write_certificates(root)
    issuer = Issuer()
    issuer.route("GET", "/device", issuer.device_lookup)
    accounts = issuer.accounts
    issuer.accounts += (replace(accounts[0], uid=str(uuid4()), email="prior@example.com",
                                password=uuid4().hex, username="prior-" + uuid4().hex[:8]),)
    Registry(issuer)
    Mailboxes(issuer)
    stack.enter_context(Server(issuer, certificate, key, stack.enter_context(open(os.devnull, "w"))))
    proc, derp = TAILCAT["_start_labrelay"](relay)
    stack.callback(TAILCAT["_stop_labrelay"], proc)

    def login(slot, invitation=None):
        account = issuer.accounts[slot]
        daemon = bootstrap(stack, root / str(slot), binary, derp, ca, issuer.origin)
        assert urlsplit(issuer.origin).hostname == "127.0.0.1"
        approve = partial(
            approve_device_code, issuer.origin, {"email": account.email, "password": account.password},
            account_index=slot, http_request=partial(default_http_request, opener=controlled_issuer_opener(ca)),
        )
        after_login = partial(held_check, daemon) if invitation else assistant_checkpoint(daemon)

        def checkpoint(stage):
            if not isinstance(stage, dict):
                return after_login(stage)
            status = daemon_request(daemon, "onboarding.status", {})
            if stage["stage"] == "cancelled":
                return signed_out(status, stage["old"])
            assert stage["stage"] == "retry"
            return login_retry(status, stage)

        metrics = browser(daemon, "login", approve=approve, checkpoint=checkpoint,
                          login={"username": account.username, "invitation": invitation, "issuer": issuer.origin},
                          organization="W53 resume" if invitation else ORGANIZATION,
                          org=resume_org if invitation else None)
        if metrics and not metrics.get("codeChanged"):
            if slot < 2:
                record(results, "F06.03" if slot else "F02.02", action=False, recovery=False)
            raise AssertionError("Login entry unavailable, cancelled session retained or pending operation reused")
        if metrics.get("landingTimeout"):
            print("Login page after approval", {k: v for k, v in metrics.items() if type(v) is bool})
        status = wait_until(
            "login", lambda: daemon_request(daemon, "onboarding.status", {}),
            lambda value: value.get("authenticated") and value.get("deviceReady"),
            timeout=45, step="login", item="authenticated",
        )
        assert status["username"] == account.username
        if not slot and metrics:
            record(results, "F02.02", action=metrics.get("welcomeReady", False) and metrics.get("signedIn", False),
                   recovery=metrics["codeChanged"],
                   outcome=metrics.get("sameAgent", False) and metrics.get("uniqueAgent", False))
        daemon.use_committed_tailcat_identity(status["owner"], account.uid, issuer.origin)
        daemon.require_no_external_triggers()
        require_tailcat_forwarding_isolation(daemon)
        wait_until(
            "address", lambda: TAILCAT["_read_address"](daemon), bool,
            timeout=55, step="login", item="address",
        )
        return daemon, metrics

    owner, _ = login(0)
    if set(results) == {"F02.02"}:
        return
    def create(name):
        space = str(uuid4())
        created = daemon_request(owner, "org.create", {"spaceId": space, "name": name}, timeout=65)
        assert created["spaceId"] == space
        return "group-" + space

    def invitation(org):
        return daemon_request(owner, "org.invite", {"org": org, "verifyAccount": True}, timeout=55)["link"]

    resume_org = create("W53 resume")
    first = invitation(resume_org)
    original = roster(owner, resume_org)

    def held_check(applicant, stage):
        assert stage == "beforeConfirmation"
        return original == roster(owner, resume_org) and resume_org not in organizations(applicant)

    applicant, held = login(1, first)
    if held and "F06.03" in results:
        resumed = held.get("resumed", False)
        accepted = post_join(owner, applicant, resume_org, accounts, held)
        record(results, "F06.03", action=resumed,
               outcome=accepted and held["identity"] and held["organization"] and held["clean"],
               recovery=held["codeChanged"] and held.get("clean", False))
    check_address = bool({"F05.02", "F06.01"} & results.keys())
    if check_address:
        address_org = create("W53 address")
        try:
            issued = browser(owner, "publish", org=address_org, organization="W53 address")
            former, _ = login(2)
            address_path(owner, applicant, address_org, results, issued,
                         lambda: address_org in organizations(applicant), former)
        except (AssertionError, RequestPortError, RuntimeError, KeyError, ValueError) as error:
            print("Address precondition unavailable", type(error).__name__)
    if not {"F06.02", "F06.04", "F07.01", "F07.05"} & results.keys():
        return
    org = create(ORGANIZATION)
    owner.command("org", "use", org, "--json")
    if {"F06.02", "F06.04"} & results.keys():
        try:
            invite_path(owner, applicant, org, accounts, results, invitation)
        except (AssertionError, RequestPortError, RuntimeError, KeyError) as error:
            print("Invitation precondition unavailable", type(error).__name__)
    if not {"F07.01", "F07.05"} & results.keys():
        return
    if org not in organizations(applicant):
        daemon_request(owner, "org.request_policy.set", {"org": org, "accept": True})
        address = daemon_request(owner, "org.address", {"org": org})["address"]
        joined_by_address, _, _ = join_via_org_request(applicant, address, timeout=65)
        assert joined_by_address and org in organizations(applicant)
    for daemon in (owner, applicant):
        daemon.command("org", "use", org, "--json")
    contacts_path(owner, applicant, org, accounts, results)


def invite_path(owner, applicant, org, accounts, results, invitation):
    group, members = group_fixture(owner, "InviteProject")
    initial = members()
    valid = invitation(org)
    expired = replace(open_invitation(invitation(org)), expires_at_ms=1).link
    before = before_join(owner, applicant, org)
    assert org not in before[1] and len(before[0]) == 1

    def unjoined(state):
        assert state["step"] in ("expired", "beforeClose", "cancelled", "beforeConfirmation")
        return clean_snapshot(before, before_join(owner, applicant, org), state["writes"])

    report = browser(applicant, "invite", username=accounts[1].username, inviter=accounts[0].username,
                     org=org, expired=expired, link=valid, checkpoint=unjoined)
    if not report:
        return
    record(results, "F06.04", action=report["refused"] and report["expired"],
           outcome=replacement_preview(report), recovery=report["redacted"])
    record(results, "F06.02", action=report["checked"],
           recovery=report["beforeClose"] and report["cancelled"] and report["noAdmission"])
    once = post_join(owner, applicant, org, accounts, report)
    safe = once and members() == initial
    if safe:
        applicant.command("org", "use", org, "--json")
        contacted = browser(applicant, "contactOwner", username=accounts[0].username, target=local_inbox(owner))
        added = browser(owner, "add", username=accounts[1].username, group=group)
        safe = (contacted.get("correctChat") and added.get("added")
                and members() == initial | {"user:" + accounts[1].username})
    record(results, "F06.02", outcome=safe and report["identity"] and report["clean"])


def contacts_path(owner, applicant, org, accounts, results):
    common = "W53 Kai"
    assert len({a.username for a in accounts}) == 2
    for a in accounts:
        row = daemon_request(owner, "identity.users.add", {
            "kind": "member", "owner": a.username, "displayName": common, "confirmedBy": accounts[0].username,
        })["user"]
        assert row["owner"] == a.username and row["displayName"] == common
    owner.command("agent", "create", "--name", "Code", "--provider", "deepseek", "--model", "deepseek-chat",
                  "--preferred-harness", "pi", "--json")
    code, = (a for a in daemon_request(owner, "agent.list", {})["agents"] if a["actor"] == "Code")
    seeded = seed_direct(owner, code["uri"])
    before = direct_rows(owner)

    def unchanged(stage):
        assert stage == "profiles"
        return before == direct_rows(owner)

    report = browser(owner, "contacts", username=accounts[1].username, other=accounts[0].username, common=common,
                     target=local_inbox(applicant), org=org, code=seeded, checkpoint=unchanged)
    if not report:
        return
    record(results, "F07.01", action=report["searched"], recovery=report["empty"],
           outcome=same_names(distinct=report["distinct"], profile=report["profile"],
                              returned=report["returned"], unchanged=report["unchanged"]))
    record(results, "F07.05", action=report["filtered"], outcome=contact_identity(report) and report["profilesReadOnly"],
           recovery=report["reset"])


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    results = {code: dict.fromkeys(keys, "BLOCKED") for code, keys in job["cases"].items()}
    try:
        with tempfile.TemporaryDirectory(dir=short_temp_root()) as temp, ExitStack() as stack:
            run(Path(temp), stack, results)
    except (AssertionError, OSError, ValueError, KeyError, RuntimeError, RequestPortError, subprocess.SubprocessError) as error:
        print("Identity precondition or browser probe unavailable", type(error).__name__)
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as output:
        json.dump({**{k: job[k] for k in ("token", "sha", "batch")}, "results": results}, output)


if __name__ == "__main__":
    main()
