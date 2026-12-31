"""Isolated accounts, workspace failures and independent reads for #3330."""

from threading import Event
from uuid import uuid4

from participants import (
    TITLE, agents, create_worker, daemon_request, environment, main, pair, serve_gui, start_worker,
)
from suite_3179 import local_daemon, setup as creation_setup, start_profile
from _model_gateway_fixture import UPSTREAM


def second_provider(gateway, model):
    name = "mobe-e2e-second"
    if not gateway.presets or name in gateway.presets:
        raise ValueError("expected a synthetic provider")
    added = gateway.cli("provider", "add", name, f"url={model.openai_base_url}",
                        "key=second-product-test-only", "models=e2e-other")
    added.check_returncode()
    gateway.expect(name, model.port)
    gateway.require_safe()


def handoff(peer):
    cell = daemon_request(peer, "agent.cell.get", {"name": "Code"})["cell"]
    lead, = [m["ref"] for m in cell["members"] if m["role"] == "harness"]
    daemon_request(peer, "agent.cell.update", {
        "name": "Code", "expectedRevision": cell["revision"],
        "members": [*cell["members"], {"ref": "review", "role": "harness"},
                    {"ref": "backup", "role": "harness"}],
        "params": {**cell["params"], "cell.entry": lead,
                   "cell.connections": [{"from": lead, "to": "review", "on": "done"}]},
    })
    return lead


def validation_entry(peer):
    lead = handoff(peer)
    target = {"name": "Code", "member": lead}
    status = daemon_request(peer, "agent.model.status", target)
    if status["binding"] is None:
        status = daemon_request(peer, "agent.model.configure", {
            **target, "operationId": str(uuid4()), "expectedBindingRevision": 0,
            "expectedCellRevision": status["cell"]["revision"],
            "configuration": {"harness": "pi", "model": f"{UPSTREAM}/e2e-model"},
        })
    assert status["binding"]["bindingRef"]
    return lead


def share_worker(peer, org):
    start_worker(peer, "Code")
    shared = org.removeprefix("group-")
    memberships = daemon_request(peer, "agent.org.list", {"name": "Code"})["orgs"]
    assert any(row["spaceId"] == shared for row in memberships)
    for row in memberships:
        wanted = row["spaceId"] == shared
        if row["listed"] != wanted:
            action = "add" if wanted else "remove"
            daemon_request(peer, f"agent.org.{action}", {"name": "Code", "org": row["spaceId"]})


def setup(mode, root, stack):
    if mode == "create":
        return creation_setup("create", root, stack)
    binary, tools, model = environment(stack)
    block, entered, release = Event(), Event(), Event()
    original = model.turn

    def turn(body):
        current, text = original(body)
        if mode == "manual" and "请帮我建群" in str(current["messages"]):
            text = "无法代办建群，请手动创建群聊"
        if block.is_set():
            entered.set()
            if not release.wait(75):
                raise TimeoutError("test turn not released")
        return current, text

    model.turn = turn
    if mode in {"manual", "delete", "isolation"}:
        peers, info = pair(binary, root, stack, model, tools / "mobe-tailcat-labrelay")
        peer = peers[0]
        info["main"] = next(row["actor"] for row in agents(peer) if row.get("main"))
        if mode == "isolation":
            info["localOrgs"] = []
            for member in peers:
                space = str(uuid4())
                daemon_request(member, "org.create", {"spaceId": space, "name": "本机对照组织"})
                info["localOrgs"].append("group-" + space)
            share_worker(peer, info["org"])
        elif mode == "manual":
            start_worker(peer, info["main"], create=False)
        else:
            info["workspace"] = start_worker(peer, "Code")
            info["group"] = peer.command("message", "group", "create", "--title", TITLE,
                                         "--member", "Code", "--json")["conversationId"]
            stack.callback(release.set)
    else:
        info = {}
        configure = second_provider if mode == "models" else None
        profile = "create" if mode in {"edit", "conflict"} else "main"
        peer = local_daemon(binary, root, stack, model, tools, profile, configure=configure)
        if mode == "accounts":
            daemon_request(peer, "user.provider.login", {
                "provider": UPSTREAM, "kind": "api-key", "secret": "second-product-test-only",
            })
            info["workspace"], target = start_profile(peer, "Code")
        elif mode in {"edit", "conflict", "validation", "single", "handoff"}:
            create_worker(peer, "Code")
            if mode in {"validation", "conflict"}:
                create_worker(peer, "Other")
            if mode == "validation":
                info["lead"] = validation_entry(peer)
            if mode == "handoff":
                info["lead"] = handoff(peer)
            if mode in {"edit", "conflict"}:
                spaces = []
                for label in ("测试一组", "测试二组"):
                    spaces.append(str(uuid4()))
                    daemon_request(peer, "org.create", {"spaceId": spaces[-1], "name": label})
                info["spaces"] = spaces
                if mode == "conflict":
                    for owner, space in zip(("Code", "Other"), spaces, strict=True):
                        for candidate in spaces:
                            action = "add" if space == candidate else "remove"
                            daemon_request(peer, f"agent.org.{action}", {"name": owner, "org": candidate})
            if mode == "edit":
                start_worker(peer, "Code", create=False)
        else:
            assert mode == "models"
        folder = root / "materials"
        folder.mkdir()
        info.update(folder=str(folder), missing=str(root / "missing" / "unavailable"))
    info["urls"] = [serve_gui(member, stack) for member in (peers if mode == "isolation" else [peer])]

    def control(op):
        if op == "state":
            return agents(peer)
        if op == "directory" and mode in {"edit", "conflict", "isolation"}:
            nodes = peers if mode == "isolation" else [peer]
            return [daemon_request(node, "targets", {"kind": "agent"}) for node in nodes]
        if op == "other-cell" and mode == "conflict":
            return daemon_request(peer, "agent.cell.get", {"name": "Other"})["cell"]
        if op == "listings" and mode == "conflict":
            return [daemon_request(peer, "agent.org.list", {"name": name}) for name in ("Code", "Other")]
        if op == "requests":
            return len(model.requests)
        if op == "cell":
            return daemon_request(peer, "agent.cell.get", {"name": "Code"})["cell"]
        if op == "binding" and mode == "validation":
            return daemon_request(peer, "agent.model.status", {"name": "Code", "member": info["lead"]})
        if op == "second" and mode == "conflict":
            return serve_gui(peer, stack)
        if mode == "delete":
            if op.startswith("history:"):
                return daemon_request(peer, "conversations.history", {
                    "from": "user:" + info["uidA"], "conversationId": op.removeprefix("history:"), "limit": 100,
                })
            if op == "hold":
                block.set()
                return True
            if op == "busy":
                return entered.is_set() and not release.is_set()
            if op == "release":
                block.clear()
                release.set()
                return True
            if op == "roster":
                result = daemon_request(peer, "conversations.get", {
                    "from": "user:" + info["uidA"], "conversationId": info["group"],
                })
                return sorted(row["memberId"] for row in result["members"])
        if mode == "accounts" and op == "binding":
            return daemon_request(peer, "agent.model.status", target)
        if op == "access" and mode in {"accounts", "models"}:
            return daemon_request(peer, "user.provider.list", {}, timeout=45)["providers"]
        if mode == "models":
            if op == "disable":
                daemon_request(peer, "user.provider.setEnabled", {
                    "provider": UPSTREAM, "scope": "provider", "enabled": False,
                })
                return True
            if op == "selected":
                return daemon_request(peer, "agent.cell.get", {"name": "Choice"})["cell"]
            if op == "entry-binding":
                cell = daemon_request(peer, "agent.cell.get", {"name": "Choice"})["cell"]
                entry = cell["params"].get("cell.entry")
                if not entry:
                    entry, = [m["ref"] for m in cell["members"] if m["role"] == "harness"]
                return daemon_request(peer, "agent.model.status", {"name": "Choice", "member": entry})
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
