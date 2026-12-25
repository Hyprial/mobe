"""An org actor builds one service per operation, whoever created the actor (#2625).

A join keeps its budget in its service. The maintenance used to install one
shared service for every actor, so an operation beside a join would have run
under that budget, and its end would have cleared it. That one publication
sweep still reads the device key once is covered by
``test_publish_self_for_app_reads_once_across_multiple_orgs``.
"""

from __future__ import annotations

import pytest

from mobe.core.domain.cells.kinds.org.network import ipc
from tests.daemon.org_membership.invites.test_join_late_bodies import (
    ORG,
    isolated_environment as isolated_environment,
    owner_org as owner_org,
)

from .support import HeldJoin


@pytest.mark.parametrize("maintain", ["publish_self_for_app", "process_leave_requests_for_app"])
def test_an_actor_created_after_maintenance_builds_a_service_per_operation(
    tmp_path, owner_org, monkeypatch, maintain
):
    case = HeldJoin(tmp_path, owner_org)
    try:
        monkeypatch.setattr(ipc, "_build_service", lambda _app: case.new_service())
        getattr(ipc, maintain)(case.node.app)
        with case.actors.use_org(ORG) as actor:
            first, second = actor._service_factory(), actor._service_factory()
        assert first is not second
        assert first._join_budget is None and second._join_budget is None
    finally:
        case.close()
