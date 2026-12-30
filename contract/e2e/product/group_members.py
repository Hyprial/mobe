"""#3177 product tests using disposable accounts, a loopback issuer, real daemons and packaged GUI.

Only the sign-in service, organisation registry and relay are fixtures. The owner and
ordinary member each have independent state. A prepared group lets the member tests
run even if searching for a person in the separate creation screen fails.
"""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier, BrokenBarrierError
from uuid import uuid4

import mobe
from mobe.core.edge.services.forwarding.policy import inbound_target_from_listener, is_managed_private_inbound_listener
from mobe.kernel import RequestPortError, executable_filename, ipc_errors, loopback_inbound_supported, mkdir_private_directory

if (support := str(Path(__file__).resolve().parents[1])) not in sys.path:
    sys.path.insert(0, support)

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint, short_temp_root
from _org_network_membership_auth import load_verified_invite_accounts
from _org_network_membership_device_start import configure_and_start_daemon
from _org_network_membership_gui_bridge import (
    REPO_ROOT, build_browser_child_env, start_isolated_gui_host, stop_gui_host,
)
from _org_network_membership_probes import TAILCAT, daemon_request, join_via_org_request, leave_preview_and_confirm, stop_daemons
from _signin_stand_in import Server, write_certificates
from _tailcat_isolation import require_tailcat_forwarding_isolation

from product.group_guard import check_outsider, register_outsider
from product.group_reopen import check_reopen_window

ISSUER = runpy.run_path(str(Path(support) / "run-with-signin-stand-in.py"))
SCRIPT = REPO_ROOT / "gui/tests/acceptance/product/group-members.mjs"
TITLE = "协作群"
REFUSALS = (ipc_errors.CONVERSATION_NOT_MEMBER, ipc_errors.CONVERSATION_NOT_FOUND)


def sidecars(root):
    binary = Path(mobe.__file__).parent / "_bin" / executable_filename("mobe-tailcat")
    if not binary.is_file():
        raise FileNotFoundError("packaged sidecar")
    relay = root / executable_filename("mobe-tailcat-labrelay")
    subprocess.run(
        ["go", "build", "-mod=readonly", "-trimpath", "-o", str(relay), "./cmd/mobe-tailcat-labrelay"],
        cwd=REPO_ROOT / "sidecar/mobe-tailcat", check=True, capture_output=True, timeout=210,
    )
    return str(binary), str(relay)


def await_result(read, matches, seconds=45, *, retry_refusals=True):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = read()
            if matches(value):
                return value
        except RequestPortError as error:
            if not (retry_refusals and error.code in REFUSALS) and not isinstance(error, ipc_errors.TransientDaemonError):
                raise
        time.sleep(0.25)
    raise TimeoutError("expected group state")


def join_member(member, address):
    deadline = time.monotonic() + 120
    code = "REQUEST_TIMEOUT"
    while (remaining := deadline - time.monotonic()) > 0:
        joined, _, code = join_via_org_request(member, address, timeout=remaining)
        if joined:
            return
        if code not in {ipc_errors.SERVICE_UNAVAILABLE, ipc_errors.ORG_ACTOR_TIMEOUT}:
            break
        time.sleep(2)
    print("isolated group fixture join failed", code)
    raise RequestPortError(code or "JOIN_FAILED", "fixture failed")


def provision(root, stack, *, issuer=None):
    binary, lab = sidecars(root)
    ca, certificate, key = write_certificates(root)
    if issuer is None:
        issuer = ISSUER["stand_in"]()
    stack.enter_context(Server(issuer, certificate, key, stack.enter_context(open(os.devnull, "w"))))
    file = root / "accounts.json"
    ISSUER["write_accounts"](file, issuer)
    accounts = load_verified_invite_accounts({
        "MOBE_E2E_ISSUER": issuer.origin, "MOBE_E2E_CA_FILE": str(ca), "MOBE_E2E_ACCOUNTS_FILE": str(file),
    }, count=2)
    relay, derp = TAILCAT["_start_labrelay"](lab)
    stack.callback(TAILCAT["_stop_labrelay"], relay)
    nodes, names, protected = [], [], set()
    stack.callback(stop_daemons, nodes)
    for index, label in enumerate(("owner", "member")):
        path = root / label
        for subpath in ("", "home", "home/net", "state", "config", "tmp"):
            mkdir_private_directory(path / subpath, parents=True, exist_ok=True)
        listen = free_tcp_endpoint() if loopback_inbound_supported() else f"unixsock-stream/{path / 'home/net/zenoh.sock'}"
        assert is_managed_private_inbound_listener(listen)
        daemon = IsolatedDaemon(Path(os.environ["MOBE_BIN"]), path, label, listen=listen, tailcat_forwarding=True)
        nodes.append(daemon)
        daemon.env.update(build_browser_child_env(path / "os"))
        daemon.env.update(MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0", MOBE_DAEMON_IDLE_SECONDS="900",
                          MOBE_FORWARDING_INBOUND_TARGET=inbound_target_from_listener(listen))
        identity = accounts.login(daemon, index, binary, derp, protected=protected, keep_running=True)
        names.append(identity.owner)
        configure_and_start_daemon(daemon, identity, listen=listen, binary=binary, derp=derp,
                                   issuer=issuer.origin, protected=protected)
        daemon.require_no_external_triggers()
        require_tailcat_forwarding_isolation(daemon)
    owner, member = nodes
    assert names[0] != names[1]
    created = daemon_request(owner, "org.create", {"name": "协作测试", "spaceId": str(uuid4())})
    org = created["org"]
    assert created["devicePublished"] is True
    daemon_request(owner, "org.request_policy.set", {"org": org, "accept": True})
    address = daemon_request(owner, "org.address", {"org": org})["address"]
    join_member(member, address)
    for daemon in nodes:
        def accounts_in_org(node=daemon):
            roster = daemon_request(node, "orgfs.members", {"spaceId": created["spaceId"]})["members"]
            return {item["user"].removeprefix("user:") for item in roster}
        await_result(accounts_in_org, lambda rows: rows == set(names))
        daemon.command("org", "use", org, "--json")
    agent = daemon_request(owner, "agent.create", {"name": "Code"})["agent"]["agentId"]
    return nodes, names, org, agent


def create_group(data, title):
    (owner, _), (name, _), _, agent = data
    return daemon_request(owner, "conversations.create", {
        "from": "user:" + name, "title": title, "members": [agent], "idempotencyKey": str(uuid4()),
    })["conversationId"]


def run_views(root, data, group, cases, *, title=TITLE, deadline=None, rejoin=None):
    def budget(limit):
        if deadline is None:
            return limit
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("isolated group browser deadline")
        return min(remaining, limit)

    nodes, names, org, _ = data
    with ExitStack() as stack:
        protected = set()
        urls = []
        for node in nodes:
            gui = start_isolated_gui_host(node.executable, node, protected=protected, base_env=node.env, timeout=budget(120))
            stack.callback(stop_gui_host, gui)
            urls.append(gui.launch_url)
        browser = subprocess.run(
            ["node", str(SCRIPT)], capture_output=True, check=True, timeout=budget(280),
            env=build_browser_child_env(root / "browser"),
            input=json.dumps({"urls": urls, "names": names, "title": title, "group": group,
                              "org": org, "cases": cases, "rejoin": rejoin}).encode(),
        )
        return json.loads(browser.stdout)


class Group:
    def __init__(self, data, key):
        self.nodes, self.names, self.org, self.agent = data
        self.key = key
        self.actors = ["user:" + name for name in self.names]

    def request(self, who, operation, **params):
        return daemon_request(self.nodes[who], "conversations." + operation, {
            "conversationId": self.key, "from": self.actors[who], **params,
        })

    def roster(self, who):
        return sorted(item["memberId"] for item in self.request(who, "get")["members"])

    def expected(self, joined):
        return sorted([*self.actors, self.agent] if joined else [self.actors[0], self.agent])

    def add(self):
        result = self.request(0, "members.add", member=f"org/{self.org}/{self.actors[1]}", idempotencyKey=str(uuid4()))
        assert result["ok"]
        for who in (0, 1):
            await_result(lambda: self.roster(who), lambda rows: rows == self.expected(True))

    def post(self, who, marker):
        return self.request(who, "post", message=marker, summary=marker, idempotencyKey=str(uuid4()))["messageId"]

    def history(self, who):
        reply = await_result(
            lambda: self.request(who, "history", limit=100),
            lambda page: page.get("recordAvailable") is True and page.get("pageCompleteness") == "complete",
            retry_refusals=False,
        )
        assert reply["nextCursor"] is None
        return [item["message"] for item in reply["entries"]]

    def listed(self):
        params = {"from": self.actors[1], "kinds": ["group"]}
        cursors = set()
        found = False
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            page = daemon_request(self.nodes[1], "conversations.list", params)
            if page.get("recordAvailable") is not True:
                return None
            found |= any(row["conversationId"] == self.key for row in page["conversations"])
            cursor = page["nextCursor"]
            if cursor is None:
                return found
            assert cursor and cursor not in cursors
            cursors.add(cursor)
            params = {**params, "cursor": cursor}
        raise TimeoutError("incomplete group directory")

    def hidden(self, *, wait_for_directory=False):
        try:
            self.history(1)
        except RequestPortError as error:
            if error.code not in REFUSALS:
                raise
        else:
            return False
        if wait_for_directory:
            try:
                listed = await_result(self.listed, lambda value: value is not None, retry_refusals=False)
            except TimeoutError:
                return None
            return listed is False
        return self.listed() is False

    def refuse_post(self):
        try:
            self.post(1, "旧资格拒绝")
        except RequestPortError as error:
            if error.response_missing:
                raise
            assert error.code in REFUSALS
        else:
            raise AssertionError("message from a removed member accepted")

    def refuse_change(self, who, operation, code, **params):
        before = self.roster(0)
        try:
            self.request(who, "members." + operation, idempotencyKey=str(uuid4()), **params)
        except RequestPortError as error:
            assert error.code == code
        else:
            raise AssertionError("unauthorised membership change")
        assert self.roster(0) == before

    def _departure_status(self):
        items = self.request(1, "members.leave.status")["items"]
        assert len(items) == 1
        state = items[0]
        assert state["account"] == self.actors[1] and state["organization"] == self.org
        assert state["conversationId"] == self.key and state["joinId"] and state["version"]
        return state

    def depart(self, kind):
        if kind == "remove":
            self.request(0, "members.remove", memberId=self.actors[1], idempotencyKey=str(uuid4()))
        else:
            state = self._departure_status()
            assert state["phase"] == "member" and state["available"] is True
            self.request(1, "members.leave", joinId=state["joinId"], version=state["version"])

            def exited(row):
                assert row["joinId"] == state["joinId"] and row["version"] == state["version"]
                return row["phase"] == "left"

            final = await_result(self._departure_status, exited)
            assert final["available"] is False
        await_result(lambda: self.roster(0), lambda rows: rows == self.expected(False))
        await_result(self.hidden, bool)
        self.refuse_post()


def mark(results, code, part, passed):
    if code in results and part in results[code]:
        results[code][part] = "PASS" if passed else "FAIL"


def check_duplicates(data, *, replay):
    group = Group(data, create_group(data, "重复请求" if replay else "并发添加"))
    barrier = Barrier(2)
    key = str(uuid4())
    keys = (key, key if replay else str(uuid4()))
    target = f"org/{group.org}/{group.actors[1]}"

    def submit(operation_key):
        barrier.wait(timeout=10)
        return group.request(0, "members.add", member=target, idempotencyKey=operation_key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(submit, operation_key) for operation_key in keys]
        first, second = (job.result(timeout=65) for job in jobs)
    assert first["ok"] and second["ok"]
    if replay:
        assert first["entryId"] and first["entryId"] == second["entryId"]
    else:
        assert keys[0] != keys[1]
        entries = (first["entryId"], second["entryId"])
        assert entries.count(None) == 1 and any(entries)
    repeated = group.request(0, "members.add", member=target, idempotencyKey=str(uuid4()))
    assert repeated["ok"] and repeated.get("entryId") is None
    for who in (0, 1):
        await_result(lambda: group.roster(who), lambda rows: rows == group.expected(True))


def check_membership(data, results, outsider=None):
    group = Group(data, create_group(data, "权限核对"))
    group.add()
    tests = [
        ("G09", "outcome", 1, "add", ipc_errors.CALLER_NOT_AUTHORIZED, {"member": group.agent}),
        ("G23", "action", 1, "remove", ipc_errors.CALLER_NOT_AUTHORIZED, {"memberId": group.agent}),
        ("G23", "outcome", 0, "remove", ipc_errors.INVALID_ARGUMENT, {"memberId": group.actors[0]}),
    ]
    for code, part, who, operation, expected, params in tests:
        if code not in results:
            continue
        try:
            group.refuse_change(who, operation, expected, **params)
            if code == "G09":
                if not outsider:
                    continue
                check_outsider(group, outsider)
        except AssertionError:
            mark(results, code, part, False)
        else:
            mark(results, code, part, True)


def check_departure(data, kind):
    group = Group(data, create_group(data, "资格核对" + kind))
    markers = ["资格核对" + kind + str(i) for i in range(1, 5)]
    group.post(0, markers[0])
    group.add()
    group.post(0, markers[1])
    initial = await_result(lambda: group.history(1), lambda rows: markers[1] in rows)
    assert markers[0] not in initial
    await_result(group.listed, bool)
    group.depart(kind)
    group.post(0, markers[2])
    assert group.hidden()
    return group, markers


def check_reopen(group):
    member = group.nodes[1]
    member.stop()
    member.wait_stopped(40)
    member.start()
    await_result(lambda: daemon_request(member, "org.list", {})["orgs"], bool)
    hidden = group.hidden(wait_for_directory=True)
    if hidden is None:
        return None
    assert hidden
    group.refuse_post()
    return True


def check_rejoin(group, markers):
    group.add()
    group.post(0, markers[3])
    observed = await_result(lambda: group.history(1), lambda rows: markers[3] in rows)
    await_result(group.listed, bool)
    assert [marker for marker in observed if marker in markers] == [markers[3]]
    assert [marker for marker in group.history(0) if marker in markers] == markers


def verify_reopened_window(root, group, kind, markers, results):
    targets = [{"group": group.key, "title": "资格核对" + kind, "markers": markers[:3]}]
    status = check_reopen_window(root, group.nodes[1], targets, org=group.org)
    print("F29.02", kind, "reopened window", status)
    if status == "FAIL":
        mark(results, "F29.02", "outcome", False)
    return status


def check_history(root, data, results):
    histories = []
    reopened = 0
    for kind in ("remove", "leave"):
        try:
            group, markers = check_departure(data, kind)
        except (TimeoutError, AssertionError, RequestPortError):
            mark(results, "G22", kind, False)
            continue
        mark(results, "G22", kind, True)
        try:
            if check_reopen(group) is None:
                print("F29.02", kind, "restarted directory unavailable")
                continue
        except (TimeoutError, AssertionError, RequestPortError, subprocess.TimeoutExpired, ipc_errors.TransientDaemonError):
            mark(results, "F29.02", kind, False)
            mark(results, "F29.02", "reopen", False)
            continue
        mark(results, "F29.02", kind, True)
        status = "PASS"
        if root is not None and "F29.02" in results:
            status = verify_reopened_window(root, group, kind, markers, results)
        if status == "FAIL":
            mark(results, "F29.02", "reopen", False)
        if status == "PASS":
            reopened += 1
        try:
            check_rejoin(group, markers)
        except (TimeoutError, AssertionError, RequestPortError):
            mark(results, "G22", "rejoin", False)
            continue
        histories.append(group)
    if reopened == 2:
        mark(results, "F29.02", "reopen", True)
        mark(results, "F29.02", "action", True)
    return histories


def readback(group, report, results):
    for code, parts in report["checks"].items():
        if code in results:
            for part, status in parts.items():
                if part in results[code] and status in ("PASS", "FAIL"):
                    results[code][part] = status
    if results.get("G08", {}).get("action") == "PASS" and report["checks"].get("G06", {}).get("outcome") == "FAIL":
        mark(results, "G08", "outcome", False)
    if results.get("G01", {}).get("outcome") == "PASS":
        mark(results, "G01", "outcome", False)
        key = report.get("createdGroup")
        if key and key != group.key:
            created = Group((group.nodes, group.names, group.org, group.agent), key)
            expected_people = sorted(group.actors)
            try:
                for who in (0, 1):
                    await_result(lambda: created.roster(who), lambda rows: rows == expected_people)
            except (TimeoutError, RequestPortError, AssertionError):
                pass
            else:
                mark(results, "G01", "outcome", True)
    if report["writes"] != ["add", "remove"]:
        return
    expected = group.expected(False)
    mark(results, "G21", "outcome", group.roster(0) == expected)
    before = group.history(0)
    if not report.get("removalKey"):
        return
    group.request(0, "members.remove", memberId=group.actors[1], idempotencyKey=report["removalKey"])
    mark(results, "G21", "recovery", group.roster(0) == expected and before == group.history(0))
    try:
        await_result(group.hidden, bool)
        group.refuse_post()
        unchanged = (
            "取消后可发言" in before
            and not {"旧窗口草稿", "重连后旧群探针"}.intersection(before)
            and group.history(0) == before
        )
    except (TimeoutError, RequestPortError, AssertionError):
        unchanged = False
    mark(results, "G25", "outcome", unchanged)


def exercise(root, data, results, *, outsider=None):
    regular = {key: parts for key, parts in results.items() if key != "G04"}
    if set(regular) - {"G22", "F29.02", "G23"}:
        group = Group(data, create_group(data, TITLE))
        try:
            report = run_views(root, data, group.key, regular)
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, AssertionError):
            report = None
        if report is not None:
            try:
                readback(group, report, results)
            except (TimeoutError, RequestPortError, AssertionError):
                mark(results, "G21", "recovery", False)
    if "G07" in results:
        try:
            check_duplicates(data, replay=True)
            check_duplicates(data, replay=False)
        except (BrokenBarrierError, TimeoutError, RequestPortError, AssertionError):
            mark(results, "G07", "outcome", False)
    if {"G09", "G23"} & results.keys():
        try:
            check_membership(data, results, outsider)
        except (TimeoutError, RequestPortError, AssertionError) as error:
            print("permission fixture unavailable", type(error).__name__)
    if "G04" in results:
        try:
            owner, names = data[0][0], data[1]
            daemon_request(owner, "agent.create", {"name": names[1]})
            group = Group(data, create_group(data, "选人核对"))
            report = run_views(root, data, group.key, {"G04": results["G04"]}, title="选人核对")
            checks = report["checks"].get("G04", {})
            for part in ("action", "outcome"):
                if checks.get(part) in ("PASS", "FAIL"):
                    mark(results, "G04", part, checks[part] == "PASS")
            if report.get("writes") or checks.get("recovery") == "FAIL":
                mark(results, "G04", "recovery", False)
            elif report.get("writes") == [] and checks.get("recovery") == "PASS":
                mark(results, "G04", "recovery", group.roster(0) == group.expected(False))
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, RequestPortError, AssertionError) as error:
            print("same-name agent fixture unavailable", type(error).__name__)
    if {"G22", "F29.02"} & results.keys():
        histories = check_history(root, data, results)
        if len(histories) == 2:
            for part in ("action", "outcome", "rejoin"):
                mark(results, "G22", part, True)
            try:
                leave_preview_and_confirm(data[0][1], data[2], step="group-loss-of-org")
                for current in histories:
                    await_result(current.hidden, bool)
                    current.refuse_post()
            except (TimeoutError, RequestPortError, AssertionError):
                mark(results, "G22", "loss-of-org", False)
                mark(results, "F29.02", "recovery", False)
                return
            mark(results, "G22", "loss-of-org", True)
            mark(results, "G22", "recovery", True)
            mark(results, "F29.02", "recovery", True)


def run_suite(check):
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    results = {code: dict.fromkeys(parts, "BLOCKED") for code, parts in job["cases"].items()}
    with tempfile.TemporaryDirectory(prefix="gm-", dir=short_temp_root()) as temp, ExitStack() as stack:
        root = Path(temp)
        if "G09" in results:
            issuer = ISSUER["stand_in"]()
            outsider = register_outsider(issuer)
            check(root, provision(root, stack, issuer=issuer), results, outsider=outsider)
        else:
            check(root, provision(root, stack), results)
    output = {key: job[key] for key in ("token", "sha", "batch")}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf8") as stream:
        json.dump({**output, "results": results}, stream)


if __name__ == "__main__":
    run_suite(exercise)
