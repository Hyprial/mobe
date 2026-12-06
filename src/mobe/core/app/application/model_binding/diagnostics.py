"""Read committed logical selections for the local owner's current harness members."""

import sqlite3

from mobe.core.domain.cells.interface import owned_harness_members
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
        members = [(*key, selected.get(key)) for key in owned_harness_members(
            app._cell_runtime, app.agents.list(), app.owner
        )]
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DaemonRequestError):
        raise DaemonRequestError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.") from None
    return inspect_directory(list_models, sorted(members))
