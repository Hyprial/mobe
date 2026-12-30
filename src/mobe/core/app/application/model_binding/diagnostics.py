"""Read committed logical selections for the local owner's current harness members."""

import sqlite3

from mobe.core.domain.cells.interface import owned_harness_members
from mobe.core.runtime.agent.interface import inspect_directory
from mobe.error import codes
from mobe.kernel import DaemonRequestError


def model_catalog_report(app, list_models):
    try:
        selected = {
            (binding.agent_id, binding.member_id): binding.configuration.model
            for binding in app.desired_state.load().model_bindings
        }
        members = [(*key, selected.get(key)) for key in owned_harness_members(
            app._cell_runtime, app.agents.list(), app.owner
        )]
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DaemonRequestError):
        raise DaemonRequestError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.") from None
    return inspect_directory(list_models, sorted(members))


def model_impact_members(app):
    """Return only saved selections of the current owner's active local harness members."""
    try:
        agents = list(app.agents.list())
        current = {agent.agent_id: agent.is_main for agent in agents if agent.owner == app.owner}
        members = set(owned_harness_members(app._cell_runtime, agents, app.owner))
        return [
            (row.agent_id, row.member_id, row.configuration.harness, row.configuration.model, current[row.agent_id])
            for row in app.desired_state.load().model_bindings
            if (row.agent_id, row.member_id) in members and row.agent_id in current
        ]
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DaemonRequestError):
        raise DaemonRequestError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.") from None
