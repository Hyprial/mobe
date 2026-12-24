from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.reconcile.effects import (
    LocalMemberLaunchFacts,
    resolve_member_desired_spec,
)
from mobe.core.domain.cells.structure import StructureMember
from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
from mobe.kernel import DesiredStateError, HarnessLaunchSpec


@pytest.mark.parametrize("status", ["running", "failed", "stopped"])
def test_interactive_launch_round_trips(status):
    spec = HarnessLaunchSpec("pi", "agent", False, status=status, session_ref="saved-session")
    record = spec.to_json()
    assert record["headless"] is False
    assert record.get("status") == (None if status == "running" else status)
    assert HarnessLaunchSpec.from_json(record, "launch") == spec


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy", "jev"])
@pytest.mark.parametrize("asked", [True, False])
def test_the_harness_alone_decides_whether_a_run_has_a_terminal(harness, asked):
    worker = harness == "jev"
    assert HarnessLaunchSpec(harness, "agent", asked).headless is worker
    record = {"provider": harness, "name": "agent"}
    assert HarnessLaunchSpec.from_json(record, "launch").to_json()["headless"] is worker
    if asked and not worker:
        with pytest.raises(DesiredStateError, match="launch has no terminal"):
            HarnessLaunchSpec.from_json(record | {"headless": True}, "launch")
    else:
        assert HarnessLaunchSpec.from_json(record | {"headless": asked}, "launch").headless is worker


@pytest.mark.parametrize("invalid", ["paused", None, []])
def test_unknown_status_is_refused_in_both_entry_points(invalid):
    with pytest.raises(DesiredStateError, match="status"):
        HarnessLaunchSpec("pi", "agent", False, status=invalid)
    with pytest.raises(DesiredStateError, match="launch.status"):
        HarnessLaunchSpec.from_json(
            {"provider": "pi", "name": "agent", "status": invalid}, "launch"
        )


def test_running_terminals_keep_the_digests_they_were_started_with():
    facts = LocalMemberLaunchFacts(
        "agent-id", "worker", harness="claude", cwd="/workspace", command=("claude",),
        args=("--verbose",), model_vendor="anthropic", model="example-model",
    )
    member = StructureMember("worker", "harness", allow=("Read",))
    desired, error = resolve_member_desired_spec(facts.agent_id, member, facts)
    assert error is None and desired is not None
    assert desired.base_digest == "58f80a06535d95bf3c2f0d5a4013e76f63b2fe310bf6d9c5aed313de209ca49c"
    assert desired.config_digest == "7e4405b7622d2db9344ef3293910bd708454dd91d9b64c884fe5ff2f5339d802"
    assert desired.policy_digest == "567a0b324aecff1daef7ccdd27e6c6ad3c6f353ddc2bf2ace14e64e07e1339f5"
    launched = desired.to_launch_spec("agent")
    assert launched == HarnessLaunchSpec(
        harness="claude", name="agent", member="worker",
        cwd="/workspace", command=("claude",), args=("--verbose",),
        model_provider="anthropic", model="example-model",
    )
    assert launched.headless is False
    app = SimpleNamespace()
    assert live_member_digest(
        app, agent_id=facts.agent_id, member=member.name, env_ref=facts.env_ref,
        policy_digest=desired.policy_digest, live_spec=launched,
    ) == desired.config_digest
