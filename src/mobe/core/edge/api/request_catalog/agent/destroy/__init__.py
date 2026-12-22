"""Confirmed deletion reuses Agent reservations and the daemon preview registry.

The socket's OS access control is the administrative trust boundary: every
local IPC caller is admitted, Agent sessions included, and any other origin is
refused with LOCAL_OPERATOR_REQUIRED (#1637).  The relay allowlist is unchanged.
The admitted GUI frame, when present, only narrows the confirmation binding.
The owner's user agent is refused at preview (UA1b): it is the owner's
identity on this machine, and confirmation needs a preview.
"""

from __future__ import annotations

from mobe.core.edge.api.ports import AgentPort
from mobe.error import codes
from mobe.kernel import DaemonRequestError, ipc_errors

from ..entity import refuse_main_agent_target, translated_agent_errors
from .specs import ERROR_CODES, EXECUTE, PREVIEW
from ...preview import confirmation_caller as _caller


def admit(app: AgentPort, params, *, trusted_message_origin=None):
    _caller(app, trusted_message_origin)


def _failure(error):
    code = getattr(error, "code", ipc_errors.DAEMON_ERROR)
    if code not in ERROR_CODES:
        code = ipc_errors.DAEMON_ERROR
    data = getattr(error, "data", None) if code == codes.MODEL_CONFIGURATION_INCOMPLETE else None
    return DaemonRequestError(code, "Agent deletion did not complete; inspect the Agent before a new preview", data=data)


def preview(app: AgentPort, params, *, trusted_message_origin=None):
    from mobe.core.domain.cells.interface import refuse_user_agent_target

    caller, session = _caller(app, trusted_message_origin)
    refuse_user_agent_target(app.agents, params["name"], "destroy")
    refuse_main_agent_target(app.agents, params["name"], "destroy")
    try:
        with translated_agent_errors():
            return app.agent_destroy_preview(PREVIEW, params["name"], caller=caller, session=session)
    except Exception as error:
        raise _failure(error) from error


def execute(app: AgentPort, params, *, trusted_message_origin=None):
    caller, session = _caller(app, trusted_message_origin)
    with translated_agent_errors():
        return app.agent_destroy(EXECUTE, params, caller=caller, session=session)


BINDINGS = ((PREVIEW, preview), (EXECUTE, execute))
