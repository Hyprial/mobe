"""G23 must witness a change of managing device in a disposable two-device organization."""

import json
from pathlib import Path
import runpy
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest


SCRIPT = Path(__file__).resolve().parents[5] / "contract/e2e/product/group_authority.py"


class Device:
    def __init__(self, root, label, account):
        self.root, self.node_id = root / label, label
        self.executable = root / "mobe"
        for subdir in ("home", "state"):
            (self.root / subdir).mkdir(parents=True)
        (self.root / "state/daemon.sock").touch()
        self.env = {
            "MOBE_HOME": str(self.root / "home"), "HARNESS_STATE_DIR": str(self.root / "state"),
            "MOBE_SERVICE_AUTOINSTALL": "0", "MOBE_DAEMON_AUTOSTART": "0", "MOBE_NODE_ID": self.node_id,
            "MOBE_TAILCAT_DERP": json.dumps({"host": "127.0.0.1", "derpPort": 1111, "stunPort": 2222}),
        }
        self._tailcat_identity = account, str(uuid4()), "https://127.0.0.1:3333"
        self.gossip = False
        self.checked = False

    def require_no_external_triggers(self):
        self.checked = True


class Fixture:
    def __init__(self, root):
        self.root = root
        self.names = ["standin-1234abcd", "standin-7654dcba"]
        self.actors = ["user:" + name for name in self.names]
        self.nodes = [Device(root, label, name) for label, name in zip(("owner", "member"), self.names, strict=True)]
        self.org, self.key = f"group-{uuid4()}", "group-chat"
        self.fault = None
        self.events = []

    def daemon_request(self, node, method, params):
        assert all(device.checked for device in self.nodes)
        if method == "org.authority.configure":
            assert node == self.nodes[0] and params == {"org": self.org, "add": "member", "remove": "owner"}
            self.events.append("transfer")
            return {"org": self.org, "authorities": ["member"]}
        assert method == "org.list" and not params
        moved = "transfer" in self.events
        authority = "member" if moved else "owner"
        view = {"authorities": [authority], "eligibleDevices": ["member", "owner"], "syncState": "ready"}
        row = {"authority": view, "org": self.org, "spaceId": self.org.removeprefix("group-"),
               "state": "active", "role": node.node_id, "authorityDevice": node.node_id == authority}
        if self.fault == "foreign":
            view["eligibleDevices"].append("third")
        if moved and self.fault == "unknown" and node == self.nodes[0]:
            row["authorityDevice"] = None
        if moved and self.fault == "pending":
            view["syncState"] = "pending"
        if moved and self.fault == "old" and node == self.nodes[1]:
            row["authorityDevice"] = False
        if moved and self.fault == "not-owner":
            row["role"] = "member"
        return {"orgs": [row]}

    def create(self, data, title):
        self.events.append("create")
        return self.key

    def add(self):
        self.events.append("add")

    def expected(self, joined):
        assert joined
        return sorted([*self.actors, "agent"])

    def request(self, who, method, **params):
        assert who == 0
        if method == "history":
            entries = ["added"]
            if "remove" in self.events and self.fault == "history":
                entries.append("removed")
            if "transfer" in self.events and self.fault == "incomplete":
                return {"recordAvailable": True, "pageCompleteness": "partial", "nextCursor": "more", "entries": entries}
            return {"recordAvailable": True, "pageCompleteness": "complete", "nextCursor": None, "entries": entries}
        assert method == "get"
        changed = "remove" in self.events and self.fault == "rejoin"
        members = self.expected(True)
        if self.fault == "fixture-missing" or (self.fault == "missing" and "transfer" in self.events):
            members.remove(self.actors[1])
        return {
            "self": self.actors[0], "createdBy": self.actors[0], "conversationId": self.key,
            "canManageMembers": "transfer" not in self.events or self.fault == "stale",
            "members": [{"memberId": key, "joinedAtMs": 2 if changed else 1} for key in members],
        }

    def refuse_change(self, who, operation, code, **kwargs):
        assert self.events == ["create", "add", "transfer"]
        assert (who, operation, code, kwargs) == (0, "remove", "CALLER_NOT_AUTHORIZED", {"memberId": self.actors[1]})
        self.events.append("remove")
        if self.fault == "accepted":
            raise AssertionError("removal was accepted")


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    group = Fixture(tmp_path / "gm-disposable")
    for name, attrs in {
        "_daemon_runner": dict(IsolatedDaemon=Device, short_temp_root=lambda: tmp_path),
        "_org_network_membership_probes": dict(daemon_request=group.daemon_request),
        "_tailcat_isolation": dict(require_tailcat_forwarding_isolation=lambda node: None),
    }.items():
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    check = runpy.run_path(str(SCRIPT))["check_authority"]

    def wait(read, accept):
        value = read()
        if not accept(value):
            raise TimeoutError
        return value

    data = (group.nodes, group.names, group.org, "agent")
    return group, lambda **options: check(data, lambda *args: group, group.create, wait, root=group.root, **options)


@pytest.mark.parametrize("fault", ["path", "service", "relay", "login", "gossip"])
def test_rejects_unisolated_devices_before_creation(scenario, fault):
    group, run = scenario
    node = group.nodes[1]
    if fault == "path":
        node.env["HARNESS_STATE_DIR"] = str(group.root / "elsewhere")
    elif fault == "service":
        node.env["MOBE_DAEMON_AUTOSTART"] = "1"
    elif fault == "relay":
        node.env["MOBE_TAILCAT_DERP"] = '{"host":"relay.invalid","derpPort":1,"stunPort":2}'
    elif fault == "login":
        node._tailcat_identity = group.names[1], str(uuid4()), "https://issuer.invalid"
    else:
        node.gossip = True
    with pytest.raises(ValueError):
        run()
    assert not group.events


@pytest.mark.parametrize("fault", ["unknown", "pending", "not-owner", "old", "foreign"])
def test_authority_change_needs_both_devices_and_the_same_owner(scenario, fault):
    group, run = scenario
    group.fault = fault
    with pytest.raises(TimeoutError):
        run()
    assert "remove" not in group.events
    if fault == "foreign":
        assert not group.events


@pytest.mark.parametrize(("fault", "read", "write"), [
    (None, "PASS", "PASS"), ("stale", "FAIL", "PASS"), ("accepted", "PASS", "FAIL"),
    ("history", "PASS", "FAIL"), ("rejoin", "PASS", "FAIL"),
])
def test_verifies_read_and_rejection_independently(scenario, fault, read, write):
    group, run = scenario
    group.fault = fault
    assert run() == {"read": read, "write": write}
    assert group.events == ["create", "add", "transfer", "remove"]


@pytest.fixture
def old_dialog(scenario, monkeypatch):
    group, run = scenario
    events = []
    host = SimpleNamespace(launch_url="isolated")

    def start(executable, daemon, **options):
        assert daemon is group.nodes[0] and options["base_env"] is daemon.env
        events.append("start")
        return host

    def invoke(script, *, stdin_payload, browser_root, report_parser, **options):
        assert options["require_chromium_pid"] is True
        assert script.name == "group-authority.mjs" and script.is_file()
        assert stdin_payload["group"] == group.key and stdin_payload["url"] == host.launch_url
        assert stdin_payload["member"] == group.names[1] and stdin_payload["joinedAtMs"] == 1
        assert group.events == ["create", "add"]
        channel = browser_root / "tmp"
        assert channel.is_dir()
        if group.fault == "no-dialog":
            return SimpleNamespace(status="BLOCKED"), {}
        (channel / "g23-selected").touch()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if (channel / "g23-cancel").exists():
                events.append("cancel")
                return SimpleNamespace(status="BLOCKED"), {}
            if (channel / "g23-confirm").exists():
                break
            time.sleep(0.01)
        else:
            raise AssertionError("the browser was not released")
        assert group.events == ["create", "add", "transfer", "remove"]
        events.append("confirm")
        report = {"clicked": True, "reread": True, "closed": True, "writes": 0}
        after = {"after-click": "history", "regained": "stale", "device-reverted": "old"}
        if group.fault in after:
            group.fault = after[group.fault]
        elif group.fault in ("attempt", "stale"):
            report["writes"] = 1
        elif group.fault in report:
            report[group.fault] = False
        return report_parser(json.dumps(report), segment="G23", mode="build", protected=set(), exit_code=0)

    monkeypatch.setitem(sys.modules, "_org_network_membership_gui_bridge", SimpleNamespace(
        REPO_ROOT=SCRIPT.parents[3], start_isolated_gui_host=start, stop_gui_host=lambda gui: events.append("stop"),
        invoke_browser_acceptance=invoke,
    ))
    monkeypatch.setitem(sys.modules, "_org_network_membership_auth", SimpleNamespace(
        SegmentVerdict=lambda segment, status: SimpleNamespace(status=status),
    ))
    return group, lambda: run(gui=True), events


@pytest.mark.parametrize(("fault", "status"), [
    (None, "PASS"), ("attempt", "FAIL"), ("reread", "FAIL"), ("closed", "FAIL"), ("clicked", "BLOCKED"),
    ("after-click", "FAIL"), ("regained", "FAIL"), ("device-reverted", "FAIL"),
])
def test_browser_confirms_only_after_handover_and_backend_rejection(old_dialog, fault, status):
    group, run, events = old_dialog
    group.fault = fault
    assert run() == {"read": "PASS", "write": "PASS", "gui": status}
    assert events == ["start", "confirm", "stop"]
    assert sorted(path.name for path in group.root.iterdir()) == ["member", "owner"]


def test_stale_authorization_does_not_mask_the_browser_attempt(old_dialog):
    group, run, events = old_dialog
    group.fault = "stale"
    assert run() == {"read": "FAIL", "write": "PASS", "gui": "FAIL"}
    assert events == ["start", "confirm", "stop"]


def test_member_lost_after_transfer_is_a_failure_before_any_removal(old_dialog):
    group, run, events = old_dialog
    group.fault = "missing"
    assert run() == {"read": "FAIL", "write": "BLOCKED", "gui": "BLOCKED"}
    assert group.events == ["create", "add", "transfer"]
    assert events == ["start", "cancel", "stop"]


def test_incomplete_history_cannot_prove_a_membership_change(old_dialog):
    group, run, events = old_dialog
    group.fault = "incomplete"
    with pytest.raises(ValueError, match="incomplete"):
        run()
    assert group.events == ["create", "add", "transfer"]
    assert events == ["start", "cancel", "stop"]


def test_missing_member_before_transfer_is_a_fixture_problem(old_dialog):
    group, run, events = old_dialog
    group.fault = "fixture-missing"
    with pytest.raises(AssertionError):
        run()
    assert group.events == ["create", "add"]
    assert not events


def test_without_an_open_confirmation_there_is_no_transfer(old_dialog):
    group, run, events = old_dialog
    group.fault = "no-dialog"
    assert run() == dict.fromkeys(("read", "write", "gui"), "BLOCKED")
    assert group.events == ["create", "add"]
    assert events == ["start", "stop"]


def test_unsynchronized_transfer_releases_without_pressing_the_old_button(old_dialog):
    group, run, events = old_dialog
    group.fault = "pending"
    with pytest.raises(TimeoutError):
        run()
    assert events == ["start", "cancel", "stop"]


def test_do_not_click_after_an_unexpectedly_accepted_backend_removal(old_dialog):
    group, run, events = old_dialog
    group.fault = "accepted"
    assert run() == {"read": "PASS", "write": "FAIL", "gui": "BLOCKED"}
    assert events == ["start", "cancel", "stop"]
