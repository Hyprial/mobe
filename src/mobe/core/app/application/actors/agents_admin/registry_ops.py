# Directory and routine discovery exclude the owner agent by default. Explicit lookups retain its record.
"""Agent administration: registry verbs, migration, destroy/stop and the daemon-internal runtime-launch custody."""
from __future__ import annotations
import contextlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4
from mobe.identity import (
    Agent,
    RUNTIME_HEADLESS,
    RUNTIME_INTERACTIVE,
    AgentConfig,
    AgentError,
    AgentHomeError,
    HandoverNotice,
    normalize_capabilities,
    name_taken_remedy,
    normalize_harness_args,
)
from mobe.kernel import WORKER_HARNESS, DaemonRequestError, DurationParseError, ipc_errors, parse_duration
from mobe.core.app.composition  import (
    DomainCommandError,
)
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.configuration.identity import (
    normalize_agent_recipient,
)
from mobe.kernel import (
    canonical_user_uri,
)
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _optional_positive_integer,
    _optional_string_param,
    _required_string,
)
from mobe.core.edge.adapters.provider.provider_key_management.legacy import LEGACY_SECRET_METHODS, NOT_HANDLED, dispatch as dispatch_legacy_secret

from .policies import handle_restore_policy
from .secret_fences import expected_secret_target

_AGENT_OPERATION_NAMESPACE = "agent"

def _canonical_holder_name(name: str) -> str:
    """Case-insensitive identity for holder names.

    A recipient URI's machine segment and a mesh holder (node id) name the
    same kind of thing, but nothing forces them to agree on casing, and a
    raw comparison would silently read a casing-only mismatch as "holder
    absent".  Every holder comparison must go through this normalizer.
    """
    return name.casefold()


class _AgentRegistryOpsMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def agent_request(self, method: str, params: JsonObject, *, expected_secret_agent=None, resume_token: str | None = None, entity_token: str | None = None) -> Any:
        target = expected_secret_target(self, method, params, expected_secret_agent)
        if method == "agent.create":
            from mobe.core.app.bootstrap.names import require_agent_name_available
            from mobe.core.domain.cells.interface import refuse_agent_create

            name = self.agents.native_actor(_required_string(params.get("name"), "name"))
            require_agent_name_available(self, name)
            refuse_agent_create(
                self.agents.get(name), params.get("capabilities"), owner=self.owner, harness=params.get("harness"),
            )
        if method in {
            "agent.config.rebind",
            "agent.migrate.preflight",
            "agent.migrate.execute",
            "agent.migrate.rollback",
        }:
            return self.agent_migration_request(method, params)
        if method in ("agent.grant", "agent.revoke", "agent.grants"):
            # L0: the local host operator records these facts. This ledger is
            # not a caller-authentication or runtime enforcement boundary.
            try:
                if method == "agent.grant":
                    from mobe.identity import (
                        AgentCapabilityGrantCompleted,
                        GrantAgentCapabilityCommand,
                    )

                    revision = _optional_positive_integer(params.get("revision"), "revision")
                    if revision is None:
                        raise ValueError("revision is required")
                    generation = self._agent_session_domains.agent.generation
                    event = self._agent_session_domains.call_agent(
                        GrantAgentCapabilityCommand(
                            f"{_AGENT_OPERATION_NAMESPACE}:grant:{uuid4().hex}",
                        _required_string(params.get("actor"), "actor"),
                            _required_string(params.get("grantId"), "grantId"),
                            _required_string(params.get("capability"), "capability"),
                            _required_string(params.get("scope"), "scope"),
                            canonical_user_uri(self.owner), revision,
                        ),
                        AgentCapabilityGrantCompleted,
                    )
                    if event.generation != generation or event.operation != "grant":
                        raise DomainCommandError(
                            "STALE_AGENT_GRANT", "agent grant completion fence mismatch"
                        )
                    assert event.grant is not None
                    return {"ok": True, "grant": event.grant.to_json()}
                if method == "agent.revoke":
                    from mobe.identity import (
                        AgentCapabilityGrantCompleted,
                        RevokeAgentCapabilityCommand,
                    )

                    generation = self._agent_session_domains.agent.generation
                    event = self._agent_session_domains.call_agent(
                        RevokeAgentCapabilityCommand(
                            f"{_AGENT_OPERATION_NAMESPACE}:revoke:{uuid4().hex}",
                            _required_string(params.get("actor"), "actor"),
                            _required_string(params.get("grantId"), "grantId"),
                            canonical_user_uri(self.owner),
                        ),
                        AgentCapabilityGrantCompleted,
                    )
                    if event.generation != generation or event.operation != "revoke":
                        raise DomainCommandError(
                            "STALE_AGENT_GRANT", "agent revoke completion fence mismatch"
                        )
                    return {"ok": True, "revoked": event.changed}
                actor = _optional_string_param(params.get("actor"), "actor")
                if params.get("audit") is True:
                    if actor is None:
                        raise ValueError("actor is required for audit")
                    entries = self._agent_session_domains.agent.read_grant_journal(actor)
                    return {"ok": True, "journal": [entry.to_json() for entry in entries]}
                grants = self._agent_session_domains.agent.read_capability_grants(actor)
                return {"ok": True, "grants": [grant.to_json() for grant in grants]}
            except (ValueError, TypeError, AgentError) as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
        if method in LEGACY_SECRET_METHODS:
            secret_params = (dict(params, expectedAgent=expected_secret_agent)
                             if expected_secret_agent is not None else params)
            handled = dispatch_legacy_secret(self, method, secret_params)
            if handled is not NOT_HANDLED:
                return handled
        if method == "agent.secret.grant":
            from mobe.identity import SecretSource
            from mobe.identity import (
                AgentSecretGrantCompleted, GrantAgentSecretCommand,
            )

            actor = _required_string(params.get("actor"), "actor")
            grant_id = _required_string(params.get("grantId"), "grantId")
            source_raw = _required_string(params.get("source"), "source")
            entry_id = _required_string(params.get("entryId"), "entryId")
            field_name = _required_string(params.get("fieldName"), "fieldName")
            raw_names = params.get("environmentNames")
            if not isinstance(raw_names, list) or not raw_names or any(
                not isinstance(item, str) or not item for item in raw_names
            ):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "environmentNames must be a non-empty string array",
                )
            revision = _optional_positive_integer(params.get("revision"), "revision")
            if revision is None:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "revision is required")
            try:
                source = SecretSource(source_raw)
                from mobe.identity import SecretResolver

                route_required = source is SecretSource.USER_PROVIDER and SecretResolver(
                    self.mobe_home, self._agent_registry,
                ).model_route_required(entry_id, field_name)
                home_token = (
                    self._agent_session_domains.agent.prevalidate_home(actor).entity_token
                    if source in {SecretSource.AGENT_PRIVATE, SecretSource.AGENT_SHARED} else None
                )
                generation = self._agent_session_domains.agent.generation
                event = self._agent_session_domains.call_agent(
                    GrantAgentSecretCommand(
                        f"{_AGENT_OPERATION_NAMESPACE}:secret-grant:{uuid4().hex}", actor, grant_id,
                        source, entry_id, field_name, tuple(raw_names), revision,
                        home_token, _optional_string_param(params.get("ownerActor"), "ownerActor"),
                        target_entity_token=None if target is None else target.entity_token,
                        route_required=route_required,
                    ),
                    AgentSecretGrantCompleted,
                )
                if event.generation != generation or event.operation != "grant":
                    raise DomainCommandError(
                        "STALE_AGENT_SECRET_GRANT",
                        "agent secret grant completion fence mismatch",
                    )
                assert event.grant is not None
                grant = event.grant
            except (ValueError, TypeError, AgentError) as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
            return {
                "ok": True,
                "grant": {
                    "actor": grant.actor,
                    "grantId": grant.grant_id,
                    "source": grant.source.value,
                    "entryId": grant.entry_id,
                    "fieldName": grant.field_name,
                    "environmentNames": list(grant.environment_names),
                    "revision": grant.revision,
                    "ownerActor": grant.owner_actor,
                    "ownerEntityToken": grant.owner_entity_token,
                },
            }
        if method == "agent.secret.list":
            actor = params.get("actor")
            if actor is not None and (not isinstance(actor, str) or not actor):
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "actor must be a non-empty string")
            constraints = {} if target is None else {
                "expected_uri": str(target.uri), "expected_created_at_ms": target.created_at_ms,
            }
            try:
                grants = self._agent_session_domains.agent.read_secret_inventory(actor, **constraints)
            except AgentError as error:
                if target is None:
                    raise
                raise DaemonRequestError(getattr(error, "code", "AGENT_ERROR"), str(error)) from error
            return {
                "ok": True,
                "grants": [
                    {
                        "actor": grant.actor,
                        "grantId": grant.grant_id,
                        "source": grant.source.value,
                        "entryId": grant.entry_id,
                        "fieldName": grant.field_name,
                        "environmentNames": list(grant.environment_names),
                        "revision": grant.revision,
                        "ownerActor": grant.owner_actor,
                        "ownerEntityToken": grant.owner_entity_token,
                    }
                    for grant in grants
                ],
            }
        if method == "agent.secret.revoke":
            from mobe.identity import (
                AgentSecretGrantCompleted, RevokeAgentSecretCommand,
            )

            actor = _required_string(params.get("actor"), "actor")
            grant_id = _required_string(params.get("grantId"), "grantId")
            try:
                generation = self._agent_session_domains.agent.generation
                event = self._agent_session_domains.call_agent(
                    RevokeAgentSecretCommand(
                        f"{_AGENT_OPERATION_NAMESPACE}:secret-revoke:{uuid4().hex}", actor, grant_id,
                    ),
                    AgentSecretGrantCompleted,
                )
                if event.generation != generation or event.operation != "revoke":
                    raise DomainCommandError(
                        "STALE_AGENT_SECRET_GRANT",
                        "agent secret revoke completion fence mismatch",
                    )
                revoked = event.changed
            except AgentError as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
            return {"ok": True, "revoked": revoked}
        if method == "agent.create":
            # Decision A5: the one creation path. `mobe agent create` calls it
            # directly; `mobe agent start` calls it first and only then launches a
            # harness, so a connector can never exist without an identity.
            reuse = params.get("existing") == "reuse"
            if "org" in params:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "agent.create does not accept an organization",
                )
            with self._main_agent_lock():
                existing = self.agents.current(name)
                if resume_token is not None and (existing is None or existing.entity_token != resume_token):
                    raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, "Agent changed during resume preflight.")
                fence_requested = any(key in params for key in ("expectedAgent", "expectedCwd", "expectedStopped"))
                if fence_requested and existing is None:
                    raise DaemonRequestError(ipc_errors.AGENT_NOT_FOUND, "Expected Agent no longer exists.")
                expected_agent = params.get("expectedAgent")
                if expected_agent is not None and (
                    expected_agent.get("uri") != existing.uri
                    or expected_agent.get("actor") != existing.actor
                    or expected_agent.get("createdAtMs") != existing.created_at_ms
                ):
                    raise DaemonRequestError(ipc_errors.AGENT_VERSION_CONFLICT, "Agent changed before create/update.")
                if "expectedCwd" in params and params.get("expectedCwd") != existing.cwd:
                    raise DaemonRequestError(ipc_errors.AGENT_VERSION_CONFLICT, "Agent working directory changed before create/update.")
                if params.get("expectedStopped") is True:
                    member_name = params.get("member") or name
                    member_state = next(
                        (
                            item.status
                            for item in self.desired_state.load().harnesses
                            if item.name == name and (item.member or name) == member_name
                        ),
                        None,
                    )
                    if member_state not in (None, "stopped"):
                        code = ipc_errors.AGENT_ALREADY_RUNNING if member_state == "running" else ipc_errors.AGENT_VERSION_CONFLICT
                        message = "Agent member is already running" if member_state == "running" else "Agent member is not stopped"
                        raise DaemonRequestError(code, message)
                if existing is not None and not reuse:
                    raise DaemonRequestError(
                        ipc_errors.AGENT_EXISTS,
                        f"the name {name!r} is already taken on this node "
                        f"({self.owner}@{self.node_id}) — {existing.uri} "
                        f"exists. One name is one agent, whether or not anything "
                        f"is currently running under it. {name_taken_remedy(name)}; "
                        f"to run this agent on a different "
                        f"harness, just start it there — that is a rebinding of "
                        f"the same agent, not a new one.",
                        {"actor": existing.uri, "agent": name},
                    )
                harness = params.get("harness")
                harness_name = harness if isinstance(harness, str) and harness else None
                requested_cwd = _optional_string_param(params.get("cwd"), "cwd")
                effective_cwd = requested_cwd
                if effective_cwd is None and (existing is None or harness_name is not None):
                    effective_cwd = self._agent_session_domains.agent.resolve_workspace_path(name)
                if existing is None:
                    config = params.get("config")
                    if config is None:
                        workspace = self._agent_session_domains.agent.resolve_workspace_path(name)
                        config = AgentConfig(str(Path(workspace).parent / "config")).to_json()
                    requested_fields = dict(
                        provider=_optional_string_param(
                            params.get("provider"), "provider"
                        ),
                        model=_optional_string_param(params.get("model"), "model"),
                        capabilities=normalize_capabilities(params.get("capabilities")),
                        harness_args=normalize_harness_args(params.get("harnessArgs")),
                        preferred_harness=_optional_string_param(
                            params.get("preferredHarness"), "preferredHarness"
                        )
                        or harness_name,
                    )
                    if entity_token is None:
                        self._invalidate_main_agent_claim_for(name)
                    agent = self.agents.create(
                        name,
                        cwd=effective_cwd,
                        config=config,
                        **requested_fields,
                        **({} if entity_token is None else {"entity_token": entity_token}),
                    )
            if existing is None:
                runtime = cell_runtime(self)
                registrar = getattr(self, "_agent_cell_registrar", None)
                if (
                    runtime is not None and registrar is not None
                    and runtime.lookup(agent.cell_id) is None
                ):
                    registrar.settle(agent.actor)
                self._declare_persona_route(agent.uri)
            else:
                agent = existing
                if harness_name is None:
                    self._prepare_managed_agent_home(agent)
            if existing is None and requested_cwd is None:
                self._agent_session_domains.agent.prepare_workspace(agent.actor)
            # A harness-bound create refuses a served agent before spawning a
            # TUI and otherwise returns A9 handover for the first turn.
            handover: HandoverNotice | None = None
            resume_before: Agent | None = None
            if harness_name is not None:
                from mobe.kernel import member_actor_uri

                member = params.get("member") or name
                runtime_uri = agent.uri if member == name else self._agent_address(member_actor_uri(name, member), agent.owner)
                with self._interactive_route_effect(agent.uri):
                    self._refuse_if_running(
                        runtime_uri,
                        harness=harness_name,
                        runtime=RUNTIME_HEADLESS if harness_name == WORKER_HARNESS else RUNTIME_INTERACTIVE,
                    )
                    if (
                        params.get("includeResumeSnapshot") is True
                        and existing is not None
                    ):
                        resume_before = self.agents.current(agent.uri)
                    if resume_token is not None and (resume_before is None or resume_before.entity_token != resume_token):
                        raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, "Agent changed before resume registration.")
                    agent = self._ensure_agent(
                        agent.uri, harness=harness_name,
                        expected_agent=(resume_before if resume_token is not None else existing if fence_requested else None),
                        cwd=effective_cwd,
                        prepare_existing_home=True,
                        provider=_optional_string_param(
                            params.get("provider"), "provider"
                        ),
                        model=_optional_string_param(params.get("model"), "model"),
                    )
                assert agent is not None
                if effective_cwd == self._agent_session_domains.agent.resolve_workspace_path(agent.actor) and (
                    harness_name == "pi" or not Path(effective_cwd).exists()
                ):
                    self._agent_session_domains.agent.prepare_workspace(agent.actor)
            if (
                harness_name is not None
                and params.get("member", name) == name
                and agent.last_harness is not None
                and agent.last_harness != harness_name
            ):
                handover = HandoverNotice(
                    actor=agent.uri,
                    previous_harness=agent.last_harness,
                    previous_session_id=agent.last_session_id,
                    next_harness=harness_name,
                )
            return {
                "ok": True,
                "created": existing is None,
                "agent": self.agent_status_json(agent),
                **(
                    {
                        "resumePreviousSnapshot": (
                            None if resume_before is None else resume_before.to_json()
                        ),
                        "resumeSnapshot": agent.to_json(),
                    }
                    if params.get("includeResumeSnapshot") is True
                    else {}
                ),
                **(
                    {"harnessHandover": handover.to_json()}
                    if handover is not None
                    else {}
                ),
            }
        if method == "agent.list":
            # Same per-request snapshot as ps: agent.list is the same loop
            # over agents[], so without it the storm only moves house.
            inactive_since = params.get("inactiveSince")
            inactivity_filter: tuple[int, int] | None = None
            if inactive_since is not None:
                try:
                    seconds = parse_duration(inactive_since, "inactiveSince")
                except DurationParseError as error:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT, str(error)
                    ) from error
                inactivity_filter = (
                    self._agent_registry.now_ms(),
                    int(seconds * 1_000),
                )
            self._retry_main_agent_if_pending()
            return self._agent_directory_listing(params, inactivity_filter)
        if method == "agent.home-census":
            from collections import Counter

            from mobe.core.domain.cells.user_agent.runtime import census_agents

            from mobe.identity import agent_home_mode

            def inside_home(path: str | None, home: Path) -> bool:
                if path is None:
                    return False
                try:
                    return Path(path).expanduser().resolve(strict=False).is_relative_to(
                        home.resolve(strict=False)
                    )
                except OSError:
                    return False

            rows: list[JsonObject] = []
            counts: Counter[tuple[str, str]] = Counter()
            legacy_home_root = (
                self._agent_registry.home_provisioner.agents_root
                if self._agent_registry.home_enabled
                else self.mobe_home / "agents"
            )
            unprovisioned = 0
            for agent in census_agents(self.agents.list(), params.get("actor")):
                # The census measures the legacy population too: a missing
                # home row is a finding (``homeProvisioned: false``), not a
                # reason to fail the whole read (the pre-fix command died on
                # the first unprovisioned agent with ``not-provisioned``).
                receipt = None
                try:
                    receipt = self._agent_registry.home_receipt(
                        agent.actor, require_ready=False
                    )
                except AgentHomeError as error:
                    if error.category != "not-provisioned":
                        raise
                    unprovisioned += 1
                home = (
                    Path(receipt.path) if receipt is not None
                    else legacy_home_root / agent.actor
                )
                harness = agent.preferred_harness or agent.last_harness
                mode, reason = agent_home_mode(agent, harness)
                display_harness = harness or "unknown"
                counts[(mode, display_harness)] += 1
                rows.append(
                    {
                        "actor": agent.actor,
                        "uri": agent.uri,
                        "preferredHarness": agent.preferred_harness,
                        "lastHarness": agent.last_harness,
                        "harness": harness,
                        "homeProvisioned": receipt is not None,
                        "explicitConfig": agent.config is not None,
                        "configInsideHome": (
                            False
                            if agent.config is None
                            else inside_home(agent.config.source, home)
                        ),
                        "cwdInsideHome": inside_home(agent.cwd, home),
                        "residentOrDsh": False,
                        "mode": mode,
                        "legacyReason": reason,
                    }
                )
            return {
                "ok": True,
                "readAtMs": self._agent_registry.now_ms(),
                "registry": {
                    "path": str(self._agent_registry.database),
                    "version": self._agent_session_domains.agent.version,
                },
                "agents": rows,
                "totals": {
                    "agents": len(rows),
                    "byModeHarness": [
                        {"mode": mode, "harness": harness, "count": count}
                        for (mode, harness), count in sorted(counts.items())
                    ],
                    "homeUnprovisioned": unprovisioned,
                },
            }
        if method == "agent.readiness":
            return self._agent_readiness(params)
        if method in {"agent.restore-policy", "agent.restore-threshold"}:
            return handle_restore_policy(
                method,
                params,
                authority=self._restore_policy,
                normalize_actor=self.agents.normalize_actor,
                submit_wake=self._submit_restore_wake,
            )
        if method == "agent.unblock":
            name = self.agents.actor_key(
                _required_string(params.get("name"), "name")
            )
            self.agents.require(name)
            changed = self.agents.unblock_agent(name)
            if changed:
                self.agents.record_activity(name)
            return {"actor": name, "changed": changed}
        if method == "agent.get":
            with self._worker_status_snapshot():
                if (planned := self.agents.find_destroy_plan(_required_string(params.get("name"), "name"))) is not None:
                    return {"ok": True, "agent": self._listed_agent_status(planned[1], True)}
                return {
                    "ok": True,
                    "agent": self.agent_status_json(self.agents.require(self.agents.actor_key(params["name"]))),
                }
        if method == "agent.resolve":
            # Read-only view of the message.send targeting pipeline, so the
            # CLI can validate a bare --from at command time without
            # reimplementing (and drifting from) the delivery boundary's
            # rules.  Ambiguity propagates as AMBIGUOUS_TARGET; an unknown
            # bare name is not an error here, it is reported as known=False
            # so the caller decides (durable-queue semantics stay legal).
            name = _required_string(params.get("name"), "name")
            normalized = normalize_agent_recipient(name)
            resolved = self._resolve_agent_alias(normalized)
            reason = "unknown"
            if resolved != normalized:
                reason = "alias"
            elif normalized == self.node_id:
                reason = "node"
            elif ":" in normalized:
                reason = "scheme"
            return {
                "ok": True,
                "input": name,
                "resolved": resolved,
                "known": reason != "unknown",
                "reason": reason,
            }
        if method == "pac.gc.preview":
            if self._pac_gc is None:
                raise DaemonRequestError(
                    "PAC_GC_UNAVAILABLE", "PAC GC service is unavailable"
                )
            return self._pac_gc.preview()
        raise DaemonRequestError(ipc_errors.METHOD_NOT_FOUND, f"unknown daemon method {method}")

    def _agent_directory_listing(
        self, params: JsonObject, inactivity_filter: tuple[int, int] | None = None,
    ) -> JsonObject:
        """The ``agent.list`` body, without the main-agent retry that precedes it.

        ``AgentDirectoryRevision`` reads through ``_agent_directory_rows`` so the
        revision and the response share one row loop (#1543).
        """

        with self._worker_status_snapshot():
            agents = []
            routine_candidates: list[str] = []
            for agent, deleting in self._listed_agents():
                if params.get("excludeWf") is True and agent.actor.startswith("wf-"):
                    continue
                if not deleting and inactivity_filter is not None and not self._agent_is_inactive(
                    agent,
                    now_ms=inactivity_filter[0],
                    threshold_ms=inactivity_filter[1],
                ):
                    continue
                agents.append(self._listed_agent_status(agent, deleting))
                routine_candidates.append(agent.uri)
            return {
                "ok": True,
                "agents": agents,
                "agentsWithoutRoutine": self._agents_without_routine(routine_candidates),
            }

    def _listed_agents(self) -> list[tuple[Any, bool]]:
        from mobe.core.domain.cells.user_agent.naming import is_user_agent

        rows = {(agent.actor, agent.entity_token): (agent, False) for agent in self.agents.list() if not is_user_agent(agent)}
        rows.update(((plan.name, plan.entity_token), (agent, True)) for plan, agent in self.agents.list_destroy_plans())
        return list(rows.values())

    def _listed_agent_status(self, agent, deleting):
        if not deleting:
            hints = self._agent_session_domains.agent.read_activity_hints(agent.actor).to_payload()
            return self.agent_status_json(agent, activity_hints=hints)
        row = replace(agent, cwd=None, config=None, model=None, capabilities={}, harness_args={}).to_json()
        row.pop("entityToken")
        return {**row, **self._agent_liveness.snapshot(agent.uri), **self._cell_run_state_field(agent.uri),
                "status": "deleting", "provider": None, "main": agent.is_main, "activityHints": {
                    "createdAtMs": agent.created_at_ms, "hasLastSessionId": bool(agent.last_session_id),
                    "agentHomeMtimeMs": None,
                }}

    def _agents_without_routine(self, candidates: list[str]) -> list[str]:
        bound_actors = {
            self.routine_actor_key(binding)
            for routine in (
                self._routine_service.list()["routines"]
                if self._routine_service is not None
                else []
            )
            if isinstance(routine, dict)
            and (binding := self._routine_binding(routine)) is not None
        }
        return [actor for actor in candidates if self.routine_actor_key(actor) not in bound_actors]

    def _agent_directory_rows(self, actors: frozenset[str] | None = None) -> dict[str, JsonObject | None]:
        """The revision reader (#1543): ``agent.list`` rows keyed by actor name.

        ``actors`` limits the rows to those agents (``None`` for one that is gone
        or not listed); the ``""`` row is the routine-less set, always reread.
        """

        with self._worker_status_snapshot():
            fresh = self._agent_session_domains.agent.fresh_heartbeats()
            listed = self._listed_agents()
            known = {name for agent, _ in listed for name in (agent.actor, agent.uri)}
            rows: dict[str, JsonObject | None] = {name: None for name in actors or () if name not in known}
            for agent, deleting in listed:
                if actors is None or agent.actor in actors or agent.uri in actors:
                    rows[agent.actor] = self._listed_agent_status(agent, deleting)
            routine = sorted(self._agents_without_routine([agent.uri for agent, _ in listed]))
            rows[""] = {"agentsWithoutRoutine": routine}
            deadlines = self._agent_session_domains.cells.row_deadlines
            self._agent_session_domains.agent.report_row_deadlines(
                {agent.uri: deadlines.get(agent.uri, (None, None)) for agent, _ in listed if agent.actor in rows},
                listed=frozenset(agent.uri for agent, _ in listed), fresh=fresh, full=actors is None,
            )
            return rows

    def _acquire_agent_runtime_launch(self, launch_token: str) -> Any:
        from mobe.identity import (
            AcquireAgentRuntimeLaunchCommand,
            AgentRuntimeLaunchLeaseCompleted,
        )

        event = self._agent_session_domains.call_agent_settled(
            AcquireAgentRuntimeLaunchCommand(
                f"{_AGENT_OPERATION_NAMESPACE}:runtime-launch:acquire:{uuid4().hex}",
                launch_token,
            ),
            AgentRuntimeLaunchLeaseCompleted,
        )
        if not event.acquired or not event.lease_token:
            raise DomainCommandError(
                "AGENT_RUNTIME_LAUNCH_NOT_ACQUIRED",
                "Agent runtime launch lease was not acquired",
            )
        return event

    def _release_agent_runtime_launch(
        self, lease_token: str, *, operation_id: str
    ) -> Any:
        from mobe.identity import (
            AgentRuntimeLaunchLeaseCompleted,
            ReleaseAgentRuntimeLaunchCommand,
        )

        return self._agent_session_domains.call_agent_settled(
            ReleaseAgentRuntimeLaunchCommand(
                f"{_AGENT_OPERATION_NAMESPACE}:runtime-launch:release:{uuid4().hex}",
                lease_token,
                operation_id,
            ),
            AgentRuntimeLaunchLeaseCompleted,
        )

    @contextlib.contextmanager
    def _agent_runtime_launch_custody(self, context: Any) -> Iterator[None]:
        if not getattr(context, "authority_prepared", False):
            yield
            return
        launch_token = getattr(context, "launch_token", None)
        if not isinstance(launch_token, str) or not launch_token:
            raise DomainCommandError(
                ipc_errors.AGENT_RUNTIME_CONTEXT_STALE,
                "authority-prepared runtime context has no launch token",
            )
        lease = self._acquire_agent_runtime_launch(launch_token)
        try:
            yield
        finally:
            try:
                self._release_agent_runtime_launch(
                    lease.lease_token,
                    operation_id=lease.correlation_id,
                )
            except Exception as error:  # noqa: BLE001 - custody remains visible
                self._log(
                    "error",
                    "agents",
                    "agent.runtime_launch.release_failed",
                    actor=lease.actor,
                    errorType=type(error).__name__,
                    detail=str(error),
                )
