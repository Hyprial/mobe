"""#3114 sections 2 and 7. Exercise the three desktop sessions on the installed wheel.

The recording E2E-031 member provides controlled answers after genuine delivery.
The E2E-033 service is an echo, not a document permission or real model oracle.
Phone provenance, offline draft recovery and a revoked iPhone retry need #3182.
They cannot be inferred from an active binding or a second local conversation.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from _local_members import ORG, Scenario, Unavailable, members
from _group_conversation.cli import agent_uri, delivered_turn, install_members, run_cli, start_member, worker_session
from _group_conversation.fixture import group_row_id
from _service_grant_fixture import probe_echo
from _service_grant_scenario import ScenarioFailure, directory_rows, wait
from mobe.kernel import canonical_user_uri
from revoke_grant import available
from shared_feed import denied, end_access, matches_admission, roster

CHECKS = ("action", "outcome", "recovery", "section-2", "section-7")
HELPER = "brief-helper"


class Team(Scenario):
    def phase_org(self):
        self.personality = install_members(self.a)
        self.invites = super().phase_org()
        return self.invites


def verify_entry(rows, group, mid, sender, body, *, parent=None, mention=None):
    selected = [row for row in rows if row.get("messageId") == mid]
    assert len(selected) == 1
    entry = selected[0]
    assert entry["conversationId"] == group and entry["from"] == sender and entry["message"] == body
    assert (entry.get("replyTo") or {}).get("messageId") == parent
    if mention:
        assert entry.get("mentions") == [mention]


def check_organisation(lab):
    assert lab.recipients_ready and lab.invites["joinStepCounts"] == {"b": 4, "c": 4}
    assert not lab.invites["joinErrors"]
    for key in ("committedRoleSubjects", "directoryMatchesCommittedDevices"):
        assert lab.invites[key] == dict.fromkeys("abc", True)
    assert len({device.owner for device in lab.devices.values()}) == 3
    assert len({device.device_id for device in lab.devices.values()}) == 3
    assert len({daemon.root.resolve() for daemon in lab.daemons.values()}) == 3
    for daemon in lab.daemons.values():
        if daemon.request("org.use", {"org": ORG}).get("current") != ORG:
            raise Unavailable("could not select the shared organisation")
        assert [row["org"] for row in daemon.request("org.list", {})["orgs"] if row.get("current")] == [ORG]
        assert lab._directory_matches(directory_rows(daemon, ORG))


@contextmanager
def knowledge_agent(lab):
    cfg = lab.a.command("agent", "create", "--name", HELPER, "--config", str(lab.personality), "--json")
    start_member(lab.a, HELPER, lab.root / "brief-work")
    try:
        actor = agent_uri(lab.a, HELPER)
        assert cfg["agent"]["uri"] == actor
        yield actor, cfg["agent"]["agentId"]
    finally:
        lab.a.command("agent", "stop", HELPER, "--json")


class Conversation:
    def __init__(self, lab, actor, agent):
        self.lab = lab
        self.actor, self.agent = actor, agent
        self.people = {r: canonical_user_uri(d.owner) for r, d in lab.devices.items()}
        self.group = lab.a.request("conversations.create", {
            "from": self.people["a"], "members": [agent], "title": "资料共享群", "idempotencyKey": uuid4().hex,
        })["conversationId"]
        self.expected = {self.people["a"], agent}
        self.assert_members("a")

    def params(self, role):
        return {"conversationId": self.group, "from": self.people[role]}

    def read(self, role, method, **extra):
        try:
            return self.lab.daemons[role].request(method, {**self.params(role), **extra})
        except ScenarioFailure as error:
            if "CONVERSATION_NOT_FOUND" in str(error) or "CONVERSATION_NOT_MEMBER" in str(error):
                return {}
            raise

    def assert_members(self, roles):
        for role in roles:
            view = wait("group roster", lambda r=role: self.read(r, "conversations.get"),
                        lambda row: roster(row, self.params("a")) == self.expected, timeout=45)
            assert view["self"] == self.people[role]
            assert view["canManageMembers"] is (role == "a")
            assert [row["memberId"] for row in view["members"] if row["kind"] == "agent"] == [self.agent]

    def add(self, role):
        user = self.people[role]
        assert user not in self.expected
        payload = {**self.params("a"), "member": f"org/{ORG}/{user}", "idempotencyKey": uuid4().hex}
        receipt = self.lab.a.request("conversations.members.add", payload)
        self.expected.add(user)
        assert roster(receipt, self.params("a"), receipt=True) == self.expected
        replay = self.lab.a.request("conversations.members.add", payload)
        assert replay["entryId"] == receipt["entryId"]
        assert roster(replay, self.params("a"), receipt=True) == self.expected
        self.assert_members("acb" if role == "b" else "ac")
        return receipt["entryId"]

    def history(self, role):
        return self.read(role, "conversations.history", mode="tail", limit=80).get("entries", [])

    def confirm(self, mid, author, text, parent=None, mention=None):
        assert mid
        for role in "abc":
            entries = wait("same group message", lambda r=role: self.history(r),
                           lambda rows: any(row.get("messageId") == mid for row in rows), timeout=40)
            verify_entry(entries, self.group, mid, author, text, parent=parent, mention=mention)
        return mid

    def send(self, role, text, *, parent=None, mention=None):
        params = {**self.params(role), "message": text, "summary": text, "idempotencyKey": uuid4().hex}
        if parent:
            params["replyTo"] = parent
        if mention:
            params["mentions"] = [mention]
        result = self.lab.daemons[role].request("conversations.post", params)
        assert result["ok"] and result["conversationId"] == self.group
        return self.confirm(result["messageId"], self.people[role], text, parent, mention)

    def answer(self, question, body):
        inbox = group_row_id(self.group, question, self.agent)
        daemon = self.lab.a
        session = worker_session(daemon, self.actor)
        turn = delivered_turn(daemon, session, inbox)
        worker = SimpleNamespace(executable=daemon.executable, env={
            **daemon.env, "MOBE_WORKER_ACTOR": self.actor, "MOBE_WORKER_SESSION_REF": session,
        })
        try:
            code, _, _, answer = run_cli(worker, "message", "reply", inbox, "--from", self.actor,
                                         "--summary", "资料依据", body, "--json", timeout=40)
            assert code == 0 and answer and answer["ok"] and answer["acknowledged"] and answer["replied"]
        finally:
            turn.unlink(missing_ok=True)
        return self.confirm(answer["replyMessageId"], self.agent, body, question)

    def exchange(self):
        first = self.send("b", "简报篇幅是多少？", mention=self.agent)
        length = self.answer(first, "《文档规范》要求 800 至 1200 字")
        other = self.send("c", "项目计划如何安排？", mention=self.agent)
        plan = self.answer(other, "《项目计划》约定周五同步进度")
        follow = self.send("b", "请核对篇幅的出处", parent=length, mention=self.agent)
        self.answer(follow, "篇幅依据是《文档规范》")
        follow = self.send("c", "请核对项目安排的出处", parent=plan, mention=self.agent)
        self.answer(follow, "项目进度依据是《项目计划》")
        self.send("b", "简报旧稿，等待核对")
        revision = self.send("b", "新版简报，依据《文档规范》修改", mention=self.people["c"])
        self.send("c", "已核对新版简报", parent=revision)

    def membership_changes(self):
        sender, recipient = self.params("a"), self.params("b")
        rejoined = None
        for leave in (True, False):
            before, = self.lab.b.request("conversations.members.leave.status", recipient)["items"]
            assert end_access(self.lab, sender, recipient, leave=leave, rejoined_id=rejoined)
            self.expected.remove(self.people["b"])
            self.assert_members("ac")
            marker = "旧群发送-" + uuid4().hex
            post = {**recipient, "message": marker, "summary": marker, "idempotencyKey": uuid4().hex}
            assert denied(self.lab.b, "conversations.post", post, removed=not leave)
            assert all(row.get("message") != marker for row in self.history("a"))
            assert self.lab._directory_matches(directory_rows(self.lab.b, ORG))
            rejoined = self.add("b")
            assert rejoined != before["joinId"]
            items = self.lab.b.request("conversations.members.leave.status", recipient)["items"]
            assert matches_admission(items, recipient, rejoined, "rejoined")
            self.send("b", "重新加入后确认-" + uuid4().hex)


def expose(lab):
    before = lab.phase_expose(keep_recipient_mapping=True)
    assert before["preGrantProbes"] == {"bob": "closed", "carol": "closed"}
    assert before["deniedBackendConnections"] == 0
    grants = {}
    for role in "bc":
        target = lab._device_target(role)
        issued = lab._grant(target, "team-" + role, credential=False)["grant"]
        grant_id = issued["grantId"]
        grants[role] = available(lab, lab.daemons[role], grant_id)
        assert grants[role]["grantId"] == grant_id and grants[role]["org"] == ORG
    assert grants["c"]["grantId"] != grants["b"]["grantId"]
    original = lab._connect(lab.b, "team-b")
    for port in (original, lab.bob_mapping_port, lab.carol_mapping_port):
        wait("granted", lambda p=port: probe_echo(p, uuid4().hex.encode()), lambda v: v == "echo", timeout=40)
    return original, grants


def revoke(lab, original, grants):
    gid = grants["b"]["grantId"]
    revoked = lab.a.command("org", "service", "revoke", gid, "--org", ORG, "--json")
    assert revoked.get("revoked") is True
    provider = lab.a.command("org", "service", "grants", "--org", ORG, "--json")["granted"]
    assert not any(g["grantId"] == gid and g["effective"] for g in provider)
    wait("revoked", lambda: probe_echo(lab.bob_mapping_port, uuid4().hex.encode()),
         lambda result: result == "closed", timeout=40)
    assert probe_echo(original, uuid4().hex.encode()) in {"closed", "connect-refused"}
    kept = available(lab, lab.c, grants["c"]["grantId"])
    for field in ("org", "grantId", "grantor", "recipient", "service", "expiresAtMs", "effective"):
        assert kept.get(field) == grants["c"].get(field)
    assert probe_echo(lab.carol_mapping_port, uuid4().hex.encode()) == "echo"


def active_bindings(daemon):
    status = daemon.request("mobile.pair.status", {})
    return {row["bindingId"] for row in status["bindings"] if row.get("status") == "ACTIVE"}


def phone_precondition(daemon):
    try:
        active = active_bindings(daemon)
    except (ScenarioFailure, OSError, KeyError):
        print("team pairing state unavailable")
        return
    if active:
        print("team binding observed but #3182 still needs same-batch iPhone evidence")
    else:
        print("team no paired handset for this recipient")


def desktop_verdict(checks):
    """Both sections also require #3182 iPhone continuation, offline recovery and a revoked retry."""
    for section in CHECKS[3:]:
        checks[section] = "FAIL" if any(checks[key] == "FAIL" for key in CHECKS[:3]) else "BLOCKED"
    return checks


def exercise(lab, checks):
    check_organisation(lab)
    with knowledge_agent(lab) as (actor, agent):
        group = Conversation(lab, actor, agent)
        group.add("c")
        group.add("b")
        print("team two invitations, three committed identities, two group admissions and replays")
        checks["action"] = "PASS"
        original, grants = expose(lab)
        group.assert_members("abc")
        group.exchange()
        print("team two contributors, one recording agent, two distinct follow-ups and revision acknowledgement")
        checks["outcome"] = "PASS"
        phone_precondition(lab.b)
        revoke(lab, original, grants)
        phone_precondition(lab.b)
        group.assert_members("abc")
        group.send("b", "服务收回后群内继续协作")
        group.membership_changes()
        print("team original service denied, peer retained, chat independent, leave and removal verified")
        checks["recovery"] = "PASS"


def run():
    checks = dict.fromkeys(CHECKS, "BLOCKED")
    try:
        with members(scenario_type=Team) as lab:
            exercise(lab, checks)
    except AssertionError as exc:
        phase = next((key for key in CHECKS[:3] if checks[key] != "PASS"), "recovery")
        checks[phase] = "FAIL"
        print("team assertion", phase, type(exc).__name__)
    except (OSError, RuntimeError, KeyError) as exc:
        print("team unavailable", type(exc).__name__)
    return desktop_verdict(checks)


if __name__ == "__main__":
    request = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    assert request["cases"] == {"team": list(CHECKS)}
    results = run()
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as out:
        json.dump({key: request[key] for key in ("token", "sha", "batch")} | {"results": {"team": results}}, out)
