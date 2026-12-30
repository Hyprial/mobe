"""#3114 sections 2 and 7. Exercise the three desktop sessions on the installed wheel.

The recording E2E-031 member provides controlled answers after genuine delivery.
The E2E-033 service is an echo, not a document permission or real model oracle.
Phone provenance, offline draft recovery and a revoked iPhone retry need #3182.
They cannot be inferred from an active binding or a second local conversation.
"""
from __future__ import annotations

import json
import os
import shutil
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from _local_members import ORG, Scenario, Unavailable, members
from _group_conversation.cli import run_cli
from _group_conversation.fixture import group_row_id
from _model_gateway_fixture import ModelPrerequisite
from _service_grant_fixture import probe_echo
from _service_grant_scenario import ScenarioFailure, directory_rows, wait
from _terminal_agents import (
    ScriptedModel,
    configure_model,
    end_private_hc,
    git_workspace,
    launch,
    stage_private_hc,
)
from _workflow_agents import WorkingModel
from mobe.kernel import canonical_user_uri
from revoke_grant import available
from shared_feed import denied, end_access, matches_admission, roster

CHECKS = ("action", "outcome", "recovery", "section-2", "section-7")
HELPER = "brief-helper"


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


@contextmanager
def _scoped_env_var(name: str, value: str):
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def _resolve_isolated_magpie(source_env) -> Path:
    explicit = source_env.get("MOBE_E2E_MAGPIE", "").strip()
    if explicit:
        candidate = Path(explicit)
        if _is_executable_file(candidate):
            return candidate.resolve()
        raise Unavailable("MOBE_E2E_MAGPIE is not an executable file")
    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if packages:
        work = Path(packages)
        for rel in ("tools/bin/magpie", "test-tools/magpie"):
            candidate = work / rel
            if _is_executable_file(candidate):
                return candidate.resolve()
    raise Unavailable("missing isolated magpie binary")


def _resolve_isolated_hc(source_env) -> Path:
    explicit = source_env.get("MOBE_E2E_HC", "").strip()
    if explicit:
        candidate = Path(explicit)
        if _is_executable_file(candidate):
            return candidate.resolve()
        raise Unavailable("MOBE_E2E_HC is not an executable file")
    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if packages:
        work = Path(packages)
        for rel in ("tools/bin/hc", "test-tools/hc"):
            candidate = work / rel
            if _is_executable_file(candidate):
                return candidate.resolve()
    raise Unavailable("missing pinned isolated hc binary")


def _resolve_staged_pi(source_env) -> Path:
    from mobe.core.edge.adapters.harness.pi.interface import (
        packaged_version,
        require_supported_version,
    )

    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if not packages:
        raise Unavailable("missing MOBE_PRODUCT_PACKAGES for staged pi")
    tools_root = (Path(packages) / "tools").resolve()
    candidate = Path(packages) / "tools/bin/pi"
    if not _is_executable_file(candidate):
        raise Unavailable("missing staged pi executable in disposable test toolchain")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(tools_root):
        raise Unavailable("staged pi resolves outside disposable test toolchain")
    version = packaged_version(candidate)
    if version is None:
        raise Unavailable("staged pi is not @earendil-works/pi-coding-agent")
    try:
        require_supported_version(candidate, version)
    except ValueError as exc:
        raise Unavailable(str(exc)) from exc
    return Path(os.path.abspath(candidate))


def _resolve_node_runtime(source_env, pi_binary: Path) -> Path:
    from mobe.kernel import find_npm_package_root, node_of_managed_package

    package_root = find_npm_package_root(pi_binary, "@earendil-works/pi-coding-agent")
    if package_root is not None:
        managed = node_of_managed_package(package_root)
        if managed and _is_executable_file(Path(managed)):
            return Path(managed).resolve()
    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if packages:
        work = Path(packages)
        for rel in ("tools/bin/node", "test-tools/node"):
            candidate = work / rel
            if _is_executable_file(candidate):
                return candidate.resolve()
    found = shutil.which("node", path=source_env.get("PATH", ""))
    if found and _is_executable_file(Path(found)):
        return Path(found).resolve()
    raise Unavailable("missing node runtime for staged pi")


def _prepare_toolchain_bin(root: Path, pi_binary: Path, node_binary: Path) -> Path:
    toolchain_bin = root / "toolchain-bin"
    toolchain_bin.mkdir(mode=0o700, exist_ok=True)
    for name, target in (("pi", pi_binary), ("node", node_binary)):
        link = toolchain_bin / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)
    return toolchain_bin


def _controlled_toolchain_path(bin_dir: Path, toolchain_bin: Path) -> str:
    return os.pathsep.join((str(bin_dir), str(toolchain_bin), "/usr/bin", "/bin"))


def _stage_pinned_isolated_hc(root: Path, env: dict[str, str], hc_binary: Path) -> None:
    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    hc_stage_dir = root / "hc-stage-bin"
    hc_stage_dir.mkdir(mode=0o700, exist_ok=True)
    hc_link = hc_stage_dir / "hc"
    if hc_link.exists() or hc_link.is_symlink():
        hc_link.unlink()
    hc_link.symlink_to(hc_binary)
    stage_daemon = SimpleNamespace(
        root=root,
        env=dict(env, PATH=str(hc_stage_dir)),
    )
    if not stage_private_hc(stage_daemon):
        raise Unavailable("pinned isolated hc version mismatch")
    installed = installed_hc_executable(
        load_bundled_hc_lock().version,
        Path(env["MOBE_HOME"]),
    )
    if (
        not installed.is_file()
        or installed.is_symlink()
        or not os.access(installed, os.X_OK)
    ):
        raise Unavailable("pinned isolated hc was not staged")


class Team(Scenario):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._model_stack = ExitStack()
        self._hc_staged = False
        self.model = None

    def phase_org(self):
        pi_binary = _resolve_staged_pi(os.environ)
        node_binary = _resolve_node_runtime(os.environ, pi_binary)
        magpie_path = _resolve_isolated_magpie(os.environ)
        hc_binary = _resolve_isolated_hc(os.environ)
        toolchain_bin = _prepare_toolchain_bin(self.a.root, pi_binary, node_binary)
        self.a.env["PATH"] = _controlled_toolchain_path(
            Path(self.a.executable).parent, toolchain_bin
        )
        _stage_pinned_isolated_hc(self.a.root, self.a.env, hc_binary)
        self._hc_staged = True
        try:
            provider = self._model_stack.enter_context(WorkingModel())
            with _scoped_env_var("MOBE_E2E_MAGPIE", str(magpie_path)):
                scripted = ScriptedModel(self.a, provider)
            self._model_stack.enter_context(scripted)
        except ModelPrerequisite as exc:
            self._model_stack.close()
            raise Unavailable(str(exc)) from exc
        except BaseException:
            self._model_stack.close()
            raise
        self.model = provider
        self.invites = super().phase_org()
        return self.invites

    def close(self):
        failed = []
        try:
            failed = super().close()
        finally:
            try:
                if self._hc_staged:
                    end_private_hc(self.a)
            except BaseException:
                failed.append("hc-a")
            finally:
                self._model_stack.close()
        return failed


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
    cfg = lab.a.command("agent", "create", "--name", HELPER, "--preferred-harness", "pi", "--json")["agent"]
    actor, agent_id = cfg["uri"], cfg["agentId"]
    lab.model.left_alone.add(actor)
    workspace = lab.root / "brief-work"
    body_failed = False
    started = False
    try:
        git_workspace(workspace)
        configure_model(lab.a, "pi", HELPER, ScriptedModel.name)
        started = True
        session = launch(lab.a, "pi", HELPER, workspace).get("sessionRef")
        if not isinstance(session, str) or not session:
            raise AssertionError(f"the start of {HELPER} returned no session")
        yield actor, agent_id, session
    except BaseException:
        body_failed = True
        raise
    finally:
        if started:
            try:
                lab.a.command("agent", "stop", HELPER, "--json")
            except BaseException as stop_exc:
                if not body_failed:
                    raise
                print("team helper stop failed", type(stop_exc).__name__)


class Conversation:
    def __init__(self, lab, actor, agent, session):
        self.lab = lab
        self.actor, self.agent, self.session = actor, agent, session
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
        wait(
            f"recording member read {inbox}",
            lambda: {item.get("messageId") for item in self.lab.model.received(self.actor)},
            lambda read: inbox in read,
            timeout=60,
        )
        worker = SimpleNamespace(executable=daemon.executable, env={
            **daemon.env, "MOBE_WORKER_ACTOR": self.actor, "MOBE_WORKER_SESSION_REF": self.session,
        })
        code, _, _, answer = run_cli(worker, "message", "reply", inbox, "--from", self.actor,
                                     "--summary", "资料依据", body, "--json", timeout=40)
        assert code == 0 and answer and answer["ok"] and answer["acknowledged"] and answer["replied"]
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
    with knowledge_agent(lab) as (actor, agent, session):
        group = Conversation(lab, actor, agent, session)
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
