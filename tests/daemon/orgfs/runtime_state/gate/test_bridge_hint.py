# Decisions (phase F1, node gate ruling, 2026-11-25):
# - ``TailnetDeviceOwners`` is the assembly's ``device_owner_hint``: active
#   tailnet members only, owner names normalised to ``user:`` principals, one
#   status per TTL, no answer when the sidecar fails or two tailnets disagree.
# - Package S (2026-11-25): there is one runtime, so the bridge always binds
#   the hint through ``bind_device_owner_hint``.  The runtime class is
#   replaced by a recorder so no daemon is started.
"""The bridge's tailnet-roster hint for the state runtime's node gate."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.messaging import orgfs_binding, orgfs_bridge
from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.runtime.ports import AllLocal, MembershipSnapshot, Readiness


def _status(*members: dict[str, Any], ready: bool = True, tailnet: str = "t-1") -> dict[str, Any]:
    return {"tailnets": [{"tailnetId": tailnet, "memberReady": ready, "members": list(members)}]}


def _member(device: str, owner: str, state: str = "active") -> dict[str, Any]:
    return {"deviceId": device, "owner": owner, "state": state, "masterPublic": "m", "address": "a"}


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_active_members_map_to_user_principals_and_revoked_devices_to_nothing() -> None:
    owners = TailnetDeviceOwners(lambda: _status(
        _member("node-owner", "owner@example"),
        _member("node-member", "user:member@example"),
        _member("node-gone", "gone@example", state="revoked"),
    ))

    assert owners("node-owner") == "user:owner@example"
    assert owners("node-member") == "user:member@example"
    assert owners("node-gone") is None
    assert owners("node-stranger") is None


def test_a_tailnet_that_is_not_member_ready_gives_no_principal() -> None:
    owners = TailnetDeviceOwners(lambda: _status(_member("node-owner", "owner@example"), ready=False))

    assert owners("node-owner") is None


def test_one_status_serves_the_ttl_then_the_roster_is_read_again() -> None:
    clock = _Clock()
    reads: list[int] = []
    roster = [_member("node-owner", "owner@example")]

    def status() -> dict[str, Any]:
        reads.append(1)
        return _status(*roster)

    owners = TailnetDeviceOwners(status, ttl=5.0, clock=clock)
    assert owners("node-owner") == "user:owner@example"
    roster.append(_member("node-member", "member@example"))
    assert owners("node-member") is None
    assert len(reads) == 1
    clock.now = 5.0
    assert owners("node-member") == "user:member@example"
    assert len(reads) == 2


@pytest.mark.parametrize("failed", [False, True])
def test_concurrent_expiry_uses_one_live_read_and_never_the_old_owner(failed):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, get_ident

    entered, release, all_reading = Event(), Event(), Event()
    readers = set()
    reads = []
    now = 0.0

    def clock():
        if now and not release.is_set():
            readers.add(get_ident())
            if len(readers) == 8:
                all_reading.set()
        return now

    def status():
        reads.append(1)
        if not now:
            return _status(_member("n", "before"))
        if not release.is_set():
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            if failed:
                raise RuntimeError("temporarily unavailable")
        return _status(_member("n", "after"))

    owners = TailnetDeviceOwners(status, clock=clock)
    assert owners("n") == "user:before"
    now = 5.0
    with ThreadPoolExecutor(max_workers=8) as pool:
        try:
            first = pool.submit(owners.lookup_with_status, "n")
            assert entered.wait(3)
            others = [pool.submit(owners.lookup_with_status, "n") for _ in range(7)]
            assert all_reading.wait(3)
            with owners._lock:
                assert not any(task.done() for task in [first, *others])
        finally:
            release.set()
        expected = None if failed else "user:after"
        assert [task.result(3) for task in [first, *others]] == [(expected, failed)] * 8
    assert len(reads) == 2
    if failed:
        assert owners("n") is None
        assert len(reads) == 2
        now += 1.0
    assert owners("n") == "user:after"
    assert len(reads) == (3 if failed else 2)


def test_failed_roster_reads_back_off_and_do_not_log_or_dispatch_during_the_window() -> None:
    clock = _Clock()
    reads: list[int] = []
    events: list[tuple[str, dict[str, object]]] = []
    error = ForwardingSidecarError("sidecar down", code="FORWARD_PROTOCOL")
    error.cause = "pipe-closed"

    def status() -> dict[str, Any]:
        reads.append(1)
        raise error

    owners = TailnetDeviceOwners(status, clock=clock, log=lambda _level, event, **fields: events.append((event, fields)))
    for count, delay in enumerate((1.0, 2.0, 4.0, 5.0, 5.0), start=1):
        assert owners("node") is None
        assert len(reads) == len(events) == count
        retry_at = clock.now + delay
        clock.now = retry_at - 0.001
        assert owners("node") is None
        assert len(reads) == len(events) == count
        clock.now = retry_at

    assert events == [
        ("orgfs.gate.roster-unavailable", {"code": "FORWARD_PROTOCOL", "cause": "pipe-closed"})
    ] * 5


def test_unavailable_snapshot_counts_as_a_failure_and_success_resets_backoff() -> None:
    clock = _Clock()
    unavailable = MembershipSnapshot("unavailable", AllLocal(), Readiness())
    success = _status(_member("node", "owner@example"))
    responses = iter((unavailable, unavailable, success, unavailable, success))
    reads: list[float] = []

    def status() -> Any:
        reads.append(clock.now)
        return next(responses)

    owners = TailnetDeviceOwners(status, clock=clock)
    for now, expected in ((0.0, None), (0.5, None), (1.0, None), (2.0, None),
                          (3.0, "user:owner@example"), (8.0, None), (8.5, None),
                          (9.0, "user:owner@example")):
        clock.now = now
        assert owners("node") == expected
    assert reads == [0.0, 1.0, 3.0, 8.0, 9.0]


def test_expired_hint_wait_is_bounded_and_does_not_cancel_the_reader(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    now = _Clock()
    started, release = Event(), Event()
    reads = []

    def status():
        reads.append(1)
        if not now():
            return _status(_member("n", "old"))
        started.set()
        if not release.wait(5):
            raise TimeoutError
        return _status(_member("n", "current"))

    owners = TailnetDeviceOwners(status, clock=now)
    assert owners("n") == "user:old"
    now.now = 5.0
    monkeypatch.setattr(orgfs_binding, "_TAILNET_STATUS_TIMEOUT_S", 0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            reader = pool.submit(owners, "n")
            assert started.wait(3)
            refused = owners.lookup_with_status("n")
            assert refused == (None, True)
            assert len(reads) == 2
        finally:
            release.set()
        assert reader.result(3) == "user:current"
    assert owners.lookup_with_status("n") == ("user:current", False)
    assert refused == (None, True)
    assert len(reads) == 2


def test_a_failing_sidecar_and_a_conflicting_roster_give_no_principal() -> None:
    events: list[str] = []

    def broken() -> dict[str, Any]:
        raise RuntimeError("sidecar down")

    failing = TailnetDeviceOwners(broken, log=lambda _level, event, **_f: events.append(event))
    assert failing("node-owner") is None
    conflicting = TailnetDeviceOwners(
        lambda: {"tailnets": [
            *_status(_member("node-x", "a@example"), tailnet="t-1")["tailnets"],
            *_status(_member("node-x", "b@example"), tailnet="t-2")["tailnets"],
        ]},
        log=lambda _level, event, **_f: events.append(event),
    )
    assert conflicting.lookup_with_status("node-x") == (None, False)
    assert conflicting.lookup_with_status("unknown-node") == (None, False)
    assert events == ["orgfs.gate.roster-unavailable", "orgfs.gate.roster-conflict"]


class _StateLike:
    def __init__(self, state_dir: Any, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.logger = kwargs.get("logger")
        self.hint: Any = None

    def bind_device_owner_hint(self, hint: Any) -> None:
        self.hint = hint


class _App(orgfs_bridge._OrgFsBridgeMixin):  # noqa: SLF001 - the bridge mixin under test
    def __init__(self, tmp_path: Any) -> None:
        self.state_dir = tmp_path / "state"
        self.mobe_home = tmp_path / "home"
        self.node_id = "node-owner"
        self.owner = "owner@example"
        from mobe.core.app.composition.tailnet import build_tailnet_service

        self._forwarding_supervisor = None
        self._tailnet_service = build_tailnet_service(self)
        self._orgfs_runtime = None
        self._actor_hosts = SimpleNamespace(host_for=lambda _name: None)
        self.documents: list[str] = []
        self._notify_replicated_history = self.documents.append

    def _log(self, *_args: Any, **_fields: Any) -> None:
        return None


def test_the_bridge_binds_the_hint_on_the_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(orgfs_bridge, "OrgFsRuntime", _StateLike)
    app = _App(tmp_path)
    runtime = app._require_orgfs_runtime()
    assert isinstance(runtime, _StateLike)
    runtime.kwargs["on_remote_document"]("history")
    assert app.documents == ["history"]
    assert "device_owner_hint" not in runtime.kwargs
    assert isinstance(runtime.hint, TailnetDeviceOwners)
    assert runtime.hint("node-owner") is None
