"""G23. Transfer a disposable organization's managing device, then replay the old removal intent."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time


TITLE = "管理设备变更"


def _require_fixture(root, nodes, names):
    from _daemon_runner import IsolatedDaemon, short_temp_root
    from _tailcat_isolation import require_tailcat_forwarding_isolation

    if not __debug__ or root.resolve().parent != short_temp_root().resolve() or root.is_symlink():
        raise ValueError("expected a disposable test directory with assertions enabled")
    if len(nodes) != 2 or len(names) != 2 or len(set(names)) != 2:
        raise ValueError("expected two disposable accounts")
    for node, name, label in zip(nodes, names, ("owner", "member"), strict=True):
        path = root / label
        if not isinstance(node, IsolatedDaemon) or node.root != path or node.gossip:
            raise ValueError("expected isolated owner and member daemons")
        for relative in ("", "home", "state", "state/daemon.sock"):
            if (path / relative).resolve(strict=True) != root.resolve() / label / relative:
                raise ValueError("test daemon path escaped its root")
        expected = {
            "MOBE_HOME": str(path / "home"), "HARNESS_STATE_DIR": str(path / "state"),
            "MOBE_DAEMON_AUTOSTART": "0", "MOBE_SERVICE_AUTOINSTALL": "0", "MOBE_NODE_ID": node.node_id,
        }
        if not node.node_id or any(node.env.get(key) != value for key, value in expected.items()):
            raise ValueError("unexpected daemon environment")
        relay = json.loads(node.env["MOBE_TAILCAT_DERP"])
        actor, _, issuer = node._tailcat_identity
        if (actor != name or not re.fullmatch(r"standin-[a-f0-9]+", name)
                or not re.fullmatch(r"https://127\.0\.0\.1:[0-9]+", issuer)
                or relay.get("host") != "127.0.0.1"):
            raise ValueError("expected the local relay and sign-in stand-in")
    if nodes[0].node_id == nodes[1].node_id:
        raise ValueError("expected distinct devices")
    for node in nodes:
        node.require_no_external_triggers()
        require_tailcat_forwarding_isolation(node)


def _ready(nodes, org, manager, request):
    for index, node in enumerate(nodes):
        rows = [item for item in request(node, "org.list", {})["orgs"] if item["org"] == org]
        if len(rows) != 1:
            return False
        row = rows[0]
        if (row["state"] != "active" or row["role"] != ("owner", "member")[index]
                or org != "group-" + row["spaceId"] or row["authorityDevice"] is not (index == manager)):
            return False
        if index == 0:
            view = row.get("authority", {})
            if (view.get("syncState") != "ready" or view.get("authorities") != [nodes[manager].node_id]
                    or view.get("eligibleDevices") != sorted(item.node_id for item in nodes)):
                return False
    return True


def _read(group):
    detail = group.request(0, "get")
    assert detail["conversationId"] == group.key
    assert detail["self"] == detail["createdBy"] == group.actors[0]
    assert sorted(row["memberId"] for row in detail["members"]) == group.expected(True)
    members = sorted((row["memberId"], row["joinedAtMs"]) for row in detail["members"])
    history = group.request(0, "history", limit=100)
    if (history["recordAvailable"] is not True or history["pageCompleteness"] != "complete"
            or history["nextCursor"] is not None):
        raise ValueError("incomplete group history")
    assert history["entries"]
    return detail["canManageMembers"], (members, history["entries"])


def _transfer(group, before, daemon_request, await_result):
    nodes, org = group.nodes, group.org
    target = group.actors[1]
    owner, member = nodes
    result = daemon_request(owner, "org.authority.configure", {
        "org": org, "add": member.node_id, "remove": owner.node_id,
    })
    assert result["org"] == org and result["authorities"] == [member.node_id]
    await_result(lambda: _ready(nodes, org, 1, daemon_request), bool)
    try:
        allowed, state = _read(group)
    except AssertionError:
        return {"read": "FAIL", "write": "BLOCKED"}
    read = allowed is False and state == before
    try:
        group.refuse_change(0, "remove", "CALLER_NOT_AUTHORIZED", memberId=target)
        current, after = _read(group)
        read = read and current is False
        write = state == before == after
    except AssertionError:
        write = False
    assert _ready(nodes, org, 1, daemon_request)
    return {"read": "PASS" if read else "FAIL", "write": "PASS" if write else "FAIL"}


def _report(text, *, segment, exit_code, **_):
    from _org_network_membership_auth import SegmentVerdict

    try:
        facts = json.loads(text) if exit_code == 0 else None
    except json.JSONDecodeError:
        facts = None
    status = "BLOCKED"
    if (isinstance(facts, dict) and type(facts.get("writes")) is int and facts["writes"] >= 0
            and all(type(facts.get(key)) is bool for key in ("clicked", "reread", "closed"))):
        if facts["writes"]:
            status = "FAIL"
        elif facts["clicked"]:
            status = "PASS" if facts["reread"] and facts["closed"] else "FAIL"
    return SegmentVerdict(segment, status), {}


def _old_page(root, group, before, daemon_request, await_result):
    from _org_network_membership_gui_bridge import (
        REPO_ROOT, invoke_browser_acceptance, start_isolated_gui_host, stop_gui_host,
    )

    owner = group.nodes[0]
    protected = set()
    with ExitStack() as stack:
        gui = start_isolated_gui_host(owner.executable, owner, protected=protected, base_env=owner.env)
        stack.callback(stop_gui_host, gui)
        browser_root = Path(stack.enter_context(TemporaryDirectory(dir=root)))
        channel = browser_root / "tmp"
        channel.mkdir(mode=0o700)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        browser = pool.submit(
            invoke_browser_acceptance, REPO_ROOT / "gui/tests/acceptance/product/group-authority.mjs",
            segment="G23", protected=protected, require_chromium_pid=True, timeout=240,
            browser_root=browser_root, report_parser=_report,
            stdin_payload={
                "url": gui.launch_url, "group": group.key, "org": group.org, "title": TITLE,
                "owner": group.names[0], "member": group.names[1], "joinedAtMs": dict(before[0])[group.actors[1]],
            },
        )
        while not (channel / "g23-selected").exists():
            if browser.done():
                verdict, _ = browser.result()
                return {"read": "BLOCKED", "write": "BLOCKED", "gui": "FAIL" if verdict.status == "FAIL" else "BLOCKED"}
            time.sleep(0.05)
        if channel.resolve(strict=True) != browser_root.resolve() / "tmp":
            raise ValueError("browser signal directory escaped the fixture")
        confirm = False
        try:
            assert not browser.done()
            assert _ready(group.nodes, group.org, 0, daemon_request)
            assert _read(group) == (True, before)
            result = _transfer(group, before, daemon_request, await_result)
            confirm = result["write"] == "PASS" and not browser.done()
        finally:
            if channel.resolve(strict=True) != browser_root.resolve() / "tmp":
                raise ValueError("browser signal directory escaped the fixture")
            (channel / ("g23-confirm" if confirm else "g23-cancel")).open("xb").close()
        verdict, evidence = browser.result()
        status = verdict.status if confirm and not evidence.get("cleanupIncomplete") else "BLOCKED"
        if confirm:
            try:
                assert _read(group) == (False, before)
                assert _ready(group.nodes, group.org, 1, daemon_request)
            except AssertionError:
                status = "FAIL"
        return {**result, "gui": status}


def check_authority(data, group_type, create_group, await_result, *, root, gui=False):
    """Use only the G23 process's own provisioned pair, within its cleanup stack."""
    from _org_network_membership_probes import daemon_request

    nodes, names, org, _ = data
    _require_fixture(root, nodes, names)
    await_result(lambda: _ready(nodes, org, 0, daemon_request), bool)
    group = group_type(data, create_group(data, TITLE))
    group.add()
    allowed, before = _read(group)
    assert allowed is True
    if gui:
        return _old_page(root, group, before, daemon_request, await_result)
    return _transfer(group, before, daemon_request, await_result)


def run_cases(root, data, results):
    from group_members import Group, await_result, check_membership, create_group
    from _org_network_membership_auth import ScenarioFailure
    from mobe.kernel import RequestPortError

    if "G23" not in results:
        return
    try:
        check_membership(data, results)
        evidence = check_authority(data, Group, create_group, await_result, root=root, gui=True)
    except (AssertionError, OSError, RequestPortError, ScenarioFailure, ValueError) as error:
        print("G23 fixture unavailable", type(error).__name__)
        return
    print("G23", evidence)
    values = {evidence.get(key) for key in ("read", "write", "gui")}
    if "FAIL" in values:
        results["G23"]["recovery"] = "FAIL"
    elif values == {"PASS"}:
        results["G23"]["recovery"] = "PASS"


if __name__ == "__main__":
    from group_members import run_suite

    run_suite(run_cases)
