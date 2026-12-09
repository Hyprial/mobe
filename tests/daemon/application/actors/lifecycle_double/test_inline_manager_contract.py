"""The inline lifecycle double keeps the production manager's desired-state contract.

Decision (coordinator 2026-12-09): ``_InlineLifecycleManager`` stands in for the
production ``LifecycleCoordinator`` in many application tests. It once removed
the desired harness row on every DEACTIVATE, ignoring ``keep_intent``, so an
own-member restart looked unable to resume under the double while it resumed
under the production manager. One set of cases now runs against both managers,
so a future drift in the double fails here instead of misleading other tests.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _start,
    rig as rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)


def _rows(app: Any) -> list[tuple[str, str | None]]:
    return [(row.harness, row.member) for row in app.desired_state.load().harnesses
            if row.name == "foo"]


@pytest.mark.parametrize("manager", ["rig", "real_rig"], ids=["inline", "production"])
@pytest.mark.parametrize("keep_intent", [True, False], ids=["keep-intent", "drop-intent"])
def test_a_stop_keeps_the_desired_row_exactly_when_it_keeps_intent(
    request: pytest.FixtureRequest, manager: str, keep_intent: bool,
) -> None:
    app, _launcher = request.getfixturevalue(manager)
    _start(app)
    assert _rows(app) == [("claude", "foo")]

    app._ipc_down(
        {"target": "foo", "provider": "claude", "agentsOnly": True}, keep_intent=keep_intent
    )

    assert _rows(app) == ([("claude", "foo")] if keep_intent else [])
