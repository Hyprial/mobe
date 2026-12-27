"""#2992: only the user's own start launches an Agent an earlier version attached.

Every other way in answers with how to start it and changes nothing.  The
``custody`` capability that marks it cannot be written by a caller.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.actors.lifecycle_ops import _LifecycleOpsMixin
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.golden.app import golden_daemon as golden_daemon

EARLIER = {"custody": "external", "attached": True}


def _refused(app: Any, method: str, params: dict[str, Any]) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, params)
    return raised.value


def _state(app: Any) -> tuple[Any, ...]:
    agents = sorted((a.actor, a.entity_token, sorted(a.capabilities.items())) for a in app.agents.list())
    return tuple(agents), tuple(app.desired_state.load().harnesses)


@pytest.mark.parametrize("extra", [{"harness": "pi"}, {"harness": "claude", "runtime": "interactive"}])
def test_registering_a_harness_on_it_is_refused(golden_daemon, extra: dict[str, Any]) -> None:
    app = golden_daemon().app
    app.agents.create("ext", capabilities=EARLIER)
    before = _state(app)
    error = _refused(app, "agent.create", {"name": "ext", "existing": "reuse", **extra})
    assert error.code == ipc_errors.INVALID_ARGUMENT and "mobe agent start" in str(error)
    assert _state(app) == before
    assert app.handle("agent.create", {"name": "ext", "existing": "reuse"})["created"] is False


def test_the_shared_launch_path_refuses_it_before_any_launch(tmp_path) -> None:
    earlier = SimpleNamespace(actor="ext", uri="agent:op:node-1:ext", capabilities=EARLIER)
    app = SimpleNamespace(
        mobe_home=tmp_path,
        agents=SimpleNamespace(
            native_actor=lambda name: name, get=lambda _name: earlier, find_destroy_plan=lambda _name: None,
        ),
        desired_state=SimpleNamespace(load=DesiredState),
    )
    with pytest.raises(DaemonRequestError) as raised:
        _LifecycleOpsMixin._ipc_lifecycle_start(
            app, "lifecycle.start", {"provider": "pi", "name": "ext", "headless": True})
    assert raised.value.code == ipc_errors.INVALID_ARGUMENT and "mobe agent start" in str(raised.value)


@pytest.mark.parametrize("capabilities", [EARLIER, {"custody": "external"}, {"custody": "daemon"}])
def test_a_caller_cannot_write_custody(golden_daemon, capabilities: dict[str, Any]) -> None:
    app = golden_daemon().app
    before = _state(app)
    error = _refused(app, "agent.create", {"name": "forged", "capabilities": capabilities})
    assert error.code == ipc_errors.INVALID_ARGUMENT and "custody" in str(error)
    assert app.agents.get("forged") is None and _state(app) == before
