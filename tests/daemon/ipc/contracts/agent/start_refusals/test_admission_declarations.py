"""Model admission refusals that agent.start raises keep their own code.

Decision record (provider retirement, 2026-12-09)
- The launch-preparation and admission helpers raise four phase/reason groups
  that the agent.start declaration did not list, so registry validation turned
  each into DAEMON_ERROR: MODEL_RESUME_MISMATCH and MODEL_CONFIGURATION_CONFLICT
  with admission/model-mismatch and MODEL_CONFIGURATION_INVALID with
  bind/binding-format (logical.prepare_launch), and MODEL_COMBINATION_UNSUPPORTED
  with admission/model-mismatch (admission, a start model other than the bound
  one).
- Each group is raised through the real helper that raises it in production,
  from the agent.start handler, and must reach the caller with its own code and
  data. MODEL_SESSION_BUSY admission/session-reserved was declared before and
  is the known answer that shows the stand-in handler reaches the registry.
"""

from __future__ import annotations

import pytest

from mobe.core.app.application.model_binding import admission
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.agent.model_binding import coordinator
from mobe.kernel import ipc_errors


def _admission(code, phase, reason):
    return lambda: admission.refuse(code, phase, reason)


def _logical(code, phase, reason):
    return lambda: coordinator.refuse(code, reason, phase)


@pytest.mark.parametrize(("raise_", "code", "phase", "reason"), [
    (_admission, ipc_errors.MODEL_SESSION_BUSY, "admission", "session-reserved"),
    (_logical, ipc_errors.MODEL_RESUME_MISMATCH, "admission", "model-mismatch"),
    (_admission, ipc_errors.MODEL_RESUME_MISMATCH, "admission", "model-mismatch"),
    (_logical, ipc_errors.MODEL_CONFIGURATION_CONFLICT, "admission", "model-mismatch"),
    (_logical, ipc_errors.MODEL_CONFIGURATION_INVALID, "bind", "binding-format"),
    (_admission, ipc_errors.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch"),
])
def test_a_raised_admission_group_reaches_the_caller_with_its_code(
    app, monkeypatch, raise_, code, phase, reason
):
    refusal = raise_(code, phase, reason)

    def start(params, *, trusted_message_origin):
        refusal()

    monkeypatch.setattr(app, "_ipc_agent_start", start)

    with pytest.raises(Exception) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "worker"}, trusted_message_origin="ipc")

    assert refused.value.code == code
    assert refused.value.data == {"phase": phase, "reason": reason}
