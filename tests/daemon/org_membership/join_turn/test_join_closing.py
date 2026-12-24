"""Stopping the daemon ends a waiting join, and a restart finds a definite state (#2625)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import _build_service
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.daemon.org.network.test_org_network_ipc import _FakeApp
from tests.daemon.org_membership.invites.test_join_late_bodies import (
    INVITEE,
    ORG,
    InviteeNode,
    _service,
    isolated_environment as isolated_environment,
    owner_org as owner_org,
)

from .support import HeldJoin, answer, watch_join_lock


@pytest.mark.parametrize("seated", ["nothing", "directory"])
def test_a_stop_ends_a_waiting_join_and_the_link_answers_after_a_restart(
    tmp_path, owner_org, seated
):
    owner_org.membership._fixture_grants.clear()
    authority, user = owner_org.runtime.facade, f"user:{INVITEE}"
    directory, acl = owner_org.directory_id, owner_org.acl_id
    if seated == "directory":
        authority.invite(directory, user, "rw")
    node = InviteeNode(tmp_path, owner_org)
    app = _FakeApp(node.runtime, node.home)
    app.stop_event = threading.Event()
    production_pause = _build_service(app)._sleep
    waiting = threading.Event()

    def pause(seconds):
        waiting.set()
        production_pause(seconds)

    service = _service(node.runtime, node.home, node.membership, sleep=pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            joining = pool.submit(service.join, owner_org.link)
            try:
                assert waiting.wait(20)
            finally:
                started = time.monotonic()
                app.stop_event.set()
            stopped = joining.exception(timeout=30)
        assert isinstance(stopped, OrgNetworkError) and stopped.code == "unavailable", stopped
        assert "stopping" in str(stopped)
        assert time.monotonic() - started < 5.0
        held = {space.space_id for space in node.runtime.facade.spaces()}
        assert held == ({directory} if seated == "directory" else set())
    finally:
        node.close()

    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    again = InviteeNode(tmp_path, owner_org)
    again.membership = node.membership
    restarted = _service(again.runtime, again.home, again.membership)
    try:
        outcome = answer(lambda: restarted.join(owner_org.link))
        joined = {space.space_id for space in again.runtime.facade.spaces()}
        if seated == "directory":
            assert (outcome, joined) == ("ok", {directory, acl})
            assert restarted.list()["orgs"][0]["org"] == ORG
        else:
            assert (outcome, joined) == ("INVITE_CONSUMED", set())
    finally:
        again.close()


def test_a_stop_ends_the_waiting_join_and_the_one_queued_behind_it(tmp_path, owner_org):
    owner_org.membership._fixture_grants.clear()
    another_link = owner_org.service.invite(ORG)["link"]
    case = HeldJoin(tmp_path, owner_org)
    production = _FakeApp(case.node.runtime, case.node.home)
    production.stop_event = case.node.app.stop_event = threading.Event()
    production_pause = _build_service(production)._sleep

    def pause(seconds):
        case.waiting.set()
        production_pause(seconds)

    case.pause = pause
    try:
        with case.actors.use_org(ORG) as actor, ThreadPoolExecutor(max_workers=2) as pool:
            actor._call_timeout_s = 20.0
            lock = watch_join_lock(actor)
            first = pool.submit(case.join)
            try:
                assert case.waiting.wait(20)
                second = pool.submit(case.join, another_link)
                assert lock.awaited.wait(20)
            finally:
                case.node.app.stop_event.set()
            stopped, queued = first.exception(timeout=30), second.exception(timeout=30)
        assert isinstance(stopped, OrgNetworkError) and stopped.code == "unavailable", stopped
        assert "not finished" in str(stopped)
        assert isinstance(queued, OrgNetworkError) and queued.code == "unavailable", queued
        assert "did not run" in str(queued)
        assert case.redeems() == 1
        assert case.joined_spaces() == set()
    finally:
        case.close()


def test_the_pause_lasts_its_time_while_the_daemon_runs(tmp_path, owner_org):
    app = _FakeApp(owner_org.runtime, tmp_path / "owner-home")
    app.stop_event = threading.Event()
    started = time.monotonic()
    assert _build_service(app)._sleep(0.05) is None
    assert time.monotonic() - started >= 0.05
