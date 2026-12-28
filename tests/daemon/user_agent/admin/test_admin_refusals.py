"""Agent administration aimed at the user agent: one dedicated code, catalog and legacy.

The refused and allowed method lists below are literal on purpose: a new
``agent.*`` method (catalog or legacy router) fails the guard until someone
decides which list it belongs to.  ``NAME_GATED`` methods take the reserved
name as input and the name gate refuses it with INVALID_ARGUMENT;
``agent.destroy`` carries only an operationId, and its preview is refused.

Outside ``agent.*`` the same holds for every catalog method with a param
named ``agent``, ``actor``, ``name``, ``target``, ``owner``, ``to`` or
``recipient``, or ending in ``Agent``, ``Actor``, ``Uri`` or ``URI``, at any
depth of its params schema (``properties``, ``items``, ``oneOf``,
``anyOf``, ``allOf``, ``additionalProperties``), and for every legacy
non-``agent.*`` method: ``REFUSED_OTHER`` refuse the user agent
as the target of administration in their handlers; ``OTHER_NOT_A_TARGET``
take no agent to administer (the param is the caller, an adapter, a user, a
host or a graph actor) or are covered elsewhere (the name gate, the work
refusals of ``test_work_refusals``).  A new method in that shape fails the
guard until it is classified.

Widening the match to any depth and to those names (PR 2941 second review)
surfaced no new method; it surfaced these params of methods already
classified, each with its reason in ``DEEP_PARAMS``.  Its only entry, the
``agentUri`` of ``onboarding.firstRun.begin``, left with that method
(2026-12-10), so the map is empty and any newly matched param fails.

Decision (S9-A, 2026-12-08): the seven legacy interactive-session methods
left the router and ``scripts/ci/legacy-method-baseline.json``, so the
legacy-only refused list (``session.register``/``register_guarded``) and the
five session entries of ``OTHER_NOT_A_TARGET`` left these lists with them;
the lists stay exact against the current method set.

Decision (S9 layer C/E, 2026-12-09): ``lifecycle.start``,
``lifecycle.resume.preflight``, ``agent.start.preflight`` and
``agent.resume.restore`` left the router and the legacy baseline, so they left
``REFUSED_LEGACY``, ``NAME_GATED`` and ``OTHER_NOT_A_TARGET``; the internal
start funnel keeps the name gate (``test_session_refusals``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, local_user_agent
from tests.support.user_cell.retained import install_retained_user_agent
from mobe.core.domain.cells.user_agent import admin
from mobe.kernel import ipc_errors
from tests.identity.agents.registry.entity.support import (
    OWNER,
    _close_test_applications as _close_test_applications,
    application,
    enable_routines,
)

ROOT = Path(__file__).resolve().parents[4]
CODE = "USER_AGENT_IMMUTABLE"

REFUSED_CATALOG = frozenset({
    "agent.connector.prepare", "agent.connector.release",
    "agent.model.configure", "agent.model.cancel",
    "agent.destroy.preview", "agent.reset.preview",
    "agent.grant", "agent.harness-args.clear",
    "agent.harness-args.set", "agent.provider.login",
    "agent.rename", "agent.restore-policy", "agent.secret.grant",
    "agent.start", "agent.stop", "agent.unblock",
    "agent.config.rebind", "agent.migrate.execute",
    "agent.migrate.preflight", "agent.migrate.rollback",
})
REFUSED_LEGACY = frozenset()
REVOKES = frozenset({"agent.revoke", "agent.secret.revoke"})
"""Allowed on purpose: revocation only removes (``test_revoke_allowed``)."""
NAME_GATED = frozenset({"agent.create"})
ALLOWED = REVOKES | frozenset({
    "agent.connector.status", "agent.tui.attach",
    "agent.model.status",
    "agent.destroy", "agent.reset",
    "agent.get", "agent.grant.check", "agent.grant.visibility", "agent.grants",
    "agent.harness-args.get", "agent.harness-args.validate", "agent.home-census",
    "agent.library.list", "agent.list", "agent.provider.default",
    "agent.org.list", "agent.org.add", "agent.org.remove",
    "agent.readiness", "agent.resolve", "agent.restore-threshold",
    "agent.secret.list", "agent.secret.provider-list",
}) | admin.CELL_DOCUMENT_EXEMPT
REFUSED_OTHER = frozenset({
    "org.acl.grant", "teleport.run",
})
_GROUP_WHY = (
    "its only target-like param is the caller alias ``actor``; a user-agent member "
    "resolves to the owner and is never administered"
)
GROUP_NOT_A_TARGET = {
    "conversations.group.create": "adds a conversation to a group; " + _GROUP_WHY,
    "conversations.group.list": "lists conversations within a group; " + _GROUP_WHY,
    "conversations.create": "creates a group; " + _GROUP_WHY,
    "conversations.get": "reads a group; " + _GROUP_WHY,
    "conversations.admission": "handles confirmed admission requests for operators only; " + _GROUP_WHY,
    "conversations.members.add": "adds a group member; " + _GROUP_WHY,
    "conversations.members.leave": "only the local operator leaves; " + _GROUP_WHY,
    "conversations.members.leave.cancel": "only the local operator cancels an unsent departure; " + _GROUP_WHY,
    "conversations.members.leave.status": "only the local operator reads departure progress; " + _GROUP_WHY,
    "conversations.members.remove": "removes a group member; " + _GROUP_WHY,
    "conversations.post": (
        "posts to a group; its caller alias is ``actor``/``from`` and ``mentions`` "
        "names current members, where a user-agent member resolves to the owner and "
        "is never administered"
    ),
}
"""The group conversation methods (slice GC2) in ``OTHER_NOT_A_TARGET``, and why."""
_CALLER_WHY = (
    "its only target-like param is the caller alias ``actor``; it identifies the caller, "
    "not an agent to administer"
)
DECLARED_NOT_A_TARGET = {
    "dispatch.matrix.resolve": (
        "selects a dispatch tier by the workflow's declared agent name; it does not administer that agent"
    ),
    "workflow.worker.stop": (
        "actor is the caller and actorName selects a PAC graph worker; it does not administer an Agent record"
    ),
    "workflow.worker.restart": (
        "actor is the caller and actorName selects a PAC graph worker; it does not administer an Agent record"
    ),
    "workflow.start": "actor identifies the caller who starts a PAC graph",
    "workflow.plan": "actor identifies the caller whose PAC plan is being admitted",
    "workflow.expansion.plan": "actor identifies the caller preparing a PAC graph expansion",
    "workflow.complete": "actor identifies the caller settling a PAC graph node",
    "workflow.fail": "actor identifies the caller settling a PAC graph node",
    "conversations.find": (
        "finds the default private conversation with ``target`` and reads only; "
        "it administers no agent, and ``actor`` is the caller alias"
    ),
    "conversations.block.edit": "edits the caller's own conversation block; " + _CALLER_WHY,
    "conversations.members.publish.set": "toggles a conversation member's publish whitelist flag; " + _CALLER_WHY,
    "conversations.read.mark": "marks the caller's read position; " + _CALLER_WHY,
    "conversations.title.set": "renames a conversation; " + _CALLER_WHY,
    "conversations.unread.list": "lists the caller's unread conversations; " + _CALLER_WHY,
    "feed.blocks.publish": "toggles publish state on a recap block; " + _CALLER_WHY,
    "feed.blocks.list": "lists readable published recap blocks; " + _CALLER_WHY,
    "feed.blocks.recover": "checks the bound owner and rejects delegated caller selectors",
    "feed.blocks.get": "reads one published recap block; " + _CALLER_WHY,
    "feed.blocks.like.set": "toggles the caller's like reaction on a block; " + _CALLER_WHY,
    "feed.blocks.save.set": "toggles the caller's personal save mark on a block; " + _CALLER_WHY,
    "feed.blocks.read": "marks readable feed blocks/replies read for the caller; " + _CALLER_WHY,
    "feed.blocks.related.list": "lists reply/mention events related to the caller; " + _CALLER_WHY,
    "feed.blocks.status": "reads unread feed counts for the caller; " + _CALLER_WHY,
    "feed.blocks.replies.list": "lists replies to a published recap block; " + _CALLER_WHY,
    "feed.blocks.ref.resolve": "resolves a mobe://feed reference for the caller; " + _CALLER_WHY,
}
"""The declared-only conversation methods (GUI rework) in ``OTHER_NOT_A_TARGET``, and why."""
OTHER_NOT_A_TARGET = frozenset({
    "adapter.authorization.begin", "adapter.authorization.operation",
    "adapter.authorization.status", "adapter.identities.list", "adapter.identities.sync",
    "adapter.onboard.begin", "adapter.onboard.operation", "adapter.register",
    "adapter.routes.add",
    "adapter.routes.candidates", "adapter.routes.list", "adapter.routes.remove",
    "adapter.start", "adapter.status", "adapter.stop",
    "conversations.history", "conversations.list", "identity.users.add",
    "identity.whoami", "management.adapter.remove.preview",
    "message.member_delivery.retry", "message.pending.batch", "message.query",
    "message.send", "message.send.key_lookup", "message.send.lookup", "message.status",
    "network.expose", "org.acl.ls", "org.acl.revoke", "org.create", "org.rename",
    "orgfs.checkout", "orgfs.create", "orgfs.export",
    "orgfs.import", "orgfs.invite", "orgfs.join", "orgfs.ls",
    "orgfs.members", "orgfs.mkdir", "orgfs.move", "orgfs.read", "orgfs.remove",
    "orgfs.remove_member", "orgfs.resolve", "orgfs.restore",
    "orgfs.space_purge", "orgfs.spaces", "orgfs.stat", "orgfs.status",
    "orgfs.trash", "orgfs.watch", "orgfs.write", "progress.list",
    "routine.audit", "routine.list", "routine.pause", "routine.plan", "routine.resume",
    "routine.status", "service.connect", "service.disconnect", "service.grant", "service.guide",
    "targets", "user.provider.update", "userKey.sign", "workflow.history.list",
    "workflow.list", "workflow.node.context",
    "down",
    "message.ack", "message.pending.list",
    "message.pending.wait", "message.read_body", "message.reply", "message.settle_hint",
    "pac.actor.stop", "pac.flag.reset", "pac.flag.set",
    "pac.graph.activate", "pac.graph.close", "routine.add",
    "routine.remove", "routine.set", "worker.channel.request",
    "workflow.cancel", "workflow.history.status", "workflow.node.inspect",
    "workflow.status",
}) | frozenset(GROUP_NOT_A_TARGET) | frozenset(DECLARED_NOT_A_TARGET)
ALLOWED_TARGETS = {
    "message.member_delivery.retry": "requires an original pending native delivery; it does not create a member for the user agent",
    "org.acl.revoke": "removes a grant (an older build may have written one for the user "
    "agent); grants nothing",
}
"""``OTHER_NOT_A_TARGET`` methods that do name an agent and are allowed on purpose."""
_TARGET_KEYS = frozenset({"agent", "actor", "name", "target", "owner", "to", "recipient"})
_TARGET_SUFFIX = re.compile(r"(?:Agent|Actor|Uri|URI)$")
DEEP_PARAMS: dict[tuple[str, str], str] = {
    ("user.provider.update", "settings.preferences[].name"): "Display name of a model identified by provider and model ID.",
}
"""Params the depth/name widening matched beyond the top-level six, and why each is fine."""


def _target_params(schema: object, path: str = "") -> set[str]:
    """Every param path in *schema* whose name looks like an agent target."""

    found: set[str] = set()
    if isinstance(schema, Mapping):
        for key, value in (schema.get("properties") or {}).items():
            if key in _TARGET_KEYS or _TARGET_SUFFIX.search(key):
                found.add(path + key)
            found |= _target_params(value, f"{path}{key}.")
        for combinator in ("oneOf", "anyOf", "allOf"):
            for branch in schema.get(combinator) or ():
                found |= _target_params(branch, path)
        if "items" in schema:
            found |= _target_params(schema["items"], path[:-1] + "[]." if path else "[].")
        if isinstance(schema.get("additionalProperties"), Mapping):
            found |= _target_params(schema["additionalProperties"], path + "*.")
    elif isinstance(schema, Sequence) and not isinstance(schema, str):
        for branch in schema:
            found |= _target_params(branch, path)
    return found


def test_the_param_walker_reaches_every_nesting() -> None:
    from types import MappingProxyType

    schema = MappingProxyType({"properties": {
        "plain": {"type": "string"},
        "agentUri": {"type": "string"},
        "list": {"items": {"properties": {"recipient": {}}}},
        "choice": {"oneOf": ({"properties": {"peerActor": {}}},
                             {"anyOf": [{"allOf": [{"properties": {"owner": {}}}]}]})},
        "map": {"additionalProperties": {"properties": {"targetURI": {}}}},
    }})

    assert _target_params(schema) == {
        "agentUri", "list[].recipient", "choice.peerActor", "choice.owner", "map.*.targetURI",
    }


def _legacy_methods() -> set[str]:
    baseline = json.loads((ROOT / "scripts/ci/legacy-method-baseline.json").read_text())
    return set(baseline["methods"])


def _legacy_agent_methods() -> set[str]:
    return {name for name in _legacy_methods() if name.startswith("agent.")}


def _other_methods_naming_a_target() -> set[str]:
    catalog = {
        name for name in METHOD_REGISTRY.names
        if not name.startswith("agent.")
        and _target_params(METHOD_REGISTRY.get(name).spec.params_schema or {})
    }
    legacy = {
        name for name in _legacy_methods()
        if not name.startswith("agent.") and name not in METHOD_REGISTRY
    }
    return catalog | legacy


def test_every_other_method_naming_a_target_is_classified() -> None:
    every = _other_methods_naming_a_target()
    refused = REFUSED_OTHER
    assert not refused & OTHER_NOT_A_TARGET, "a method sits in two lists"
    unclassified = every - refused - OTHER_NOT_A_TARGET
    assert unclassified == set(), f"classify these for the user agent: {sorted(unclassified)}"
    assert refused | OTHER_NOT_A_TARGET <= every


def test_every_deep_or_suffixed_target_param_has_a_reason() -> None:
    deep = {
        (name, param)
        for name in METHOD_REGISTRY.names if not name.startswith("agent.")
        for param in _target_params(METHOD_REGISTRY.get(name).spec.params_schema or {})
        if param not in _TARGET_KEYS
    }
    assert deep == set(DEEP_PARAMS), f"give these params a reason: {sorted(deep ^ set(DEEP_PARAMS))}"


def test_the_purposely_allowed_targets_are_not_refused() -> None:
    assert set(ALLOWED_TARGETS) <= OTHER_NOT_A_TARGET
    for name in ALLOWED_TARGETS:
        declared = {error.code for error in METHOD_REGISTRY.get(name).spec.errors}
        assert CODE not in declared, name


def test_every_refused_other_method_declares_the_code() -> None:
    for name in REFUSED_OTHER:
        declared = {error.code for error in METHOD_REGISTRY.get(name).spec.errors}
        assert CODE in declared, name


def _catalog_agent_methods() -> set[str]:
    return {name for name in METHOD_REGISTRY.names if name.startswith("agent.")}


def test_every_agent_method_is_classified() -> None:
    every = _legacy_agent_methods() | _catalog_agent_methods()
    lists = (REFUSED_CATALOG, REFUSED_LEGACY, NAME_GATED, ALLOWED)
    assert not set.intersection(*map(set, lists[:2])), "a method sits in two lists"
    unclassified = every - REFUSED_CATALOG - REFUSED_LEGACY - NAME_GATED - ALLOWED
    assert unclassified == set(), f"classify these for the user agent: {sorted(unclassified)}"
    assert (REFUSED_CATALOG | REFUSED_LEGACY | NAME_GATED | ALLOWED) <= every


def _revoke_methods() -> set[str]:
    every = _legacy_agent_methods() | _catalog_agent_methods()
    return {name for name in every if name.rpartition(".")[2] == "revoke"}


def test_the_revoke_methods_are_exactly_the_allowed_revokes() -> None:
    """A fourth ``agent.x.revoke`` fails here until someone decides about it."""

    assert _revoke_methods() == REVOKES


def test_the_code_allows_exactly_the_allowed_revokes() -> None:
    assert admin.NEVER_REFUSED == REVOKES


def test_the_code_refuses_exactly_the_listed_methods() -> None:
    catalog = {
        name for name in _catalog_agent_methods()
        if admin.refused_target_param(METHOD_REGISTRY.get(name).spec) is not None
    }
    legacy = set(getattr(admin, "LEGACY_TARGET_PARAMS", {})) - _catalog_agent_methods()
    assert catalog == REFUSED_CATALOG
    assert legacy == REFUSED_LEGACY


def test_the_handler_refused_methods_are_exactly_these() -> None:
    assert admin.HANDLER_REFUSED == {
        "agent.harness-args.clear", "agent.harness-args.set",
        "agent.provider.login", "agent.restore-policy",
    }
    assert admin.HANDLER_REFUSED <= REFUSED_CATALOG


def test_every_refused_catalog_method_declares_the_code() -> None:
    for name in REFUSED_CATALOG:
        binding = METHOD_REGISTRY.get(name)
        assert binding is not None, name
        declared = {error.code for error in binding.spec.errors}
        assert CODE in declared, name
    for name in REVOKES & set(METHOD_REGISTRY.names):
        binding = METHOD_REGISTRY.get(name)
        assert binding is not None, name
        declared = {error.code for error in binding.spec.errors}
        assert CODE not in declared, name
    assert getattr(ipc_errors, "USER_AGENT_IMMUTABLE", None) == CODE


def _ensured(tmp_path: Path):  # type: ignore[no-untyped-def]
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    install_retained_user_agent(app)
    agent = local_user_agent(app.agents.list(), OWNER)
    assert agent is not None
    app.handle("agent.create", {"name": "plain"})
    return app, agent


def _attempts(target: str) -> dict[str, dict[str, object]]:
    return {
        "agent.connector.prepare": {"name": target, "operation": "begin",
            "host": {"protocol": "mobe.external.v1", "capabilities": [], "host": "app",
                     "subject": "bot", "authorization": "1", "context": "work", "execution": "instance"}},
        "agent.connector.release": {"name": target, "operation": "end", "version": "a" * 32},
        "agent.model.configure": {"name": target, "operationId": "example-operation",
            "expectedBindingRevision": 0, "expectedCellRevision": 1,
            "configuration": {"authKind": "connection", "harness": "pi", "mode": "headless",
                              "model": "example-model", "connectionRef": "example-connection",
                              "configRevision": 1}},
        "agent.model.cancel": {"name": target, "operationId": "example-operation",
                               "expectedBindingRevision": 0},
        "agent.destroy.preview": {"name": target},
        "agent.reset.preview": {"name": target},
        "agent.harness-args.clear": {"name": target, "harness": "codex",
                                     "expectedHarnessArgs": {}},
        "agent.harness-args.set": {"name": target, "harness": "codex", "args": ["--x"],
                                   "expectedHarnessArgs": {}},
        "agent.provider.login": {"actor": target, "provider": "anthropic"},
        "agent.rename": {"name": target, "displayName": "me"},
        "agent.secret.grant": {"actor": target, "grantId": "g-1", "entryId": "e-1",
                               "fieldName": "f", "environmentNames": ["X"], "revision": 1},
        "agent.start": {"name": target, "harness": "codex"},
        "agent.stop": {"name": target},
        "agent.config.rebind": {"name": target, "source": "elsewhere"},
        "agent.grant": {"actor": target, "grantId": "g-1", "capability": "c", "scope": "s",
                        "revision": 1},
        "agent.migrate.execute": {"agent": target, "migrationId": "m-1"},
        "agent.migrate.preflight": {"agent": target, "manifest": {}},
        "agent.migrate.rollback": {"agent": target, "migrationId": "m-1",
                                   "authorizationWindow": {}},
        "agent.restore-policy": {"name": target, "policy": "always"},
        "agent.unblock": {"name": target},
    }


def _code(app, method: str, params: dict[str, object], origin: str | None) -> str | None:  # type: ignore[no-untyped-def]
    try:
        app.handle(method, params, _trusted_message_origin=origin)
    except DaemonRequestError as error:
        return error.code
    return None


@pytest.mark.parametrize("by", ["name", "uri"])
def test_every_refused_method_answers_the_dedicated_code(tmp_path: Path, by: str) -> None:
    app, agent = _ensured(tmp_path)
    target = USER_AGENT_NAME if by == "name" else agent.uri

    answers = {
        method: _code(app, method, params, "ipc")
        for method, params in _attempts(target).items()
    }

    assert set(answers) == REFUSED_CATALOG | REFUSED_LEGACY
    assert {method: code for method, code in answers.items() if code != CODE} == {}
    current = app.agents.get(USER_AGENT_NAME)
    assert current is not None and current.display == USER_AGENT_NAME
    assert dict(current.capabilities) == {"template": "user"}
    assert app.desired_state.load().harnesses == ()


_AUTHORIZATION = {ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.TARGET_NOT_AUTHORIZED, ipc_errors.LOCAL_OPERATOR_REQUIRED}


def _unauthorized_attempts(target: str) -> list[tuple[str, dict[str, object], str | None]]:
    """Each refused method as a worker, plus callers that carry a session identity."""

    attempts = [(method, params, "worker") for method, params in _attempts(target).items()]
    attempts.append(("agent.start", {"name": target, "harness": "external"}, "worker"))
    attempts += [
        (method, {**params, "sessionRef": "s-1"}, "ipc")
        for method, params in _attempts(target).items()
    ]
    attempts.append(("agent.provider.login",
                     {"actor": target, "provider": "anthropic", "makeDefault": True}, "worker"))
    return attempts


def test_an_unauthorized_caller_keeps_its_authorization_refusal(tmp_path: Path) -> None:
    """A caller refused for authorization on an ordinary agent is refused the same way here."""

    app, agent = _ensured(tmp_path)
    mismatched = {}
    authorization_refused = set()
    ordinary_attempts = _unauthorized_attempts("plain")
    for index, (method, params, origin) in enumerate(ordinary_attempts):
        ordinary = _code(app, method, params, origin)
        if ordinary not in _AUTHORIZATION:
            continue
        authorization_refused.add((method, origin, "makeDefault" in params))
        _, mine_params, _ = _unauthorized_attempts(agent.uri)[index]
        mine = _code(app, method, mine_params, origin)
        if mine != ordinary:
            mismatched[(method, origin)] = (ordinary, mine)

    assert {("agent.destroy.preview", "worker", False),
            ("agent.provider.login", "worker", True)} <= authorization_refused
    assert mismatched == {}


def test_the_destroy_preview_orders_authorization_first(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    for origin, expected in (("worker", ipc_errors.LOCAL_OPERATOR_REQUIRED), ("ipc", CODE)):
        with pytest.raises(DaemonRequestError) as raised:
            app.handle("agent.destroy.preview", {"name": agent.uri},
                       _trusted_message_origin=origin)
        assert raised.value.code == expected, origin


def test_reserved_name_input_stays_an_invalid_argument(tmp_path: Path) -> None:
    app, _agent = _ensured(tmp_path)

    for method, params in (
        ("agent.create", {"name": USER_AGENT_NAME}),
        ("agent.rename", {"name": "plain", "displayName": USER_AGENT_NAME}),
    ):
        with pytest.raises(DaemonRequestError) as raised:
            app.handle(method, params)
        assert raised.value.code == ipc_errors.INVALID_ARGUMENT, method


def test_reads_stay_allowed(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)

    row = app.handle("agent.get", {"name": agent.uri})["agent"]
    assert row["userAgent"] is True
    assert app.handle("agent.harness-args.get", {"name": agent.uri}) is not None
    assert app.handle("agent.grants", {"actor": agent.uri})["ok"] is True


def test_the_restore_policy_list_read_stays_allowed(tmp_path: Path) -> None:
    """``list: true`` is the read form; only exactly ``true`` reads, as in the handler."""

    app, agent = _ensured(tmp_path)

    for target in (USER_AGENT_NAME, agent.uri):
        listed = app.handle("agent.restore-policy", {"list": True, "name": target})
        assert listed["ok"] is True
        assert _code(app, "agent.restore-policy",
                     {"list": 1, "name": target, "policy": "always"}, "ipc") == CODE
