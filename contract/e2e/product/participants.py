"""Disposable peers for the installed package. Only private stdin/stdout carry GUI handoffs.

The group setup uses the R2 issuer and relay. No account, messages or launch URLs
belong in Actions logs. Commands are limited to fixture setup, readback and faults.
"""

from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
import secrets
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

E2E = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(E2E))

from _daemon_runner import (  # noqa: E402
    IsolatedDaemon, free_tcp_endpoint, short_temp_root,
)
from _deepseek import API_KEY_ENV, MODEL, PROVIDER  # noqa: E402
from _org_network_membership_auth import load_verified_invite_accounts  # noqa: E402
from _org_network_membership_device_start import configure_and_start_daemon  # noqa: E402
from _org_network_membership_gui_bridge import (  # noqa: E402
    build_browser_child_env, start_isolated_gui_host, stop_gui_host,
)
from _org_network_membership_probes import (  # noqa: E402
    TAILCAT, daemon_request, join_via_org_request, wait_until,
)
from _tailcat_isolation import require_tailcat_forwarding_isolation  # noqa: E402
from provider import ConversationProvider  # noqa: E402

TITLE = "每周同步"


def stop(peer):
    peer.stop()
    peer.wait_stopped(60)


def serve_gui(peer, stack):
    host = start_isolated_gui_host(peer.executable, peer, base_env=peer.env, protected=set())
    stack.callback(stop_gui_host, host)
    return host.launch_url


def create_worker(peer, name):
    peer.command("agent", "create", "--name", name, "--provider", PROVIDER, "--model", MODEL,
                     "--preferred-harness", "pi", "--json")


def start_worker(peer, name, *, create=True):
    if create:
        create_worker(peer, name)
    peer.command("agent", "secret", "set", "--agent", name, "--service", PROVIDER, "--field", API_KEY_ENV,
                 "--no-validate", "--json", stdin="local-product-test-only\n")
    daemon_request(peer, "agent.secret.grant", {
        "actor": name, "grantId": "local-product", "source": "agent-private", "entryId": PROVIDER,
        "fieldName": API_KEY_ENV, "environmentNames": [API_KEY_ENV], "revision": 1,
    })
    work = peer.root / ("work-" + uuid4().hex)
    subprocess.run(["git", "init", "-q", str(work)], env=peer.env, capture_output=True, check=True, timeout=20)
    started = peer.command("agent", "start", "pi", "--name", name, "--headless", "--cwd", str(work),
                           "--provider", PROVIDER, "--model", MODEL, "--approve", "--json", timeout=100)
    assert started.get("running") is True
    return str(work)


def pair(binary, root, stack, model, relay_path, *, namesake=False):
    import mobe

    sign_in = runpy.run_path(str(E2E / "run-with-signin-stand-in.py"))
    ca, cert, key = sign_in["write_certificates"](root)
    issuer = sign_in["stand_in"]()
    if namesake:
        third = replace(issuer.accounts[0], uid=str(uuid4()), email="third@example.com",
                        password=secrets.token_urlsafe(24))
        issuer.accounts = (*issuer.accounts, third)
    stack.enter_context(sign_in["Server"](issuer, cert, key))
    accounts_file = root / "accounts.json"
    sign_in["write_accounts"](accounts_file, issuer)
    accounts = load_verified_invite_accounts({
        "MOBE_E2E_ISSUER": issuer.origin, "MOBE_E2E_CA_FILE": str(ca),
        "MOBE_E2E_ACCOUNTS_FILE": str(accounts_file),
    }, count=len(issuer.accounts))
    accounts.require_reachable()
    sidecar = str(Path(mobe.__file__).parent / "_bin" / "mobe-tailcat")
    relay, derp = TAILCAT["_start_labrelay"](str(relay_path))
    stack.callback(TAILCAT["_stop_labrelay"], relay)
    peers, people = [], []
    for index, slot in enumerate("abc" if namesake else "ab"):
        listen = free_tcp_endpoint()
        peer = IsolatedDaemon(binary, root / slot, slot, listen=listen, tailcat_forwarding=True)
        peer.env.update(build_browser_child_env(peer.root / "os"))
        peer.env.update(MOBE_OPENAI_BASE_URL=model.openai_base_url, MOBE_DAEMON_AUTOSTART="0")
        stack.callback(stop, peer)
        protected = set()
        identity = accounts.login(peer, index, sidecar, derp, protected=protected, keep_running=True)
        configure_and_start_daemon(peer, identity, listen=listen, binary=sidecar, derp=derp,
                                   issuer=issuer.origin, protected=protected)
        require_tailcat_forwarding_isolation(peer)
        peers.append(peer)
        people.append(identity)
    authority, member = peers[:2]
    space = str(uuid4())
    org = "group-" + space
    name = "首轮验收组织"
    daemon_request(authority, "org.create", {"spaceId": space, "name": name}, timeout=90)
    daemon_request(authority, "org.request_policy.set", {"org": org, "accept": True}, timeout=30)
    address = daemon_request(authority, "org.address", {"org": org})["address"]
    joined, _, _ = join_via_org_request(member, address)
    assert joined
    verify = runpy.run_path(str(E2E / "run-staging-user-dm.py"))["verify_pair"]
    uids = tuple("u." + person.user_id for person in people[:2])
    names = wait_until("two rosters", lambda: verify(peers[:2], space, name, uids), bool,
                       timeout=150, step="join", item="roster")
    assert names == tuple(p.owner for p in people[:2])
    info = dict(org=org, nameA=names[0], nameB=names[1], uidA=uids[0], uidB=uids[1])
    if namesake:
        other = str(uuid4())
        organisation = "group-" + other
        daemon_request(member, "org.create", {"spaceId": other, "name": "同名成员对照组织"}, timeout=90)
        daemon_request(member, "org.request_policy.set", {"org": organisation, "accept": True})
        address = daemon_request(member, "org.address", {"org": organisation})["address"]
        joined, _, _ = join_via_org_request(peers[2], address)
        assert joined and people[2].owner == names[0]
        info["uidC"] = "u." + people[2].user_id
        assert info["uidC"] not in uids
        wait_until("second roster", lambda: verify(peers[1:], other, "同名成员对照组织",
                   (uids[1], info["uidC"])), bool, timeout=150, step="join", item="roster")
    for peer in peers[:2]:
        peer.command("org", "use", org, "--json")
    return peers, info


def membership(peer, info, add):
    member = "user:" + info["nameB"]
    target = {"member": f"org/{info['org']}/{member}"} if add else {"memberId": member}
    daemon_request(peer, "conversations.members." + ("add" if add else "remove"), {
        "from": "user:" + info["nameA"], "conversationId": info["group"],
        "idempotencyKey": str(uuid4()), **target,
    })


def agents(peer):
    return daemon_request(peer, "agent.list", {})["agents"]


def environment(stack, *, needs_harness=True):
    binary = Path(os.environ["MOBE_BIN"])
    assert binary.samefile(Path(sys.executable).parent / "mobe")
    tools = Path(os.environ["MOBE_PRODUCT_PACKAGES"]) / "tools/bin"
    os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
    if needs_harness and not (tools / "pi").is_file():
        raise FileNotFoundError("test harness")
    model = stack.enter_context(ConversationProvider(reply_to_harness_requests=True))
    return binary, tools, model


def paired_group(root, stack, binary, tools, model, *, running=True, namesake=False):
    peers, info = pair(binary, root, stack, model, tools / "mobe-tailcat-labrelay", namesake=namesake)
    peer = peers[0]
    if running:
        start_worker(peer, "Code")
    else:
        peer.command("agent", "create", "--name", "Code", "--json")
    info["agent"] = next(a["agentId"] for a in agents(peer) if a["actor"] == "Code")
    info["group"] = peer.command("message", "group", "create", "--title", TITLE, "--member", "Code",
                                 "--json")["conversationId"]
    return peers, info


def main(setup):
    channel = sys.stdout
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(2))
    signal.alarm(780)
    with redirect_stdout(sys.stderr), ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="pr-", dir=short_temp_root())))
        info, control = setup(sys.argv[1], root, stack)
        print(json.dumps(info), file=channel, flush=True)
        for line in sys.stdin:
            print(json.dumps(control(line.strip())), file=channel, flush=True)
