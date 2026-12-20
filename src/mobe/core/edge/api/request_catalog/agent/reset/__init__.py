"""``agent.reset.preview`` / ``agent.reset`` handlers.

The confirmation caller and session binding are the destroy pair's
(:func:`..preview.confirmation_caller`), so only the local operator process
topology is admitted (#1582): a process the daemon manages is refused with
``LOCAL_OPERATOR_REQUIRED``.  The daemon application owns the
preview registry, the runtime stop and every cleared store.  A code outside
the declared set leaves as ``DAEMON_ERROR``.
"""

from __future__ import annotations

from mobe.kernel import DaemonRequestError, ipc_errors

from ..entity import translated_agent_errors
from .specs import ERROR_CODES, EXECUTE, PREVIEW
from ...preview import confirmation_caller as _caller

_DECLARED = frozenset((*ERROR_CODES, ipc_errors.USER_AGENT_IMMUTABLE))


def admit(app, params, *, trusted_message_origin=None):
    _caller(app, params, trusted_message_origin)


def _declared(error):
    code = getattr(error, "code", ipc_errors.DAEMON_ERROR)
    if code in _DECLARED:
        return error if isinstance(error, DaemonRequestError) else DaemonRequestError(code, str(error))
    return DaemonRequestError(ipc_errors.DAEMON_ERROR, "Agent reset did not complete; inspect the Agent before a new preview")


def preview(app, params, *, trusted_message_origin=None):
    from mobe.core.domain.cells.interface import refuse_user_agent_target

    caller, session = _caller(app, params, trusted_message_origin)
    refuse_user_agent_target(app.agents, params["name"], "reset")
    try:
        with translated_agent_errors():
            return app.agent_reset_preview(PREVIEW, params["name"], caller=caller, session=session)
    except Exception as error:
        raise _declared(error) from error


def execute(app, params, *, trusted_message_origin=None):
    caller, session = _caller(app, params, trusted_message_origin)
    try:
        with translated_agent_errors():
            return app.agent_reset(EXECUTE, params, caller=caller, session=session)
    except Exception as error:
        raise _declared(error) from error


BINDINGS = ((PREVIEW, preview), (EXECUTE, execute))
