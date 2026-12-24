"""The join deadline is shared, not restarted by each bootstrap stage."""
from contextlib import nullcontext
import threading
from types import SimpleNamespace
from tests.support.org_keys.service import OrgNetworkApp

import pytest

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError


def test_two_orgfs_joins_share_remaining_budget(monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget

    clock = [0.0]
    calls = []
    budget = JoinBudget(clock=lambda: clock[0])

    def join(space, *, timeout):
        calls.append((space, timeout))
        clock[0] += 25

    service = object.__new__(OrgNetworkService)
    service._join_budget = budget
    service._join_timeout_seconds = 30
    service._fs = SimpleNamespace(join=join)
    service._sleep = lambda seconds: None
    clock[0] = 60
    service._join_with_retry("directory")
    with pytest.raises(OrgNetworkError):
        service._join_with_retry("acl")
    assert calls[0][0] == "directory"
    assert calls[0][1] == pytest.approx(30, abs=0.01)
    assert calls[1] == ("acl", 20)


def test_expired_deadline_names_stage_without_starting_next_effect():
    from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget

    clock = [0.0]
    budget = JoinBudget(clock=lambda: clock[0])
    clock[0] = 106
    with pytest.raises(OrgNetworkError) as caught:
        budget.remaining("member-announce", 35)
    assert caught.value.details == {
        "operation": "join", "leg": "member-announce", "budgetSeconds": 105,
    }
    assert caught.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"


def test_ipc_membership_redial_and_mapping_draw_from_shared_deadline(monkeypatch, tmp_path):
    from mobe.core.domain.cells.kinds.org.network.ipc import _request_service
    from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
    from mobe.core.edge.services.forwarding import slots
    from mobe.core.runtime.ports import Scope
    from tests.support.tailnet_membership import FakeMembershipSidecar, make_tailnet_service

    sidecar = FakeMembershipSidecar(owner="owner", device_id="node", now_ms=None)
    sidecar.seed("space-1")
    calls = []
    app = SimpleNamespace(
        _attach_org_peers=OrgNetworkApp._attach_org_peers,
        _removal_journal=OrgNetworkApp._removal_journal,
        mobe_home=tmp_path, node_id="node", owner="owner",
        _require_orgfs_runtime=lambda: SimpleNamespace(facade=object()),
        _start_forwarding_supervisor=lambda: None,
        _forwarding_supervisor=sidecar,
        _tailnet_service=make_tailnet_service(
            tmp_path, get_supervisor=lambda: sidecar,
        ),
        _await_forwarding_reconcile=lambda reason, *, timeout: calls.append(("redial", timeout)),
    )
    monkeypatch.setattr(slots, "bind_peer_slot", lambda app, peer, address, *, timeout: calls.append(("map", timeout)))
    service = _request_service(app)
    clock = [0.0]
    service._join_budget = JoinBudget(clock=lambda: clock[0])
    target = service._bind_scope(Scope(local_scope_id="space-1"))
    clock[0] = 100
    service._tailnet_status(target)
    receipt = service._connect_tailnet_peers(target, peers_reader=lambda root: {"peer": "address"})
    assert receipt.target == target and receipt.mapped_peers == ("peer",) and receipt.redialed
    assert sidecar.calls == [("membership-status", {"tailnetId": "space-1"})]
    assert sidecar.timeouts == [("membership-status", 5)]
    assert calls == [("map", 5), ("redial", 5)]
    clock[0] = 106
    with pytest.raises(OrgNetworkError) as caught:
        service._tailnet_status(target)
    assert caught.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert caught.value.details == {
        "operation": "join", "leg": "membership-status", "budgetSeconds": 105,
    }
    assert len(sidecar.calls) == 1
    assert len(sidecar.timeouts) == 1
    assert len(calls) == 2


@pytest.mark.parametrize("timeout,expected", [(7, 7), (None, 120)])
@pytest.mark.parametrize("operation", ["join", "checkout", "open-mesh"])
def test_orgfs_lifecycle_bounds_wait_without_cancelling_accepted_operation(monkeypatch, timeout, expected, operation):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition import lifecycle
    from mobe.kernel import AdmissionResult

    waits = []
    records = []
    clock = [0.0]
    authority = SimpleNamespace(
        actor=object(), generation=1, commands={}, waiters={},
        runtime=SimpleNamespace(tell=lambda *args: AdmissionResult.ACCEPTED),
    )
    runtime = lifecycle.RuntimeLifecycle()
    runtime._resource_lock = threading.Lock()
    runtime._lifecycle_lock = threading.Lock()
    runtime._purging_spaces = set()
    runtime._lifecycle_context = SimpleNamespace(running=False)
    runtime._lifecycle_closing = False
    runtime._ensure_lifecycle_authority = lambda: authority
    runtime.logger = lambda level, event, **fields: records.append((level, event, fields))

    def wait(timeout):
        waits.append(timeout)
        clock[0] += timeout
        return False

    monkeypatch.setattr(lifecycle.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(lifecycle, "threading", SimpleNamespace(
        Event=lambda: SimpleNamespace(wait=wait),
    ))
    command = {
        "join": lifecycle._JoinSpace("directory"),
        "checkout": lifecycle._CheckoutSpace("directory", True),
        "open-mesh": lifecycle._OpenSpaceMesh("directory"),
    }[operation]
    with pytest.raises(OrgFsError) as caught:
        if operation == "join":
            runtime.join("directory", timeout=timeout)
        else:
            runtime._ask_lifecycle(command, timeout=timeout)
    assert waits == [expected]
    assert caught.value.details["leg"] == ("join-orgfs" if operation == "join" else "orgfs-lifecycle")
    assert caught.value.details["budgetSeconds"] == expected
    assert authority.waiters == {}
    assert len(authority.commands) == 1
    assert records == [("warn", "orgfs.lifecycle.wait-timeout", {
        "operation": operation, "waitedSeconds": expected, "budgetSeconds": expected,
        "commandId": next(iter(authority.commands)),
    })]


def test_join_returns_at_shared_deadline_when_orgfs_never_answers(monkeypatch, tmp_path):
    from mobe.core.domain.cells.kinds.org.network import join, service as module

    def attempt(service, link, _device):
        return nullcontext(join.JoinAttempt(service, link, tmp_path / "attempt.json", "digest"))

    monkeypatch.setattr(join, "_join_attempt", attempt)
    clock = [0.0]
    calls = []
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    parsed = SimpleNamespace(
        space_id="directory",
        acl_space_id="acl",
        workflow_yaml="",
        parent_org=None,
        tailnet={
            "inviteId": "inv-deadline",
            "tailnetId": "directory",
            "authority": {"deviceId": "authority-1"},
        },
    )
    monkeypatch.setattr(module, "decode_invite", lambda link: parsed)

    def never_answers(space, *, timeout):
        calls.append((space, timeout))
        clock[0] += timeout
        raise OrgFsError("unavailable", {"leg": "join-orgfs", "budgetSeconds": timeout})

    def slow_rpc(op, params):
        if op == "membership-status":
            return {"tailnets": []}
        if op == "invite-redeem":
            clock[0] = 100
            return {}
        if op == "member-announce":
            return {}
        raise AssertionError(f"unexpected op {op}")

    from tests.support.tailnet_membership import make_tailnet_service

    service = object.__new__(OrgNetworkService)
    steps = (SimpleNamespace(kind="join-org"), SimpleNamespace(kind="register-device"))
    service._home = tmp_path
    service._join_tokens = module.JoinTokenLedger()
    service._validate_join = lambda _parsed: (steps, None)
    service._start_tailnet = None
    service._membership_timeout = None
    service._tailnet = make_tailnet_service(tmp_path, rpc=slow_rpc)
    service._read_own_address = lambda: "100.64.0.1:41641"
    service._join_timeout_seconds = 30
    service._fs = SimpleNamespace(join=never_answers)
    with pytest.raises(OrgNetworkError) as caught:
        service.execute("invite")
    assert clock[0] == 105
    assert calls == [("directory", 5)]
    assert caught.value.details == {"operation": "join", "leg": "join-orgfs", "budgetSeconds": 105}
    assert service._join_budget is None


@pytest.mark.parametrize("json_output", [False, True])
def test_join_cli_budget_and_stage_plan_use_stderr(capsys, json_output):
    import json

    from mobe.cli.commands.org.member.render import join_progress
    from mobe.core.app.invites.join import request_join

    calls = []
    runtime = SimpleNamespace(request=lambda *args, **kwargs: calls.append((args, kwargs)))
    request_join(
        runtime,
        "org.join",
        {"link": "secret-invite"},
        announce=join_progress(json_output=json_output),
    )
    assert calls == [(("org.join", {"link": "secret-invite"}), {"timeout": 120})]
    captured = capsys.readouterr()
    assert captured.out == ""
    message = (
        "Joining: redeeming invite / fetching roster, then announcing device and bootstrapping "
        "OrgFS (up to 105s)."
    )
    if json_output:
        assert json.loads(captured.err) == {"event": "org-join", "detail": message}
    else:
        assert captured.err == message + "\n"


def _retry_service(monkeypatch, errors, *, elapsed=0.0, with_budget=True):
    from mobe.core.domain.cells.kinds.org.network import service as module
    from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget

    clock = [0.0]
    calls, waits = [], []
    outcomes = iter(errors)

    def join(space, *, timeout=None):
        calls.append((space, timeout))
        error = next(outcomes)
        if error is not None:
            raise error

    def sleep(seconds):
        assert 0 < seconds <= 0.5
        waits.append(seconds)
        clock[0] += seconds

    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(module, "time", timer)
    service = object.__new__(OrgNetworkService)
    service._join_budget = JoinBudget(clock=timer.monotonic) if with_budget else None
    service._join_timeout_seconds = 30
    service._fs = SimpleNamespace(join=join)
    service._sleep = sleep
    clock[0] = elapsed
    return service, calls, waits


@pytest.mark.parametrize(
    "details",
    [None, {"spaceId": "directory"}, {"reason": "not-a-member"}, {"reason": "not-invited"}],
)
def test_join_reconciliation_waits_for_missing_seat(monkeypatch, details):
    error = OrgFsError("not-a-member", details)
    service, calls, waits = _retry_service(monkeypatch, [error, error, None])
    service._join_with_retry("directory", await_reconciliation=True)
    assert calls == [("directory", 30), ("directory", 29.5), ("directory", 29)]
    assert waits == [0.5, 0.5]


@pytest.mark.parametrize("details", [{}, {"reason": "not-a-member"}])
@pytest.mark.parametrize("space_timeout", [30, 0.75], ids=["shared-first", "simultaneous"])
def test_join_reconciliation_stops_at_shared_deadline(monkeypatch, details, space_timeout):
    error = OrgFsError("not-a-member", details)
    service, calls, waits = _retry_service(monkeypatch, [error, error], elapsed=104.25)
    service._join_timeout_seconds = space_timeout
    with pytest.raises(OrgNetworkError) as caught:
        service._join_with_retry("acl", await_reconciliation=True)
    assert caught.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert caught.value.details == {
        "operation": "join", "leg": "join-orgfs", "budgetSeconds": 105,
    }
    assert calls == [("acl", 0.75), ("acl", 0.25)]
    assert waits == [0.5, 0.25]


def test_join_reconciliation_stops_at_space_deadline(monkeypatch):
    error = OrgFsError("not-a-member", {"reason": "not-a-member"})
    service, calls, waits = _retry_service(monkeypatch, [error, error])
    service._join_timeout_seconds = 0.75
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert calls == [("directory", 0.75), ("directory", 0.25)]
    assert waits == [0.5, 0.25]


@pytest.mark.parametrize(
    "elapsed,space_timeout,with_budget", [(104.25, 30.0, True), (0.0, 0.75, True), (0.0, 0.75, False)],
)
def test_last_roster_refusal_survives_the_lifecycle_wait_exhausting_the_budget(
    monkeypatch, elapsed, space_timeout, with_budget,
):
    roster_error = OrgFsError("not-a-member", {"reason": "roster-unavailable"})
    service, calls, waits = _retry_service(monkeypatch, [roster_error], elapsed=elapsed, with_budget=with_budget)
    service._join_timeout_seconds = space_timeout
    first_join = service._fs.join
    sleep = service._sleep

    def join(space, *, timeout=None):
        if not calls:
            first_join(space, timeout=timeout)
        assert timeout == 0.25
        sleep(timeout)
        raise OrgFsError("unavailable", {
            "leg": "join-orgfs", "budgetSeconds": timeout, "message": "OrgFS lifecycle wait timed out",
        })

    service._fs.join = join
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory")
    assert caught.value is roster_error
    assert calls == [("directory", 0.75 if with_budget else None)]
    assert waits == [0.5, 0.25]


def _not_invited(space="directory"):
    return OrgFsError("not-a-member", {"spaceId": space, "reason": "not-invited"})


def _join_incomplete(*, cleanup):
    details = {"spaceId": "directory", "reason": "join-incomplete", "message": "m"}
    return OrgFsError("unavailable", {**details, "cleanupRunning": True} if cleanup else details)


def test_seat_that_arrives_after_eight_seconds_is_joined(monkeypatch):
    service, calls, waits = _retry_service(monkeypatch, [_not_invited()] * 16 + [None])
    service._join_timeout_seconds = 45
    service._join_with_retry("directory", await_reconciliation=True)
    assert sum(waits) == 8.0
    assert calls[:2] == [("directory", 45), ("directory", 29.5)]


def test_missing_seat_is_refused_after_thirty_seconds_with_the_real_reason(monkeypatch):
    error = _not_invited()
    service, calls, waits = _retry_service(monkeypatch, [error] * 100)
    service._join_timeout_seconds = 45
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert sum(waits) == 30.0
    assert len(calls) == 60


@pytest.mark.parametrize("directory_refusals", [40, 59])
def test_both_spaces_share_one_seat_limit(monkeypatch, directory_refusals):
    error = _not_invited("acl")
    outcomes = [_not_invited()] * directory_refusals + [None] + [error] * 100
    service, calls, waits = _retry_service(monkeypatch, outcomes)
    service._join_with_retry("directory", await_reconciliation=True)
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("acl", await_reconciliation=True)
    assert caught.value is error
    assert sum(waits) == 30.0
    assert calls[directory_refusals + 1] == ("acl", 30 - directory_refusals * 0.5)


@pytest.mark.parametrize("details", [{}, {"reason": "not-a-member"}])
def test_first_join_keeps_the_space_limit(monkeypatch, details):
    error = OrgFsError("not-a-member", details)
    service, _calls, waits = _retry_service(monkeypatch, [error] * 100)
    service._join_timeout_seconds = 45
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert sum(waits) == 45.0


def test_cleanup_of_the_refused_attempt_is_waited_out(monkeypatch):
    cleanup = _join_incomplete(cleanup=True)
    service, calls, waits = _retry_service(monkeypatch, [_not_invited(), cleanup, cleanup, None])
    service._join_with_retry("directory", await_reconciliation=True)
    assert len(calls) == 4
    assert waits == [0.5, 0.5, 0.5]


def test_cleanup_that_outlasts_the_limit_reports_not_invited(monkeypatch):
    error = _not_invited()
    service, _calls, waits = _retry_service(monkeypatch, [error] + [_join_incomplete(cleanup=True)] * 100)
    service._join_timeout_seconds = 45
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert sum(waits) == 30.0


@pytest.mark.parametrize(
    "before,cleanup",
    [([], True), ([OrgFsError("not-a-member", {})], True), ([_not_invited()], False)],
    ids=["no-refusal", "first-join", "space-is-joined"],
)
def test_other_join_incomplete_is_reported_as_it_is(monkeypatch, before, cleanup):
    error = _join_incomplete(cleanup=cleanup)
    service, calls, _waits = _retry_service(monkeypatch, [*before, error])
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert len(calls) == len(before) + 1


@pytest.mark.parametrize("reason", ["supplier-not-member", "unknown-denial"])
def test_join_reconciliation_preserves_denials(monkeypatch, reason):
    error = OrgFsError("not-a-member", {"reason": reason})
    service, calls, waits = _retry_service(monkeypatch, [error])
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert calls == [("directory", 30)]
    assert waits == []


@pytest.mark.parametrize("with_budget", [False, True], ids=["outside-join", "default-v7"])
@pytest.mark.parametrize("details", [{}, {"reason": "not-a-member"}, {"reason": "not-invited"}])
def test_missing_seat_requires_both_budget_and_opt_in(monkeypatch, with_budget, details):
    error = OrgFsError("not-a-member", details)
    service, calls, waits = _retry_service(monkeypatch, [error], with_budget=with_budget)
    with pytest.raises(OrgFsError) as caught:
        if with_budget:
            service._join_with_retry("directory")
        else:
            service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert calls == [("directory", 30 if with_budget else None)]
    assert waits == []


@pytest.mark.parametrize("code,details", [
    ("not-a-member", {"reason": "supplier-not-online"}), ("no-holder-online", {}),
    ("unavailable", {"reason": "holder-not-ready"}),
])
@pytest.mark.parametrize("staged", [False, True])
def test_transient_join_errors_remain_retryable(monkeypatch, code, details, staged):
    service, calls, waits = _retry_service(monkeypatch, [OrgFsError(code, details), None])
    service._join_with_retry("directory", await_reconciliation=staged)
    assert calls == [("directory", 30), ("directory", 29.5)]
    assert waits == [0.5]


def test_awaiting_seat_refusal_survives_own_shortened_timeout_cutoff(monkeypatch):
    seat_error = OrgFsError("not-a-member", {"spaceId": "directory", "reason": "not-invited"})
    service, calls, waits = _retry_service(monkeypatch, [seat_error])
    service._join_timeout_seconds = 0.75
    first_join = service._fs.join
    sleep = service._sleep

    def join(space, *, timeout=None):
        if not calls:
            first_join(space, timeout=timeout)
        assert timeout == 0.25
        sleep(timeout)
        raise OrgFsError("unavailable", {
            "leg": "join-orgfs", "budgetSeconds": timeout, "message": "OrgFS lifecycle wait timed out",
        })

    service._fs.join = join
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is seat_error
    assert calls == [("directory", 0.75)]
    assert waits == [0.5, 0.25]


def test_awaiting_seat_refusal_raises_on_zero_space_remaining(monkeypatch):
    seat_error = OrgFsError("not-a-member", {"spaceId": "directory", "reason": "not-invited"})
    service, calls, waits = _retry_service(monkeypatch, [seat_error])
    service._join_timeout_seconds = 0.6
    first_join = service._fs.join
    orig_remaining = service._join_budget.remaining
    remaining_calls = 0

    def join(space, *, timeout=None):
        if not calls:
            first_join(space, timeout=timeout)
        raise AssertionError("should not call _fs.join once space_remaining == 0")

    def ticking_remaining(leg, maximum=None):
        nonlocal remaining_calls
        remaining_calls += 1
        result = orig_remaining(leg, maximum)
        if remaining_calls == 4:
            service._sleep(0.1)
        return result

    service._fs.join = join
    service._join_budget.remaining = ticking_remaining
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is seat_error
    assert calls == [("directory", 0.6)]
    assert waits == [0.5, 0.1]


@pytest.mark.parametrize(
    "genuine_details",
    [
        {"message": "transport down"},
        {"leg": "other-leg", "budgetSeconds": 0.25},
        {"leg": "join-orgfs", "budgetSeconds": 99.0},
    ],
)
def test_awaiting_seat_refusal_does_not_mask_genuine_unavailable(monkeypatch, genuine_details):
    seat_error = OrgFsError("not-a-member", {"spaceId": "directory", "reason": "not-invited"})
    genuine = OrgFsError("unavailable", genuine_details)
    service, calls, waits = _retry_service(monkeypatch, [seat_error, genuine])
    service._join_timeout_seconds = 0.75
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is genuine
    assert calls == [("directory", 0.75), ("directory", 0.25)]
    assert waits == [0.5]


def test_awaiting_seat_refusal_forgotten_after_other_answer(monkeypatch):
    seat_error = OrgFsError("not-a-member", {"spaceId": "directory", "reason": "not-invited"})
    offline = OrgFsError("no-holder-online", {})
    service, calls, waits = _retry_service(monkeypatch, [seat_error, offline])
    service._join_timeout_seconds = 1.25
    first_join = service._fs.join

    def join(space, *, timeout=None):
        if len(calls) < 2:
            first_join(space, timeout=timeout)
        assert timeout == 0.25
        raise OrgFsError("unavailable", {
            "leg": "join-orgfs", "budgetSeconds": timeout, "message": "OrgFS lifecycle wait timed out",
        })

    service._fs.join = join
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value.code == "unavailable"
    assert calls == [("directory", 1.25), ("directory", 0.75)]
    assert waits == [0.5, 0.5]


def test_awaiting_seat_refusal_then_seat_arrives_succeeds(monkeypatch):
    seat_error = OrgFsError("not-a-member", {"spaceId": "directory", "reason": "not-invited"})
    service, calls, waits = _retry_service(monkeypatch, [seat_error, seat_error, None])
    service._join_timeout_seconds = 5.0
    service._join_with_retry("directory", await_reconciliation=True)
    assert calls == [("directory", 5.0), ("directory", 4.5), ("directory", 4.0)]
    assert waits == [0.5, 0.5]


def _timed_service(monkeypatch, steps, *, space_timeout=100.0):
    """A service whose OrgFS attempts take time and are cut at their timeout."""
    from mobe.core.domain.cells.kinds.org.network import service as module
    from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget

    clock = [0.0]
    calls = []
    remaining_steps = iter(steps)

    def join(space, *, timeout=None):
        duration, error = next(remaining_steps)
        calls.append((space, timeout))
        if duration > timeout:
            clock[0] += timeout
            raise OrgFsError("unavailable", {
                "message": "OrgFS lifecycle wait timed out", "leg": "join-orgfs", "budgetSeconds": timeout,
            })
        clock[0] += duration
        if error is not None:
            raise error

    def sleep(seconds):
        clock[0] += seconds

    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(module, "time", timer)
    service = object.__new__(OrgNetworkService)
    service._join_budget = JoinBudget(clock=timer.monotonic)
    service._join_timeout_seconds = space_timeout
    service._fs = SimpleNamespace(join=join)
    service._sleep = sleep
    return service, calls, clock


def test_blocking_acl_attempt_ends_with_the_seat_limit(monkeypatch):
    steps = [(0, _not_invited()), (29.4, None), (100, None)]
    service, calls, clock = _timed_service(monkeypatch, steps)
    service._join_with_retry("directory", await_reconciliation=True)
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("acl", await_reconciliation=True)
    assert clock[0] == pytest.approx(30.0)
    assert calls[-1] == ("acl", pytest.approx(0.1))
    assert (caught.value.code, caught.value.details.get("reason")) == ("unavailable", None)


def test_acl_is_not_attempted_when_the_seat_limit_is_used_up(monkeypatch):
    service, calls, clock = _timed_service(monkeypatch, [(0, _not_invited()), (29.5, None)])
    service._join_with_retry("directory", await_reconciliation=True)
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("acl", await_reconciliation=True)
    assert clock[0] == 30.0
    assert [space for space, _timeout in calls] == ["directory", "directory"]
    assert caught.value.code == "unavailable"
    assert caught.value.details["leg"] == "join-orgfs"
    assert "reason" not in caught.value.details


def test_slow_refusals_end_thirty_seconds_after_the_first(monkeypatch):
    error = _not_invited()
    service, _calls, clock = _timed_service(monkeypatch, [(8, error)] * 20)
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is error
    assert clock[0] == pytest.approx(38.0)


def test_later_answer_stays_inside_the_seat_limit_and_is_reported(monkeypatch):
    offline = OrgFsError("no-holder-online", {})
    service, _calls, clock = _timed_service(monkeypatch, [(0, _not_invited())] + [(1, offline)] * 100)
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is offline
    assert clock[0] == 30.0


@pytest.mark.parametrize("space_timeout", [30, 0.75], ids=["budget-first", "simultaneous"])
def test_not_invited_survives_the_end_of_the_join_budget(monkeypatch, space_timeout):
    first, last = _not_invited(), _not_invited()
    service, _calls, waits = _retry_service(monkeypatch, [first, last], elapsed=104.25)
    service._join_timeout_seconds = space_timeout
    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry("directory", await_reconciliation=True)
    assert caught.value is last
    assert waits == [0.5, 0.25]
