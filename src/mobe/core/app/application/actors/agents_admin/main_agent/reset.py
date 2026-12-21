# Decision record (d-main-agent-impl, 2026-12-20, #1518):
# - ``agent.reset`` returns an Agent to the state a harness-less
#   ``agent.create`` produces.  It stops the runtime first, then removes the
#   Agent's launch specs (through the same lifecycle deactivation destroy
#   uses; the application never writes desired harness rows itself) and
#   stored model bindings, resets its cell to the
#   fresh shape (one harness member named by the Agent address, no
#   ``cell.entry``, no member kind or model; other cell params such as the
#   responsibility stay), and clears the record's harness fields with
#   ``Agent.harness_cleared`` (cwd back to the daemon's default workspace).  Address, display name, avatar, memory, conversations,
#   group memberships and the main marker are kept.
# - Confirmation mirrors destroy: the preview issues an operationId bound to
#   caller, transport session and the Agent incarnation; execute accepts only
#   that id, refuses a changed incarnation with PREVIEW_STALE and replays a
#   completed result.
# - #1731 (2026-12-21): preview and result carry ``displayName`` with the
#   meaning it has in ``agent.list`` (null when the owner set none), and list
#   ``main`` as kept only for the main Agent.
"""``agent.reset.preview`` / ``agent.reset`` on the daemon application."""

from __future__ import annotations

from typing import Any

from mobe.core.app.application.messaging.subscription import agent_directory_batch
from mobe.kernel import DaemonRequestError, ipc_errors

CLEARED = ("harness", "modelBindings", "launchSpecs", "harnessArgs", "cwd",
           "preferredHarness", "provider", "model", "lastHarness", "lastSessionId",
           "runtimeCapabilities")
KEPT = ("address", "displayName", "avatar", "memory", "conversations", "groups", "main")
SUMMARY = (
    "Stop this Agent and clear its harness, model and launch settings. "
    "Its address, name, memory, conversations and groups are kept."
)


def _kept(agent: Any) -> list[str]:
    return [item for item in KEPT if item != "main" or agent.is_main]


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
        record = self._agent_reset_previews().issue(
            spec, {"name": agent.actor}, caller=caller, session=session,
            summary=SUMMARY, resource_version=agent.entity_token,
        )
        return {"ok": True, "actor": agent.uri, "agent": agent.actor,
                "displayName": agent.display_name, "main": agent.is_main,
                "operationId": record.operation_id, "expiresAt": record.expires_at_ms,
                "summary": SUMMARY, "running": running,
                "clears": list(CLEARED), "keeps": _kept(agent)}

    def agent_reset(self, spec: Any, params: Any, *, caller: str, session: str) -> dict[str, Any]:
        registry = self._agent_reset_previews()
        record = registry.lookup(spec, params, caller=caller, session=session)
        if record.claimed:
            return _replay(record)
        claimed = False
        try:
            current = self.agents.current(record.params["name"])
            if current is None or current.entity_token != record.resource_version:
                raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent incarnation changed; preview again")
            receipt = registry.claim(spec, params, caller=caller, session=session,
                                     resource_version=current.entity_token,
                                     expected_digest=record.params_digest)
            if receipt.completed:
                raise _Completed(receipt)
            claimed = True
            result = self._reset_agent(current)
            registry.complete(record.operation_id, result)
            return result
        except _Completed as completed:
            return _replay(completed.record)
        except BaseException as error:
            if claimed:
                code = getattr(error, "code", ipc_errors.DAEMON_ERROR)
                registry.complete(record.operation_id, {
                    "ok": False, "code": code if isinstance(code, str) else ipc_errors.DAEMON_ERROR,
                    "message": "Agent reset did not complete; inspect the Agent before a new preview",
                })
            raise

    def _reset_agent(self, agent: Any) -> dict[str, Any]:
        """One batch: the directory revision bumps at most once, also when a step fails."""
        with agent_directory_batch(self):
            return self._reset_agent_steps(agent)

    def _reset_agent_steps(self, agent: Any) -> dict[str, Any]:
        stopped = self._stop_agent_runtime(agent.actor, keep=None)
        self.desired_state.model_binding_store.clear_agent_bindings(agent.agent_id)
        self._reset_agent_cell(agent)
        domain = self._agent_session_domains.agent
        current = self.agents.require(agent.actor)
        self.agents.save(current.harness_cleared(
            str(domain.resolve_workspace_path(current.actor))
        ))
        domain.prepare_workspace(current.actor)
        self._log("info", "agents", "agent.reset", actor=agent.uri, stopped=stopped)
        return {"ok": True, "reset": True, "actor": agent.uri, "agent": agent.actor,
                "displayName": agent.display_name, "main": agent.is_main, "stopped": stopped,
                "cleared": list(CLEARED), "kept": _kept(agent)}

    def _reset_agent_cell(self, agent: Any) -> None:
        from mobe.core.app.composition.cells import cell_runtime

        if cell_runtime(self) is None:
            return
        cell = self._ipc_agent_cell_get({"name": agent.actor}, trusted_message_origin="ipc")["cell"]
        params = {key: value for key, value in cell["params"].items()
                  if key not in ("cell.entry", "cell.members")}
        members = [{"ref": agent.uri, "role": "harness"}]
        if cell["members"] == members and params == cell["params"]:
            return
        self._ipc_agent_cell_update({
            "name": agent.actor, "expectedRevision": cell["revision"],
            "members": members, "params": params,
        }, trusted_message_origin="ipc")
