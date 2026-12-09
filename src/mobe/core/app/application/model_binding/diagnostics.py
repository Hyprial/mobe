"""Read committed logical selections for the local owner's current harness members."""

import sqlite3

from mobe.core.domain.cells.interface import owned_harness_members
from mobe.core.runtime.agent.interface import LogicalConfiguration, inspect_directory
from mobe.error import codes
from mobe.kernel import DaemonRequestError


def model_catalog_report(app, gateway):
    try:
        selected = {
            (binding.agent_id, binding.member_id): binding.configuration
            for binding in app.desired_state.load().model_bindings
            if isinstance(binding.configuration, LogicalConfiguration)
        }
        ordinary, decisions = [], []
        for key in owned_harness_members(app._cell_runtime, app.agents.list(), app.owner):
            config = selected.get(key)
            group = decisions if config and config.harness == "jev" else ordinary
            group.append((*key, config.model if config else None))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DaemonRequestError):
        raise DaemonRequestError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.") from None
    report = inspect_directory(gateway.list_models, sorted(ordinary))
    if decisions:
        decision_report = inspect_directory(gateway.decision_models, decisions)
        if decision_report["catalog"] == "unavailable":
            report["catalog"] = "unavailable"
        report["members"].extend(decision_report["members"])
        report["members"].sort(key=lambda row: (row["agentId"], row["member"]))
    return report
