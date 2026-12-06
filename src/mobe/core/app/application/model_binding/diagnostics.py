"""Read committed logical selections for the local owner's current harness members."""

import sqlite3

from mobe.core.app.application.actors.cell_admin.service import _is_user_agent_cell, _require_agent_cell
from mobe.core.runtime.agent.interface import LogicalConfiguration, inspect_directory
from mobe.error import codes
from mobe.kernel import DaemonRequestError


def model_gateway_report(app, list_models):
    try:
        selected = {
            (binding.agent_id, binding.member_id): binding.configuration.model
            for binding in app.desired_state.load().model_bindings
            if isinstance(binding.configuration, LogicalConfiguration)
        }
        members = []
        for agent in app.agents.list():
            if agent.owner != app.owner:
                continue
            cell = _require_agent_cell(app._cell_runtime, agent)
            if _is_user_agent_cell(agent, cell):
                continue
            for member in cell.members:
                if member.role == "harness":
                    key = (agent.agent_id, member.ref)
                    members.append((*key, selected.get(key)))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DaemonRequestError):
        raise DaemonRequestError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.") from None
    return inspect_directory(list_models, sorted(members))
