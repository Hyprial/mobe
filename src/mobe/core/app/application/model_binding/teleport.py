# Decision record (file header; no inline comments by repository rule):
# - Headless teleports (``landing_mode == "stopped"``) persist ``headless=True``
#   with ``status="stopped"`` and adopt ``LogicalConfiguration(mode="headless")``.
# - Terminal-agent teleports (``landing_mode == "dormant"``) persist the dormant
#   row named by the hc-only design (``headless=False``, ``status="running"``
#   with no live hc terminal started on receive) and adopt the logical model
#   selection with ``mode="interactive"`` using ``gateway.check_mode`` so an
#   offline local model gateway still lands cleanly.  ``agy`` remains refused.
"""Install a landed transcript and persist its stopped or dormant launch under the new incarnation."""

from dataclasses import replace
from uuid import uuid4

from mobe.core.app.application.actors.cell_admin.service import (
    _require_agent_cell,
    update_agent_cell,
)
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.domain.cells.model import CellMember
from mobe.core.runtime.agent.interface import refuse
from mobe.error import codes
from mobe.kernel import HarnessLaunchSpec

SUPPORTED_HARNESSES = frozenset({"claude", "codex", "pi"})


def _adopt_interactive_selection(runtime, gateway, selection, harness, operation_id, revision):
    runtime.authorize = gateway.check_mode
    operation = runtime.configure_selection(
        operation_id,
        0,
        revision,
        {"model": selection["model"], "harness": harness, "mode": "interactive"},
    )
    binding = runtime.active_status().binding
    if (
        operation.phase != "finalized"
        or binding is None
        or binding.operation_id != operation_id
        or binding.binding_revision != operation.result_revision
    ):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "revision-mismatch")
    return {
        "bindingRef": binding.binding_ref,
        "bindingRevision": binding.binding_revision,
    }


def _adopt(app, agent, spec, selection, operation_id):
    if not isinstance(selection, dict) or selection.keys() - {
        "harness",
        "model",
        "member",
        "transcript",
    }:
        raise ValueError("Invalid landed logical selection")
    if selection.get("harness") != spec.harness or not isinstance(
        selection.get("transcript"), dict
    ):
        raise ValueError("Landed selection does not match the declared harness")
    member = selection.get("member", agent.uri)
    if not isinstance(member, str) or not member.strip() or member != member.strip():
        raise ValueError("Invalid landed member")
    app._agent_cell_registrar.settle(agent.actor)
    cell = _require_agent_cell(app._cell_runtime, agent)
    if not any(item.ref == member for item in cell.members):
        members = [
            item.to_json() for item in (*cell.members, CellMember(member, "harness"))
        ]
        update_agent_cell(
            app,
            {
                "name": agent.actor,
                "expectedRevision": cell.revision,
                "members": members,
            },
            expected_agent_id=agent.agent_id,
        )
    expected_mode = "headless" if spec.headless else "interactive"
    runtime, gateway = gateway_binding(
        app,
        {"name": agent.actor, "member": member},
        supports=lambda harness, mode: (
            harness in SUPPORTED_HARNESSES and mode == expected_mode
        ),
    )
    revision = runtime.cell.read()[0].revision
    if spec.headless:
        snapshot = runtime.adopt_committed_selection(
            agent.agent_id,
            member,
            selection["model"],
            harness=spec.harness,
            operation_id=operation_id,
            expected_binding=0,
            expected_cell=revision,
        )
    else:
        snapshot = _adopt_interactive_selection(
            runtime, gateway, selection, spec.harness, operation_id, revision
        )
    return replace(
        spec,
        model=selection["model"],
        model_binding=snapshot,
        member=agent.actor if member == agent.uri else member,
    )


class LandingState:
    def __init__(self, app):
        self.app = app

    def prepare(self, landed, request, selection):
        agent = self.app.agents.require(landed.name)
        if agent.entity_token != landed.entity_token:
            raise ValueError("Landed incarnation changed")
        if landed.harness not in SUPPORTED_HARNESSES:
            raise ValueError(f"Unsupported landed harness: {landed.harness!r}")
        landing_mode = getattr(request, "landing_mode", "stopped")
        if landing_mode == "stopped":
            headless = True
            status = "stopped"
        elif landing_mode == "dormant":
            headless = False
            status = "running"
        else:
            raise ValueError(f"Unsupported landing mode: {landing_mode!r}")
        spec = HarnessLaunchSpec(
            landed.harness,
            landed.name,
            headless,
            cwd=str(landed.cwd),
            session_ref=request.session_ref,
            status=status,
        )
        if selection is not None:
            return _adopt(self.app, agent, spec, selection, request.operation_id)
        if spec.session_ref is not None:
            self.app._require_resumable_session(spec, spec.session_ref)
        return spec

    def persist(self, landed, spec):
        if self.app.agents.require(spec.name).entity_token != landed.entity_token:
            raise ValueError("Landed incarnation changed")
        self.app.desired_state.upsert_harness(spec, require_absent=True)

    def undo_landing(self, registry, landed):
        from mobe.core.app.application.model_binding.cleanup import (
            mark_destroy,
            purge_deleted,
            rollback_destroy,
        )

        agent = registry.require(landed.name)
        if agent.entity_token != landed.entity_token:
            raise ValueError("Landed incarnation changed")
        attempt = f"teleport-rollback:{uuid4().hex}"
        mark_destroy(self.app, agent, attempt)
        try:
            registry.destroy_landing_home(
                landed.name, expected_entity_token=landed.entity_token
            )
        except Exception:
            rollback_destroy(self.app, agent, attempt)
            raise
        purge_deleted(self.app, agent.agent_id, agent.entity_token, attempt)
