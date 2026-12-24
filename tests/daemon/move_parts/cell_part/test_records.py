"""The records of the Cell arrive with their IDs, with the new address, and make nothing known (#2719)."""

import json
from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import from_document
from mobe.core.domain.cells.kinds.agent.registry._base import Agent
from mobe.core.domain.cells.kinds.agent.runtime.secrets import SecretSource
from mobe.core.domain.cells.kinds.agent.secret_store.store import AgentSecretStore
from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import OrgAgentExclusionStore, read_carried_exclusion_spaces
from mobe.core.domain.cells.structure import parse_structure
from mobe.core.runtime.ports.interface import MoveError, made_entry
from mobe.kernel import HarnessLaunchSpec

from .support import LOGIN, move, write

RECORDS = "state/arrived/cell.json"


def landed(pair):
    return json.loads((pair.target.home / RECORDS).read_text())


def messages(pair, source=None):
    problems = pair.old.part.check(source or pair.source)
    assert not any(item.blocks for item in problems)
    return [item.message for item in problems]


def test_the_ids_stay_and_the_address_changes_everywhere(pair):
    move(pair)
    records = landed(pair)
    agent, cell = Agent.from_json(records["agent"], "agent"), from_document(records["cell"])
    before = pair.old.documents[pair.agent.cell_id]
    assert (agent.agent_id, agent.cell_id, cell.cell_id, cell.revision) == (pair.agent.agent_id, pair.agent.cell_id, before.cell_id, 7)
    assert (agent.uri, agent.machine, agent.cwd) == (pair.address, "new", str(pair.target.home / "workspace"))
    assert parse_structure(before).problems == parse_structure(cell).problems == ()
    assert {member.ref for member in cell.members} == {pair.address, "helper", "chat"}
    assert cell.permissions.granted("write") == {pair.address, "user:alice"}
    assert (cell.param("agent.device"), cell.param("cell.entry"), cell.param("cell.failOpen")) == ("new", pair.address, pair.address)
    text = json.dumps(records["cell"])
    assert text.count(pair.agent.uri) == 1 and cell.param("note") == f"not {pair.agent.uri} alone"


def test_nothing_becomes_known_on_the_new_device(pair):
    move(pair)
    assert pair.new.registry.list() == ()
    assert [path.name for path in pair.new.home.iterdir()] == ["agents"]
    assert pair.old.registry.get("worker").uri == pair.agent.uri


def test_only_grants_that_hold_on_the_new_device_are_carried(pair):
    registry, me, other = pair.old.registry, pair.agent, pair.old.registry.create("other")
    inside = pair.source.home / "workspace/shared"
    for name, capability, scope in (
            ("own", "send-to", json.dumps([me.uri, "user:alice"])), ("other", "send-to", json.dumps(["user:alice", other.uri])),
            ("inside", "shared-path", json.dumps({"path": str(inside), "mode": "ro"})), ("org", "org-context", "accepted"),
            ("outside", "shared-path", json.dumps({"path": "/elsewhere", "mode": "rw"}))):
        registry.grant_capability("worker", grant_id=name, capability=capability, scope=scope, revision=3,
                                  granted_by=me.uri if name == "own" else "user:alice")
    for home, service, field, value in ((me, "forge", "FORGE_TOKEN", "a"), (me, "claude", "CLAUDE_CODE_OAUTH_TOKEN", LOGIN),
                                        (other, "mail", "MAIL_TOKEN", "b")):
        AgentSecretStore(pair.old.home / "agents" / home.actor).set(
            service=service, field=field, value=value, actor="user:alice", via="cli", at_ms=1)
    for name, source, entry, field, owner in (
            ("forge", SecretSource.AGENT_PRIVATE, "forge", "FORGE_TOKEN", None),
            ("mine", SecretSource.AGENT_SHARED, "forge", "FORGE_TOKEN", "worker"),
            ("login", SecretSource.AGENT_SHARED, "claude", "CLAUDE_CODE_OAUTH_TOKEN", "worker"),
            ("mail", SecretSource.AGENT_SHARED, "mail", "MAIL_TOKEN", "other"),
            ("user", SecretSource.USER_PROVIDER, "models", "KEY", None)):
        registry.grant_secret("worker", grant_id=name, source=source, entry_id=entry, field_name=field,
                              environment_names=(f"{name.upper()}_TOKEN",), revision=2, owner_actor=owner, prevalidated_route_required=False)
    registry.grant_secret("other", grant_id="lent", source=SecretSource.AGENT_SHARED, entry_id="forge", field_name="FORGE_TOKEN",
                          environment_names=("FORGE_TOKEN",), revision=1, owner_actor="worker")
    registry.set_default_claude_credential("worker", "claude")
    named = messages(pair)
    move(pair)
    records = landed(pair)
    capabilities = {grant["grant_id"]: grant for grant in records["capabilityGrants"]}
    assert set(capabilities) == {"own", "inside", "org"}
    assert json.loads(capabilities["own"]["scope"]) == [pair.address, "user:alice"]
    assert (capabilities["own"]["granted_by"], capabilities["inside"]["granted_by"]) == (pair.address, "user:alice")
    assert json.loads(capabilities["inside"]["scope"]) == {"path": str(pair.target.home / "workspace/shared"), "mode": "ro"}
    assert {(grant["entity_token"], grant["revision"]) for grant in capabilities.values()} == {(me.entity_token, 3)}
    assert {grant["grant_id"] for grant in records["keyGrants"]} == {"forge", "mine"}
    for part in (f"grant other (send-to): it names {other.uri}", "grant outside (shared-path)", "key grant login", "key grant mail",
                 "key grant user", "Agent other uses a key", "default Claude login"):
        assert sum(part in message for message in named) == 1, part
    assert LOGIN not in json.dumps(records) + repr(named)


def test_paths_in_the_agent_row_follow_and_paths_outside_are_named(pair):
    home = pair.source.home
    pair.old.registry.create("free", cwd=str(home), harness_args={"claude": ["--add-dir", str(home / "x"), f"--log={home}/log"]})
    agent = pair.old.registry.get("free")
    pair.old.documents[agent.cell_id] = replace(
        pair.old.documents[pair.agent.cell_id], cell_id=agent.cell_id,
        binding=type(pair.old.documents[pair.agent.cell_id].binding).subject(agent.agent_id))
    source = replace(pair.source, agent_id=agent.agent_id, cell_id=agent.cell_id)
    target = replace(pair.target, agent_id=agent.agent_id, cell_id=agent.cell_id, addresses=((agent.uri, "agent:alice:new:free"),))
    pair.new.part.land(target, pair.old.part.export(source))
    new = pair.target.home
    assert landed(pair)["agent"]["harnessArgs"]["claude"] == ["--add-dir", str(new / "x"), f"--log={new}/log"]


def test_a_config_source_outside_the_home_is_named(pair, tmp_path):
    folder = tmp_path.resolve() / "settings"
    folder.mkdir()
    agent = pair.old.registry.create("configured", config={"sources": [{"path": str(folder), "required": True}],
                                                           "discovery": "explicit-only"})
    pair.old.documents[agent.cell_id] = pair.old.documents[pair.agent.cell_id]
    source = replace(pair.source, home=pair.old.home / "agents/configured", agent_id=agent.agent_id, cell_id=agent.cell_id)
    assert messages(pair, source) == [f"Outside the agent home and not carried: {folder}"]


def test_the_organisations_the_agent_stays_out_of_travel(pair):
    OrgAgentExclusionStore(pair.old.home).exclude(pair.agent.agent_id, "space-one")
    write(pair.source.home, "state/config/token/rev/tools/x/gitconfig")
    move(pair)
    assert read_carried_exclusion_spaces(pair.target.home) == ("space-one",)
    assert OrgAgentExclusionStore(pair.new.home).list() == ()


def test_a_block_and_the_known_sessions_travel(pair):
    pair.old.registry.record_session_ref("worker", pair.agent.entity_token, "talk")
    pair.old.registry.block_agent("worker", reason="provider-quota")
    move(pair)
    assert landed(pair)["sessionRefs"] == ["talk"] and landed(pair)["block"]["reason"] == "provider-quota"


def test_the_main_agent_and_an_unknown_cell_are_refused(pair):
    pair.old.registry.mark_main("worker", expected_entity_token=pair.agent.entity_token)
    assert [item.message for item in pair.old.part.check(pair.source) if item.blocks] == ["The main agent of a device cannot be moved"]
    pair.old.documents.clear()
    problem, = pair.old.part.check(pair.source)
    assert problem.blocks and "Cell document" in problem.message


def test_a_working_folder_that_moves_with_a_member_keeps_its_grant(pair):
    pair.old.registry.grant_capability("worker", grant_id="project", capability="shared-path", granted_by="user:alice", revision=1,
                                       scope=json.dumps({"path": "/project/docs", "mode": "ro"}))
    source = replace(pair.source, members=(HarnessLaunchSpec("pi", "worker", True, cwd="/project"),))
    target = replace(pair.target, moved=(*pair.target.moved, ("/project", "/work/project")))
    assert messages(pair, source) == []
    pair.new.part.land(target, pair.old.part.export(source))
    grant, = landed(pair)["capabilityGrants"]
    assert json.loads(grant["scope"])["path"] == "/work/project/docs"


@pytest.mark.parametrize("spoil", [
    lambda records: records["agent"].update(agentId="a.other"), lambda records: records["cell"].update(cellId="c.other"),
    lambda records: records["cell"].pop("members"), lambda records: records.pop("keyGrants")])
def test_records_that_do_not_fit_are_refused(pair, spoil):
    sent = {item.path: item for item in pair.old.part.export(pair.source)}
    records = json.loads(b"".join(sent[RECORDS].blocks()))
    spoil(records)
    with pytest.raises(MoveError) as refused:
        pair.new.part.land(pair.target, [made_entry(RECORDS, json.dumps(records).encode())])
    assert "Error(" not in str(refused.value)


@pytest.mark.parametrize(("kind", "grant"), [
    ("capabilityGrants", {"actor": "worker", "entity_token": "t", "grant_id": "spoiled", "capability": "send-to",
                          "scope": json.dumps(["synthetic text"]), "granted_by": "user:alice", "revision": 1}),
    ("capabilityGrants", {"actor": "worker", "entity_token": "t", "grant_id": "spoiled", "capability": "send-to",
                          "scope": json.dumps(["user:alice"]), "granted_by": "synthetic text", "revision": 1}),
    ("keyGrants", {"grant_id": "spoiled", "source": "synthetic text", "environment_names": []}),
])
def test_a_grant_that_cannot_be_used_is_named_without_its_text(pair, kind, grant):
    sent = {item.path: item for item in pair.old.part.export(pair.source)}
    records = json.loads(b"".join(sent[RECORDS].blocks()))
    records[kind].append(grant)
    with pytest.raises(MoveError, match="spoiled") as refused:
        pair.new.part.land(pair.target, [made_entry(RECORDS, json.dumps(records).encode())])
    assert "synthetic text" not in str(refused.value)


def test_a_landing_without_records_fails(pair):
    with pytest.raises(MoveError, match="did not arrive"):
        pair.new.part.land(pair.target, [made_entry("notes", b"text")])
