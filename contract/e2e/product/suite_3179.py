"""Local Agent setup, fault injection and cross-account readback."""

from contextlib import ExitStack
import json
from pathlib import Path
import runpy
import sys
from uuid import uuid4

from participants import (
    E2E, IsolatedDaemon, agents, build_browser_child_env, create_worker, daemon_request,
    environment, free_tcp_endpoint, main, membership, paired_group, serve_gui, start_worker, stop,
)
from _daemon_runner import E2E_TEST_ISSUER, E2E_TEST_OWNER, paired_user_id
from _model_gateway_fixture import IsolatedMagpie, add_local_provider, guard_role
from tests.support.gui_home import prepare_ready_home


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
        if mode in {"worker", "profile", "lifecycle"}:
            name = "Code"
            create_worker(peer, name)
            if mode == "profile":
                cell = daemon_request(peer, "agent.cell.get", {"name": name})["cell"]
                daemon_request(peer, "agent.cell.update", {
                    "name": name, "expectedRevision": cell["revision"], "members": cell["members"],
                    "params": {**cell["params"], "responsibility": "核对资料"},
                })
            info["workspace"] = start_worker(peer, name, create=False)
        if mode == "profile":
            marker = Path(info["workspace"]) / "资料.txt"
            content = uuid4().bytes
            marker.write_bytes(content)
        if mode == "lifecycle":
            start_worker(peer, "Review")
        if mode in {"main", "create"}:
            assistant = next(row for row in agents(peer) if row.get("main"))
            info["main"] = assistant["actor"]
            info["defaultWorkspace"] = assistant["cwd"]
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
        if op == "cell":
            return daemon_request(peer, "agent.cell.get", {"name": info.get("main", "Code")})["cell"]
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
