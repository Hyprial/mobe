"""Install a landed transcript and persist its stopped launch under the new incarnation."""

from dataclasses import replace
from uuid import uuid4

from mobe.core.app.application.actors.cell_admin.service import (
    _require_agent_cell,
    update_agent_cell,
)
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.domain.cells.model import CellMember
from mobe.kernel import HarnessLaunchSpec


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
    runtime, _ = gateway_binding(
        app,
        {"name": agent.actor, "member": member},
        supports=lambda harness, mode: (
            harness in {"claude", "codex", "pi"} and mode == "headless"
        ),
    )
    revision = runtime.cell.read()[0].revision
    snapshot = runtime.adopt_committed_selection(
        agent.agent_id,
        member,
        selection["model"],
        harness=spec.harness,
        operation_id=operation_id,
        expected_binding=0,
        expected_cell=revision,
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
        spec = HarnessLaunchSpec(
            landed.harness,
            landed.name,
            True,
            cwd=str(landed.cwd),
            session_ref=request.session_ref,
            status="stopped",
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
