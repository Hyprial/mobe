"""#3176 product evidence. The fake issuer and relay are local and disposable.
Two isolated accounts exercise the installed CLI, daemon and browser. A
cancelled review cannot establish the post-join guarantees in F06.02.
F07.01 keeps its outcome blocked without a same-name pair. F05.02 and
F06.01 require independent UI evidence for the organization address.
Directory setup via the daemon never supplies that evidence.
"""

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


def browser(daemon, phase, *, approve=None, **inputs):
    request = {"phase": phase, "root": str(daemon.root), "organization": ORGANIZATION, **inputs}
    try:
        with subprocess.Popen(
            ["node", "gui/tests/acceptance/product/identity.mjs"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", cwd=BASE,
        ) as proc:
            timer = Timer(210, proc.kill)
            timer.start()
            try:
                with proc.stdin:
                    json.dump(request, proc.stdin)
                if approve is not None:
                    challenge = json.loads(proc.stdout.readline())
                    approve(challenge["userCode"])
                output = proc.stdout.read()
                if proc.wait() != 0:
                    print("Identity browser failed", phase)
                    return {}
                return json.loads(output)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
    except (BrokenPipeError, json.JSONDecodeError) as error:
        print("Identity browser unavailable", phase, type(error).__name__)
        return {}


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


def address_path(owner, applicant, org, results, issued, joined):
    owner.command("org", "use", org, "--json")
    _, members = group_fixture(owner, "PrivateProject")
    original = members()
    closed = browser(owner, "address", org=org, closeAfter=True)
    if not closed.get("matches"):
        record(results, "F06.01", action=closed.get("matches"))
        return
    negative = browser(applicant, "request", address=closed["address"], closed=True)
    early = joined()
    if negative:
        record(results, "F05.02", recovery=negative["invalid"] and negative["cancelled"] and not early)
        if issued:
            record(results, "F06.01", recovery=issued["cancelled"] and negative["refused"] and not early)
    if early:
        record(results, "F06.01", outcome=False)
        record(results, "F05.02", outcome=False)
        return
    opened = browser(owner, "address", org=org, closeAfter=False)
    if issued and opened:
        record(results, "F06.01", action=issued["matches"] and opened["matches"])
    if not opened.get("matches"):
        return
    prior = daemon_request(applicant, "org.create", {
        "spaceId": str(uuid4()), "name": "Existing work",
    }, timeout=65)["org"]
    applicant.command("org", "use", prior, "--json")
    prior_group, _ = group_fixture(applicant, "ExistingWork")
    positive = browser(applicant, "request", address=opened["address"], closed=False,
                       priorGroup=prior_group, priorOrg=prior)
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
    record(results, "F05.02", outcome=safe and positive["stayed"] and positive["preserved"])


def run(root, stack, results):
    binary, relay = binary_paths(root)
    ca, certificate, key = write_certificates(root)
    issuer = Issuer()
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
        metrics = browser(daemon, "login", approve=approve,
                          login={"username": account.username, "invitation": invitation})
        if metrics.get("landingTimeout"):
            print("Login page after approval", {k: v for k, v in metrics.items() if type(v) is bool})
        status = wait_until(
            "login", lambda: daemon_request(daemon, "onboarding.status", {}),
            lambda value: value.get("authenticated") and value.get("deviceReady"),
            timeout=45, step="login", item="authenticated",
        )
        assert status["username"] == account.username
        if not slot and metrics:
            record(results, "F02.02", action=metrics.get("signedIn", False), recovery=metrics["codeChanged"],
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
    space = str(uuid4())
    org = "group-" + space
    created = daemon_request(owner, "org.create", {"spaceId": space, "name": ORGANIZATION}, timeout=65)
    assert created["spaceId"] == space

    def invitation():
        return daemon_request(owner, "org.invite", {"org": org, "verifyAccount": True}, timeout=55)["link"]

    check_address = bool({"F05.02", "F06.01"} & results.keys())
    issued = browser(owner, "publish", org=org) if check_address else {}
    first = issued.get("link") or invitation()
    applicant, held = login(1, first)

    def joined():
        return any(row["org"] == org for row in daemon_request(applicant, "org.list", {})["orgs"])

    early = joined()
    if held:
        record(results, "F06.03", action=held.get("resumed", False),
               outcome=held.get("identity", False) and held.get("organization", False) and not early,
               recovery=held["codeChanged"] and not early)
    if early:
        record(results, "F06.01", outcome=False)
        return
    if {"F06.02", "F06.04"} & results.keys():
        valid = invitation()
        expired = replace(open_invitation(first), expires_at_ms=1).link
        report = browser(applicant, "invite", username=issuer.accounts[1].username, inviter=issuer.accounts[0].username,
                         expired=expired, link=valid)
        if report:
            unchanged = report["noWrite"] and not joined()
            record(results, "F06.02", action=report["checked"],
                   outcome=False if not (report["named"] and report["account"]) else None, recovery=unchanged)
            record(results, "F06.04", action=report["refused"] and report["expired"],
                   outcome=report["valid"] and report["named"] and unchanged, recovery=report["redacted"])

    if check_address:
        try:
            address_path(owner, applicant, org, results, issued, joined)
        except (AssertionError, RequestPortError, RuntimeError, KeyError) as error:
            print("Address precondition unavailable", type(error).__name__)
    if not {"F07.01", "F07.05"} & results.keys():
        return
    if not joined():
        daemon_request(owner, "org.request_policy.set", {"org": org, "accept": True})
        address = daemon_request(owner, "org.address", {"org": org})["address"]
        joined_by_address, _, _ = join_via_org_request(applicant, address, timeout=65)
        assert joined_by_address and joined()
    for daemon in (owner, applicant):
        daemon.command("org", "use", org, "--json")
    owner.command("agent", "create", "--name", "Code", "--provider", "deepseek", "--model", "deepseek-chat",
                  "--preferred-harness", "pi", "--json")
    report = browser(owner, "contacts", username=issuer.accounts[1].username)
    if not report:
        return
    record(results, "F07.01", action=report["searched"], recovery=report.get("empty"))
    record(results, "F07.05", action=report["filtered"], outcome=report["correctChat"], recovery=report.get("reset"))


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
