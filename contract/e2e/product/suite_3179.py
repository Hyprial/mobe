"""Local Agent setup, fault injection and cross-account readback."""

from contextlib import ExitStack
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
from uuid import uuid4

from participants import (
    API_KEY_ENV, E2E, PROVIDER, IsolatedDaemon, agents, build_browser_child_env, create_worker, daemon_request,
    environment, free_tcp_endpoint, main, membership, paired_group, serve_gui, start_worker, stop,
)
from _daemon_runner import E2E_TEST_ISSUER, E2E_TEST_OWNER, paired_user_id
from _model_gateway_fixture import MODEL, UPSTREAM, IsolatedMagpie, add_local_provider, guard_role
from tests.support.gui_home import prepare_ready_home


def enable_proposals(model):
    original = model.turn
    pattern = re.compile(r"请创建 Agent ([\w-]+)，职责是([^，]+)，资料路径为 (.+?)，请先给出方案。")

    def propose(body):
        current, answer = original(body)
        for row in reversed(current["messages"]):
            if row.get("role") not in {"user", "tool"}:
                continue
            match = pattern.search(json.dumps(row.get("content"), ensure_ascii=False))
            if match:
                name, duty, path = match.groups()
                answer = f"待确认方案：创建 Agent {name}\n职责：{duty}\n资料路径：{path}\n确认创建后才会执行。"
                break
        return current, answer

    model.turn = propose


def start_profile(peer, name):
    peer.command("agent", "create", "--name", name, "--preferred-harness", "pi", "--json")
    cell = daemon_request(peer, "agent.cell.get", {"name": name})["cell"]
    daemon_request(peer, "agent.cell.update", {
        "name": name, "expectedRevision": cell["revision"], "members": cell["members"],
        "params": {**cell["params"], "responsibility": "核对资料"},
    })
    status = daemon_request(peer, "agent.model.status", {"name": name})
    assert status["binding"] is None
    target = {"name": name, "member": status["member"]}
    saved = daemon_request(peer, "agent.model.configure", {
        **target, "operationId": str(uuid4()), "expectedBindingRevision": 0,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": "pi", "mode": "headless", "model": f"{UPSTREAM}/{MODEL}"},
    })
    assert saved["binding"] and daemon_request(peer, "agent.model.status", target)["binding"] == saved["binding"]
    peer.command("agent", "secret", "set", "--agent", name, "--service", PROVIDER, "--field", API_KEY_ENV,
                 "--no-validate", "--json", stdin="local-product-test-only\n")
    daemon_request(peer, "agent.secret.grant", {
        "actor": name, "grantId": "local-product", "source": "agent-private", "entryId": PROVIDER,
        "fieldName": API_KEY_ENV, "environmentNames": [API_KEY_ENV], "revision": 1,
    })
    work = peer.root / "work-profile"
    subprocess.run(["git", "init", "-q", str(work)], env=peer.env, capture_output=True, check=True, timeout=20)
    started = peer.command("agent", "start", "pi", "--name", name, "--headless", "--cwd", str(work),
                           "--approve", "--json", timeout=100)
    assert started["running"]
    return str(work), target


def local_daemon(binary, root, stack, model, tools, mode, owner=E2E_TEST_OWNER, *, configure=None):
    ready = prepare_ready_home(root / "home", state_dir=root / "state", owner=owner,
                               user_id=paired_user_id(owner), issuer=E2E_TEST_ISSUER)
    peer = IsolatedDaemon(binary, root, ready.node_id, committed_test_identity=owner == E2E_TEST_OWNER)
    if owner != E2E_TEST_OWNER:
        peer.env.update(MOBE_OWNER=owner, MOBE_USER_ID=paired_user_id(owner))
    peer.env.update(build_browser_child_env(root / "os"))
    peer.env.update(MOBE_OPENAI_BASE_URL=model.openai_base_url, MOBE_DAEMON_AUTOSTART="0")
    if mode == "missing":
        peer.env["PATH"] = str(root / "empty-tools")
    if mode == "platform":
        worker = E2E / "run-four-lark-adapters.py"
        peer.env["MOBE_LARK_WORKER_COMMAND"] = json.dumps([sys.executable, str(worker), "--fake-worker"])
        runpy.run_path(str(worker))["add_adapter"](peer, root, "e2e007-fake-lark-1", 1)
    if mode in {"main", "create", "draft", "profile", "access", "fresh", "editor"}:
        gateway = str(tools / "magpie")
        guard_role(peer.env, root, gateway, int(free_tcp_endpoint().rsplit(":", 1)[1]))
        magpie = IsolatedMagpie(gateway, peer.env, root / "magpie.log")
        stack.callback(magpie.stop)
        magpie.start()
        if mode != "draft":
            add_local_provider(magpie, model.openai_base_url, "local-product-test-only")
            magpie.require_safe()
            if configure:
                configure(magpie, model)
    if mode == "create":
        enable_proposals(model)
        peer.use_test_org_registry()
    stack.callback(stop, peer)
    peer.start()
    return peer


def setup(mode, root, stack):
    binary, tools, model = environment(stack)
    info = {}
    if mode == "scope":
        peers, info = paired_group(root, stack, binary, tools, model)
        peer = peers[0]
        start_worker(peers[1], "Review")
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
        if mode == "access":
            info["url"] = model.openai_base_url
            info["model"] = MODEL
            info["provider"] = UPSTREAM
        if mode == "fresh":
            info["main"] = next(row["actor"] for row in agents(peer) if row.get("main"))
        if mode == "editor":
            peer.command("agent", "create", "--name", "Code", "--preferred-harness", "pi", "--json")
        if mode == "edges":
            create_worker(peer, "Code")
            cell = daemon_request(peer, "agent.cell.get", {"name": "Code"})["cell"]
            daemon_request(peer, "agent.cell.update", {
                "name": "Code", "expectedRevision": cell["revision"],
                "members": [*cell["members"], {"ref": "review", "role": "harness"}],
                "params": cell["params"],
            })
        if mode in {"worker", "lifecycle"}:
            name = "Code"
            create_worker(peer, name)
            info["workspace"] = start_worker(peer, name, create=False)
        if mode == "profile":
            info["workspace"], target = start_profile(peer, "Code")
            marker = Path(info["workspace"]) / "资料.txt"
            content = uuid4().bytes
            marker.write_bytes(content)
        if mode == "lifecycle":
            start_worker(peer, "Review")
        if mode in {"main", "create", "main-toggle"}:
            assistant = next(row for row in agents(peer) if row.get("main"))
            info["main"] = assistant["actor"]
            info["defaultWorkspace"] = assistant["cwd"]
            info["workspace"] = start_worker(peer, info["main"], create=False)
        if mode == "main-toggle":
            other = local_daemon(binary, root / "other", stack, model, tools, mode, owner="e2e-other")
            peers.append(other)
            assistant = next(row for row in agents(other) if row.get("main"))
            start_worker(other, assistant["actor"], create=False)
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
        if mode == "profile" and op == "binding":
            return daemon_request(peer, "agent.model.status", target)
        if mode == "create" and op == "duty":
            return daemon_request(peer, "agent.cell.get", {"name": "Notes"})["cell"]["params"]["responsibility"]
        if op == "restart" and mode == "lifecycle":
            old = peer.ps()["daemon"]["epoch"]
            gui.close()
            stop(peer)
            peer.start()
            assert peer.ps()["daemon"]["epoch"] != old
            return serve_gui(peer, gui)
        if mode == "create" and op in {"disconnect-folder", "restore-folder"}:
            folder = Path(info["folder"])
            unavailable = root / "unavailable"
            if op == "disconnect-folder":
                folder.rename(unavailable)
            elif unavailable.exists():
                unavailable.rename(folder)
            return folder.is_dir()
        if mode == "editor" and op == "advance-revision":
            cell = daemon_request(peer, "agent.cell.get", {"name": "Code"})["cell"]
            return daemon_request(peer, "agent.cell.update", {
                "name": "Code", "expectedRevision": cell["revision"], "members": cell["members"],
                "params": {**cell["params"], "responsibility": "独立修订"},
            })["revision"]
        if mode == "editor" and op == "model":
            return daemon_request(peer, "agent.model.status", {"name": "Code"})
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
        if mode == "main-toggle" and op == "other-main":
            return next(row for row in agents(peers[1]) if row.get("main"))
        if op == "state":
            return agents(peer)
        if op == "cell":
            return daemon_request(peer, "agent.cell.get", {"name": info.get("main", "Code")})["cell"]
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
