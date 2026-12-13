"""A restored daemon cannot schedule a background creation of a hidden agent."""

from mobe.core.domain.cells import user_agent
from mobe.core.domain.cells.user_agent import ensure, local_target, runtime


def test_background_creation_is_retired() -> None:
    for module in (user_agent, runtime):
        assert not hasattr(module, "schedule_user_agent_ensure")
    assert not hasattr(user_agent, "run_user_agent_ensure")
    assert not hasattr(ensure, "ensure_user_agent")
    assert not hasattr(local_target, "bind_local_user_target")
