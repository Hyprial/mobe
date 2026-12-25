# Decision record (d-main-agent-impl, 2026-12-20, #1518):
# - ``agent.reset`` returns an Agent to the state a harness-less
#   ``agent.create`` produces.  It stops the runtime first, then removes the
#   Agent's launch specs (through the same lifecycle deactivation destroy
#   uses; the application never writes desired harness rows itself). It then
#   rechecks cell removals, clears stored model bindings, resets the cell to
#   the fresh shape (one harness member named by the Agent address, no
#   ``cell.entry``, no member kind or model; other cell params such as the
#   responsibility stay), and clears the record's harness fields with
#   ``Agent.harness_cleared`` (cwd back to the daemon's default workspace).
#   Address, display name, avatar, memory, conversations, group memberships
#   and the main marker are kept.
# - Confirmation mirrors destroy: the preview issues an operationId bound to
#   caller, transport session and the Agent incarnation; execute accepts only
#   that id, refuses a changed incarnation with PREVIEW_STALE and replays a
#   completed result.  The id is also bound to the removed items the preview
#   listed: a custom rule or extra member that appeared since is refused the
#   same way, so nothing is removed unseen; other cell edits do not matter.
#   After the runtime stops, reset rechecks removals using the cell snapshot
#   that supplies the update and its expected revision.  The daemon also writes
#   cells itself (it seeds default rules), so a revision conflict reads and
#   compares again; only changed removals, or a cell that keeps changing for
#   ``CELL_ATTEMPTS`` reads, require a new preview.
# - #1731 (2026-12-21): preview and result carry ``displayName`` with the
#   meaning it has in ``agent.list`` (null when the owner set none), and list
#   ``main`` as kept only for the main Agent.
# - #1741 (2026-12-21): execute first checks what a later step would fail on
#   and can be known up front: the cell update (organization source, structure)
#   and the Agent's private workspace, which is prepared here instead of last.
#   A refusal states the reason, changes no setting and comes before the
#   operationId is claimed, so the same confirmation works once it is fixed.
#   A workspace refusal names a neutral reason; the path and the failed check
#   go to the daemon log only (A8: no host paths on the request surface).
# - Platforms (2026-12-21): adapter members stay in the cell with their data
#   and connections, because reset clears how the Agent runs, not where it is
#   reachable; the owner disconnects a platform separately.  ``adapters`` is
#   listed as kept only when the cell has an adapter member.
# - Removed items (t1rd 2026-12-21): a harness member's tool rules go with the
#   harness, and a harness chosen later runs with the default rules.  A custom
#   ``deny`` therefore leads the cleared list, before a custom ``allow``, so a
#   loosened permission is seen first; callers keep this order.  Rules equal to
#   the seeded defaults are not custom, nor are seeded ``deny`` rules a main
#   Agent lacks: they never apply to it (#1652).  ``removedMembers`` names the extra
#   harness members; ``cell.entry`` belongs to the default harness.
"""``agent.reset.preview`` / ``agent.reset`` on the daemon application."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from mobe.core.app.application.actors.cell_admin import adapter_members, check_agent_cell_update
from mobe.core.app.application.messaging.subscription import agent_directory_batch
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError, ipc_errors

CLEARED = ("customDeny", "customAllow", "harness", "modelBindings", "cwd", "launchSpecs",
           "harnessArgs", "preferredHarness", "provider", "model", "lastHarness", "lastSessionId",
           "runtimeCapabilities")
KEPT = ("address", "displayName", "avatar", "memory", "conversations", "groups", "adapters", "main")
CELL_ATTEMPTS = 5
SUMMARY = (
    "Stop this Agent and clear its harness, model and launch settings. "
    "Its address, name, memory, conversations and groups are kept."
)


def _early_stale() -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.PREVIEW_STALE,
        "the Agent or what this reset removes changed since the preview; preview again")


def _late_stale() -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.PREVIEW_STALE,
        "The reset did not finish because the Agent changed since the preview. "
        "The Agent may have been stopped. Run the preview again.",
    )


def _revision_conflict(error: DaemonRequestError) -> bool:
    return (error.code == ipc_errors.INVALID_ARGUMENT and isinstance(error.data, dict)
            and {"expected", "current"} <= error.data.keys())


def _refused(code: str, reason: str) -> DaemonRequestError:
    return DaemonRequestError(code, f"Agent reset was refused and nothing was changed: {reason}")


def _workspace_reason(error: AgentError) -> str:
    if "workspace-git" in str(error):
        return "the Agent's workspace cannot be version-controlled"
    return "the Agent's workspace is not a private directory of this account"


def _removed(agent: Any, cell: dict[str, Any] | None) -> dict[str, list[str]]:
    """The ``cleared`` items and extra harness members a reset of *agent* removes."""

    from mobe.core.app.composition.cells import custom_tool_rules

    custom = () if cell is None else custom_tool_rules(agent, cell)
    members = [] if cell is None else [
        member["ref"] for member in cell["members"]
        if member["ref"] != agent.uri and member not in adapter_members(cell)
    ]
    return {"cleared": [item for item in CLEARED if item in custom or not item.startswith("custom")],
            "members": members}


def _previewed_version(agent: Any, removed: dict[str, list[str]]) -> str:
    """What a confirmation covers: this incarnation and the items listed as removed."""

    return json.dumps([agent.entity_token, removed["cleared"], removed["members"]])


class _Completed(Exception):
    def __init__(self, record: Any) -> None:
        self.record = record


def _replay(record: Any) -> dict[str, Any]:
    result = record.result
    if result is None:
        raise DaemonRequestError(ipc_errors.OPERATION_IN_PROGRESS, "reset is in progress")
    if result.get("ok") is False:
        raise DaemonRequestError(result["code"], result["message"])
    return dict(result)


class _AgentResetMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _agent_reset_previews(self) -> Any:
        return self._reset_preview_registry

    def _agent_launch_specs(self, agent: Any) -> tuple[Any, ...]:
        return tuple(
            spec for spec in self.desired_state.load().harnesses_to_stop()
            if (spec.name, spec.pinned_owner or self.owner) == (agent.actor, agent.owner)
        )

    def agent_reset_preview(self, spec: Any, name: str, *, caller: str, session: str) -> dict[str, Any]:
        agent = self.agents.require(name)
        running = bool(self._agent_launch_specs(agent)) or (
            self._agent_liveness.binding(agent.uri) is not None
        )
        removed = _removed(agent, self._reset_cell(agent))
        record = self._agent_reset_previews().issue(
            spec, {"name": agent.actor}, caller=caller, session=session,
            summary=SUMMARY, resource_version=_previewed_version(agent, removed),
        )
        return {"ok": True, "actor": agent.uri, "agent": agent.actor,
                "displayName": agent.display_name, "main": agent.is_main,
                "operationId": record.operation_id, "expiresAt": record.expires_at_ms,
                "summary": SUMMARY, "running": running,
                "clears": removed["cleared"], "removedMembers": removed["members"],
                "keeps": self._kept(agent)}

    def agent_reset(self, spec: Any, params: Any, *, caller: str, session: str) -> dict[str, Any]:
        registry = self._agent_reset_previews()
        record = registry.lookup(spec, params, caller=caller, session=session)
        if record.claimed:
            return _replay(record)
        claimed = False
        try:
            current = self.agents.current(record.params["name"])
            removed = None if current is None else _removed(current, self._reset_cell(current))
            if removed is None or _previewed_version(current, removed) != record.resource_version:
                raise _early_stale()
            self._refuse_unready_reset(current, removed)
            receipt = registry.claim(spec, params, caller=caller, session=session,
                                     resource_version=record.resource_version,
                                     expected_digest=record.params_digest)
            if receipt.completed:
                raise _Completed(receipt)
            claimed = True
            result = self._reset_agent(current, removed)
            registry.complete(record.operation_id, result)
            return result
        except _Completed as completed:
            return _replay(completed.record)
        except BaseException as error:
            if claimed:
                code = getattr(error, "code", ipc_errors.DAEMON_ERROR)
                message = (str(error) if code == ipc_errors.PREVIEW_STALE else
                           "Agent reset did not complete; inspect the Agent before a new preview")
                registry.complete(record.operation_id, {
                    "ok": False, "code": code if isinstance(code, str) else ipc_errors.DAEMON_ERROR,
                    "message": message,
                })
            raise

    def _refuse_unready_reset(self, agent: Any, removed: dict[str, list[str]]) -> None:
        """Raise the reason a later step would fail, before any setting changes."""

        def check(cell: dict[str, Any] | None) -> None:
            update = self._cell_reset(agent, cell)
            if update is not None:
                check_agent_cell_update(self, update)

        try:
            self._on_current_cell(agent, removed, check, _early_stale)
        except DaemonRequestError as error:
            if error.code == ipc_errors.PREVIEW_STALE:
                raise
            raise _refused(error.code, str(error)) from error
        domain = self._agent_session_domains.agent
        try:
            domain.prepare_workspace(agent.actor)
        except AgentError as error:
            self._log("warn", "agents", "agent.reset.workspace_refused", actor=agent.uri,
                      workspace=str(domain.resolve_workspace_path(agent.actor)), detail=str(error))
            raise _refused(error.code, f"{_workspace_reason(error)}; the daemon log has the "
                           "details. Fix it, then reset again") from error

    def _reset_agent(self, agent: Any, removed: dict[str, list[str]]) -> dict[str, Any]:
        """One batch: the directory revision bumps at most once, also when a step fails."""
        with agent_directory_batch(self):
            return self._reset_agent_steps(agent, removed)

    def _reset_agent_steps(self, agent: Any, removed: dict[str, list[str]]) -> dict[str, Any]:
        from mobe.core.app.terminals.member_end import end_agent_programs

        if problem := end_agent_programs(self, agent, "reset it"):
            raise DaemonRequestError(ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, f"Nothing was reset. {problem}")
        stopped = self._stop_agent_runtime(agent.actor, keep=None)
        self._reset_agent_cell(agent, removed)
        domain = self._agent_session_domains.agent
        current = self.agents.require(agent.actor)
        self.agents.save(current.harness_cleared(
            str(domain.resolve_workspace_path(current.actor))
        ))
        self._log("info", "agents", "agent.reset", actor=agent.uri, stopped=stopped)
        return {"ok": True, "reset": True, "actor": agent.uri, "agent": agent.actor,
                "displayName": agent.display_name, "main": agent.is_main, "stopped": stopped,
                "cleared": removed["cleared"], "removedMembers": removed["members"],
                "kept": self._kept(agent)}

    def _reset_agent_cell(self, agent: Any, removed: dict[str, list[str]]) -> None:
        def write(cell: dict[str, Any] | None) -> None:
            update = self._cell_reset(agent, cell)
            self.desired_state.model_binding_store.clear_agent_bindings(agent.agent_id)
            if update is not None:
                self.agent_cell_update(update, trusted_message_origin="ipc")

        self._on_current_cell(agent, removed, write, _late_stale)

    def _on_current_cell(
        self, agent: Any, removed: dict[str, list[str]],
        step: Callable[[dict[str, Any] | None], None], stale: Callable[[], DaemonRequestError],
    ) -> None:
        """Run *step* on a cell that loses only *removed*, again when the cell changed under it."""

        for _ in range(CELL_ATTEMPTS):
            cell = self._reset_cell(agent)
            if _removed(agent, cell) != removed:
                raise stale()
            try:
                return step(cell)
            except DaemonRequestError as error:
                if not _revision_conflict(error):
                    raise
        raise stale()

    def _kept(self, agent: Any) -> list[str]:
        absent = set() if agent.is_main else {"main"}
        cell = self._reset_cell(agent)
        if cell is None or not adapter_members(cell):
            absent.add("adapters")
        return [item for item in KEPT if item not in absent]

    def _reset_cell(self, agent: Any) -> dict[str, Any] | None:
        from mobe.core.app.composition.cells import cell_runtime

        if cell_runtime(self) is None:
            return None
        return self.agent_cell_get({"name": agent.actor}, trusted_message_origin="ipc")["cell"]

    def _cell_reset(self, agent: Any, cell: dict[str, Any] | None) -> dict[str, Any] | None:
        """The update that gives the cell its fresh shape; None when it already has it."""

        if cell is None:
            return None
        adapters = adapter_members(cell)
        declared = cell["params"].get("cell.members")
        details = {member["ref"]: declared[member["ref"]] for member in adapters
                   if isinstance(declared, dict) and member["ref"] in declared}
        params = {key: value for key, value in cell["params"].items()
                  if key not in ("cell.entry", "cell.members")}
        if details:
            params["cell.members"] = details
        members = [{"ref": agent.uri, "role": "harness"}, *adapters]
        if cell["members"] == members and params == cell["params"]:
            return None
        return {"name": agent.actor, "expectedRevision": cell["revision"],
                "members": members, "params": params}
