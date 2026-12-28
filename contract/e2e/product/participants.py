"""Disposable peers for the installed package. Only private stdin/stdout carry GUI handoffs.

The group setup uses the R2 issuer and relay. No account, messages or launch URLs
belong in Actions logs. Commands are limited to fixture setup, readback and faults.
"""

from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

E2E = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(E2E))

from _daemon_runner import (  # noqa: E402
    E2E_TEST_ISSUER, E2E_TEST_OWNER, IsolatedDaemon, free_tcp_endpoint, paired_user_id, short_temp_root,
)
from _deepseek import API_KEY_ENV, MODEL, PROVIDER  # noqa: E402
from _model_gateway_fixture import IsolatedMagpie, add_local_provider, guard_role  # noqa: E402
from _org_network_membership_auth import load_verified_invite_accounts  # noqa: E402
from _org_network_membership_device_start import configure_and_start_daemon  # noqa: E402
from _org_network_membership_gui_bridge import (  # noqa: E402
    build_browser_child_env, start_isolated_gui_host, stop_gui_host,
)
from _org_network_membership_probes import (  # noqa: E402
    TAILCAT, daemon_request, join_via_org_request, wait_until,
)
from _org_network_membership_topology import remove_preview_and_confirm  # noqa: E402
from _tailcat_isolation import require_tailcat_forwarding_isolation  # noqa: E402
from provider import ConversationProvider  # noqa: E402
from tests.support.gui_home import prepare_ready_home  # noqa: E402

TITLE = "每周同步"


def stop(peer):
    peer.stop()
    peer.wait_stopped(60)


def serve_gui(peer, stack):
    host = start_isolated_gui_host(peer.executable, peer, base_env=peer.env, protected=set())
    stack.callback(stop_gui_host, host)
    return host.launch_url


def start_worker(peer, name, *, create=True, profile=False):
    if create:
        peer.command("agent", "create", "--name", name, "--provider", PROVIDER, "--model", MODEL,
                     "--preferred-harness", "pi", "--json")
    if profile:
        cell = daemon_request(peer, "agent.cell.get", {"name": name})["cell"]
        daemon_request(peer, "agent.cell.update", {
            "name": name, "expectedRevision": cell["revision"], "members": cell["members"],
            "params": {**cell["params"], "responsibility": "核对资料"},
        })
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


def local_daemon(binary, root, stack, model, tools, mode):
    ready = prepare_ready_home(root / "home", state_dir=root / "state", owner=E2E_TEST_OWNER,
                               user_id=paired_user_id(E2E_TEST_OWNER), issuer=E2E_TEST_ISSUER)
    peer = IsolatedDaemon(binary, root, ready.node_id, committed_test_identity=True)
    peer.env.update(build_browser_child_env(root / "os"))
    peer.env.update(MOBE_OPENAI_BASE_URL=model.openai_base_url, MOBE_DAEMON_AUTOSTART="0")
    if mode == "platform":
        worker = E2E / "run-four-lark-adapters.py"
        peer.env["MOBE_LARK_WORKER_COMMAND"] = json.dumps([sys.executable, str(worker), "--fake-worker"])
        runpy.run_path(str(worker))["add_adapter"](peer, root, "e2e007-fake-lark-1", 1)
    if mode in {"main", "create", "draft"}:
        gateway = str(tools / "magpie")
        guard_role(peer.env, root, gateway, int(free_tcp_endpoint().rsplit(":", 1)[1]))
        magpie = IsolatedMagpie(gateway, peer.env, root / "magpie.log")
        stack.callback(magpie.stop)
        magpie.start()
        if mode != "draft":
            add_local_provider(magpie, model.openai_base_url, "local-product-test-only")
            magpie.require_safe()
    if mode == "create":
        peer.use_test_org_registry()
    stack.callback(stop, peer)
    peer.start()
    return peer


def pair(binary, root, stack, model, relay_path):
    import mobe

    sign_in = runpy.run_path(str(E2E / "run-with-signin-stand-in.py"))
    ca, cert, key = sign_in["write_certificates"](root)
    issuer = sign_in["stand_in"]()
    stack.enter_context(sign_in["Server"](issuer, cert, key))
    accounts_file = root / "accounts.json"
    sign_in["write_accounts"](accounts_file, issuer)
    accounts = load_verified_invite_accounts({
        "MOBE_E2E_ISSUER": issuer.origin, "MOBE_E2E_CA_FILE": str(ca),
        "MOBE_E2E_ACCOUNTS_FILE": str(accounts_file),
    }, count=2)
    accounts.require_reachable()
    sidecar = str(Path(mobe.__file__).parent / "_bin" / "mobe-tailcat")
    relay, derp = TAILCAT["_start_labrelay"](str(relay_path))
    stack.callback(TAILCAT["_stop_labrelay"], relay)
    peers, people = [], []
    for index, slot in enumerate("ab"):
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
    authority, member = peers
    space = str(uuid4())
    org = "group-" + space
    name = "首轮验收组织"
    daemon_request(authority, "org.create", {"spaceId": space, "name": name}, timeout=90)
    daemon_request(authority, "org.request_policy.set", {"org": org, "accept": True}, timeout=30)
    address = daemon_request(authority, "org.address", {"org": org})["address"]
    joined, _, _ = join_via_org_request(member, address)
    assert joined
    verify = runpy.run_path(str(E2E / "run-staging-user-dm.py"))["verify_pair"]
    uids = tuple("u." + person.user_id for person in people)
    names = wait_until("two rosters", lambda: verify(peers, space, name, uids), bool,
                       timeout=150, step="join", item="roster")
    assert names == tuple(p.owner for p in people)
    for peer in peers:
        peer.command("org", "use", org, "--json")
    return peers, dict(org=org, nameA=names[0], nameB=names[1], uidA=uids[0], uidB=uids[1])


def membership(peer, info, add):
    member = "user:" + info["nameB"]
    target = {"member": f"org/{info['org']}/{member}"} if add else {"memberId": member}
    daemon_request(peer, "conversations.members." + ("add" if add else "remove"), {
        "from": "user:" + info["nameA"], "conversationId": info["group"],
        "idempotencyKey": str(uuid4()), **target,
    })


def agents(peer):
    return daemon_request(peer, "agent.list", {})["agents"]


def setup(mode, root, stack):
    binary = Path(os.environ["MOBE_BIN"])
    assert binary.samefile(Path(sys.executable).parent / "mobe")
    tools = Path(os.environ["MOBE_PRODUCT_PACKAGES"]) / "tools/bin"
    os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
    if mode != "direct" and not (tools / "pi").is_file():
        raise FileNotFoundError("test harness")
    model = stack.enter_context(ConversationProvider(reply_to_harness_requests=True))
    info = {}
    if mode in {"direct", "questions", "membership", "scope"}:
        peers, info = pair(binary, root, stack, model, tools / "mobe-tailcat-labrelay")
        peer = peers[0]
        if mode != "direct":
            start_worker(peer, "Code")
        else:
            peer.command("agent", "create", "--name", "Code", "--json")
        info["agent"] = next(a["agentId"] for a in agents(peer) if a["actor"] == "Code")
        info["group"] = peer.command("message", "group", "create", "--title", TITLE, "--member", "Code",
                                     "--json")["conversationId"]
        if mode == "scope":
            start_worker(peers[1], "Review")
        if mode in {"questions", "scope"}:
            membership(peer, info, True)
    else:
        peer = local_daemon(binary, root, stack, model, tools, mode)
        peers = [peer]
        if mode == "platform":
            peer.command("agent", "create", "--name", "Code", "--json")
            adapter = "e2e007-fake-lark-1"
            cell = daemon_request(peer, "agent.cell.get", {"name": "Code"})["cell"]
            members = {**cell["params"].get("cell.members", {}), adapter: {"adapter": adapter}}
            daemon_request(peer, "agent.cell.update", {
                "name": "Code", "expectedRevision": cell["revision"],
                "members": [*cell["members"], {"ref": adapter, "role": "adapter"}],
                "params": {**cell["params"], "cell.members": members},
            })
        if mode in {"worker", "profile", "lifecycle"}:
            info["workspace"] = start_worker(peer, "Code", profile=mode == "profile")
        if mode == "profile":
            marker = Path(info["workspace"]) / "资料.txt"
            content = uuid4().bytes
            marker.write_bytes(content)
        if mode == "lifecycle":
            start_worker(peer, "Review")
        if mode in {"main", "create"}:
            main = next(row for row in agents(peer) if row.get("main"))
            info["main"] = main["actor"]
            info["defaultWorkspace"] = main["cwd"]
            info["workspace"] = start_worker(peer, info["main"], create=False)
        if mode in {"draft", "create"}:
            info["url"] = model.openai_base_url
            info["folder"] = str(root / "materials")
            Path(info["folder"]).mkdir()
            info["repaired"] = str(root / "repaired")
            Path(info["repaired"]).mkdir()
            blocked = root / "restricted"
            blocked.mkdir(mode=0o000)
            stack.callback(blocked.chmod, 0o700)
            info["restricted"] = str(blocked)
        if mode == "create":
            daemon_request(peer, "org.create", {"spaceId": str(uuid4()), "name": "首轮验收组织"})
    gui = stack.enter_context(ExitStack())
    info["urls"] = [serve_gui(p, gui) for p in peers]

    def control(op):
        if op == "restart" and mode == "lifecycle":
            old = peer.ps()["daemon"]["epoch"]
            gui.close()
            stop(peer)
            peer.start()
            assert peer.ps()["daemon"]["epoch"] != old
            return serve_gui(peer, gui)
        if op == "revoke" and mode == "direct":
            remove_preview_and_confirm(peer, info["org"], info["nameB"], step="direct", retry_on_timeout=False)
            return True
        if op in ("remove", "add") and mode in {"questions", "membership"}:
            membership(peer, info, op == "add")
            return True
        if mode == "create" and op in {"disconnect-folder", "restore-folder"}:
            folder = Path(info["folder"])
            unavailable = root / "unavailable"
            if op == "disconnect-folder":
                folder.rename(unavailable)
            elif unavailable.exists():
                unavailable.rename(folder)
            return folder.is_dir()
        if op == "access":
            return daemon_request(peer, "user.provider.list", {}, timeout=45)["providers"]
        if mode == "profile" and op == "files":
            return marker.is_file() and not marker.is_symlink() and marker.read_bytes() == content
        if mode == "profile" and op == "grants":
            return daemon_request(peer, "agent.secret.list", {"actor": "Code"})["grants"]
        if mode == "scope" and op == "other":
            return agents(peers[1])
        if mode == "scope" and op == "org":
            return daemon_request(peer, "agent.org.list", {"name": info["agent"]})["orgs"]
        if op == "state":
            return agents(peer)
        if op == "requests":
            return len(model.requests)
        if op == "cell":
            return daemon_request(peer, "agent.cell.get", {"name": info.get("main", "Code")})["cell"]
        raise ValueError("unknown fixture command")

    return info, control


def main():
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


if __name__ == "__main__":
    main()
