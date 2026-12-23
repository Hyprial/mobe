"""The permission policy of a restored Agent that starts after its download (#2237).

The restore start before the wait failed and took its published policy with it.
The later start must read the document again: the same policy when nothing was
changed, the edited one when it was, and none at all for a removed Agent.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from mobe.core.domain.cells.reconcile.policy import LaunchPolicy
from tests.daemon.application.actors.harness_args_lifecycle import test_policy_reconcile as policy_rig
from tests.daemon.application.actors.harness_args_lifecycle.test_own_member_restore import _settled
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _digest,
    _member,
    _rows,
    _set_rules,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.test_daemon_restart import _destroy, _Waiting
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)


@pytest.fixture(name="waiting")
def _waiting(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Waiting]:
    rig = _Waiting(real_rig, monkeypatch)
    yield rig
    rig.close()


@pytest.fixture(name="policies")
def _policies(monkeypatch: pytest.MonkeyPatch) -> list[LaunchPolicy | None]:
    """The policy of every launch, in order; None for one without a policy."""

    seen: list[LaunchPolicy | None] = []
    read = policy_rig.member_launch_policy

    def observed(app: Any, spec: Any) -> LaunchPolicy | None:
        seen.append(read(app, spec))
        return seen[-1]

    monkeypatch.setattr(policy_rig, "member_launch_policy", observed)
    return seen


def _restored_and_waiting(waiting: _Waiting) -> Any:
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    [spec] = _durable_rows(waiting.app)
    assert waiting.app._cell_member_policies.lookup(spec) == (False, None)
    return cell


def _launched_options(waiting: _Waiting) -> list[Any]:
    return [options for _spec, options, _process in waiting.launcher.launches]


def test_the_start_after_the_wait_has_the_policy_of_the_document(
    waiting: _Waiting, policies: list[LaunchPolicy | None]
) -> None:
    cell = _restored_and_waiting(waiting)
    waiting.come_up()
    digest = _digest(*_template_rules())
    wait_until(lambda: _settled(waiting.app, cell.cell_id, digest), timeout=30.0)
    assert [policy and (policy.version, policy.digest) for policy in policies] == [
        (cell.revision, digest)
    ]
    [options] = _launched_options(waiting)
    assert options["allowedTools"] == _template_rules()[0]


def test_a_policy_edited_during_the_wait_is_the_one_that_starts(
    waiting: _Waiting, policies: list[LaunchPolicy | None]
) -> None:
    cell = _restored_and_waiting(waiting)
    edited = _set_rules(waiting.app, "foo", allow=["Read"], deny=[])
    assert edited.revision > cell.revision
    waiting.come_up()
    digest = _digest(["Read"], [])
    wait_until(lambda: _settled(waiting.app, cell.cell_id, digest), timeout=30.0)
    assert [policy and (policy.version, policy.digest) for policy in policies] == [
        (edited.revision, digest)
    ]
    assert _launched_options(waiting) == [{"allowedTools": ["Read"]}]
    assert _member(waiting.app, cell.cell_id).policy_digest == digest


def test_an_agent_removed_during_the_wait_is_never_started(
    waiting: _Waiting, policies: list[LaunchPolicy | None]
) -> None:
    _restored_and_waiting(waiting)
    _destroy(waiting.app)
    waiting.downloaded.set()
    until = time.monotonic() + 1.0
    while time.monotonic() < until:
        waiting.tick()
    assert (policies, waiting.launcher.launches) == ([], [])
    assert not any(row.running for row in _rows(waiting.app, "foo"))
    assert _durable_rows(waiting.app) == []
