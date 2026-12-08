"""Homes that already have an owner keep the normal daemon path.

Decision: daemon-first-z2-owner-homes-20261116; updated for L3 single-account
home binding (retired cross-account owner_migration).  The ownerless lifecycle
must not capture a home whose owner the daemon itself resolves: ``MOBE_OWNER``
first, then ``settings.json`` (``identity_record``).  Both homes are started,
inspected and stopped through the real CLI.

A fresh home and a home containing the installed owner Agent both keep their
ordinary Agent across same-account login and restart. The raw registry and an
explicit IPC lookup distinguish hidden historical data from the CLI inventory.
"""

from __future__ import annotations

import json
import signal
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.daemon import DaemonStateOwnershipFence
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.kernel import RequestPortError, ipc_errors

from .conftest import pytestmark  # noqa: F401


@pytest.mark.parametrize("source", ["environment", "settings"])
def test_an_owned_home_starts_serves_lists_agents_and_stops(lifecycle, source):
    owner = f"z2-{source}-owner@example.test"
    if source == "environment":
        lifecycle.env["MOBE_OWNER"] = owner
    else:
        (lifecycle.home / "settings.json").write_text(json.dumps({"version": 1, "owner": owner}))

    code, started = lifecycle.cli_json("daemon", "start", "--json")
    assert code == 0 and started["ok"] is True, started
    assert started["phase"] != "bootstrap" and started["owner"] == owner
    pid = started["pid"]
    marker = json.loads((lifecycle.state / "daemon.json").read_text(encoding="utf-8"))
    assert marker["pid"] == pid and "phase" not in marker and marker["epoch"]

    code, status = lifecycle.cli_json("daemon", "status", "--json")
    assert code == 0 and status["daemon"]["running"] is True and status["daemon"]["pid"] == pid

    code, agents = lifecycle.cli_json("agent", "list", "--json")
    assert code == 0 and agents["ok"] is True, agents

    code, stopped = lifecycle.cli_json("daemon", "stop", "--json")
    assert code == 0 and stopped["ok"] is True, stopped
    lifecycle.assert_nothing_left(pid)


ISSUER = "https://issuer.example.test"
LOGIN_OWNER = "z2-owner@example.test"


def _write_login_owned_settings(lifecycle) -> None:
    (lifecycle.home / "settings.json").write_text(
        json.dumps(
            {
                "version": 1,
                "owner": LOGIN_OWNER,
                "identityMode": "oidc",
                "identityIssuer": ISSUER,
            }
        ),
        encoding="utf-8",
    )


def _logout(lifecycle, key: str) -> None:
    try:
        lifecycle.call("auth.logout", {"confirm": True, "operationKey": key})
    except ipc_errors.TransientDaemonError:
        pass


def _opens(lifecycle) -> int:
    return len([item for item in lifecycle.records() if item["event"] == "open"])


def test_an_owned_start_stays_alive_across_logout_and_serves_the_next_login(lifecycle):
    _write_login_owned_settings(lifecycle)
    child = lifecycle.spawn()
    serving = lifecycle.serving(child)
    assert serving["pid"] == child.pid and serving["owner"] == LOGIN_OWNER

    _logout(lifecycle, "z6pre-logout-key-0001")
    bootstrap = lifecycle.wait_phase({"bootstrap"}, child, budget=60)
    assert bootstrap["pid"] == child.pid and bootstrap["owner"] is None
    assert bootstrap["epoch"] != serving["epoch"]
    assert child.poll() is None, lifecycle.child_log(child)
    assert json.loads((lifecycle.home / "settings.json").read_text()).get("owner") is None
    assert _opens(lifecycle) == 1

    lifecycle.login_and_initialize("z6pre0001")
    again = lifecycle.serving(child)
    assert again["pid"] == child.pid and again["owner"] == LOGIN_OWNER
    assert again["epoch"] not in {serving["epoch"], bootstrap["epoch"]}

    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=90) == 0, lifecycle.child_log(child)
    lifecycle.assert_nothing_left(child.pid)
    with DaemonStateOwnershipFence.acquire(lifecycle.state, timeout=0):
        pass


@pytest.mark.parametrize("stopper", ["daemon-stop", "sigterm"])
def test_an_owned_start_that_is_stopped_exits_and_never_opens_bootstrap(lifecycle, stopper):
    _write_login_owned_settings(lifecycle)
    child = lifecycle.spawn()
    lifecycle.serving(child)

    if stopper == "daemon-stop":
        code, stopped = lifecycle.cli_json("daemon", "stop", "--json")
        assert code == 0 and stopped["ok"] is True, stopped
    else:
        child.send_signal(signal.SIGTERM)

    assert child.wait(timeout=90) == 0, lifecycle.child_log(child)
    assert _opens(lifecycle) == 0
    assert lifecycle.ping() is None
    lifecycle.assert_nothing_left(child.pid)


def _operator_agent_inventory(lifecycle, *, expect_owner_agent):
    database = lifecycle.state / "agents.sqlite3"
    assert database.is_file()
    if expect_owner_agent:
        deadline = time.monotonic() + 30
        while USER_AGENT_NAME not in AgentRegistry.local_names(database) and time.monotonic() < deadline:
            time.sleep(0.2)
    code, listing = lifecycle.cli_json("agent", "list", "--json")
    assert code == 0 and listing["ok"] is True, listing
    regular, = listing["agents"]
    assert (regular["actor"], regular["owner"]) == ("firstowner", LOGIN_OWNER)
    assert not regular.get("userAgent")
    assert "userAgent" not in lifecycle.call("ps")
    names = AgentRegistry.local_names(database)
    if expect_owner_agent:
        assert names == {"firstowner", USER_AGENT_NAME}
        owner_agent = lifecycle.call("agent.get", {"name": USER_AGENT_NAME})["agent"]
        assert owner_agent["userAgent"] is True and owner_agent["owner"] == LOGIN_OWNER
        return regular["agentId"], owner_agent["agentId"]
    assert names == {"firstowner"}
    with pytest.raises(RequestPortError) as absent:
        lifecycle.call("agent.get", {"name": USER_AGENT_NAME})
    assert absent.value.code == ipc_errors.AGENT_NOT_FOUND
    return regular["agentId"], None


@pytest.mark.parametrize(("installed", "expect_owner_agent"), [(False, False), (True, True)])
def test_same_account_logs_in_to_the_same_process_after_an_owned_logout_preserving_agents(
    lifecycle, installed, expect_owner_agent,
):
    _write_login_owned_settings(lifecycle)
    if installed:
        lifecycle.state.mkdir(parents=True, mode=0o700, exist_ok=True)
        fixture = Path(__file__).resolve().parents[2] / "fixtures/user_cell/uc01/owner-agent.sql"
        with closing(sqlite3.connect(lifecycle.state / "agents.sqlite3")) as connection:
            connection.executescript(fixture.read_text(encoding="utf-8"))
    child = lifecycle.spawn()
    serving = lifecycle.serving(child)
    assert serving["owner"] == LOGIN_OWNER
    code, created = lifecycle.cli_json("agent", "create", "--name", "firstowner", "--json")
    assert code == 0 and created["ok"] is True, created
    assert "firstowner" in json.dumps(lifecycle.cli_json("agent", "list", "--json")[1])

    _logout(lifecycle, "z6pre-logout-key-0002")
    lifecycle.wait_phase({"bootstrap"}, child, budget=60)
    lifecycle.login_and_initialize("z6pre0002")
    again = lifecycle.serving(child)

    assert again["pid"] == child.pid and again["owner"] == LOGIN_OWNER
    settings = json.loads((lifecycle.home / "settings.json").read_text())
    assert settings["owner"] == LOGIN_OWNER
    inventory = _operator_agent_inventory(lifecycle, expect_owner_agent=expect_owner_agent)
    assert inventory[0] == created["agent"]["agentId"]
    if installed:
        assert inventory[1] == "a.hho4425euizihop7465qfgtq7u"
    assert child.poll() is None, lifecycle.child_log(child)

    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=90) == 0, lifecycle.child_log(child)
    lifecycle.assert_nothing_left(child.pid)

    fresh = lifecycle.spawn()
    fresh_ping = lifecycle.serving(fresh)
    assert fresh_ping["owner"] == LOGIN_OWNER
    assert _operator_agent_inventory(lifecycle, expect_owner_agent=expect_owner_agent) == inventory
    fresh.send_signal(signal.SIGTERM)
    assert fresh.wait(timeout=90) == 0, lifecycle.child_log(fresh)
    lifecycle.assert_nothing_left(fresh.pid)



def test_restart_after_identity_commit_recovers_user_cell_before_device_or_org(lifecycle):
    from mobe.core.domain.cells.runtime import CACHE_FILENAME, read_cached_cell
    from mobe.kernel import subject_cell_id
    from tests.daemon.onboarding.wire.wire_support import commit_test_account
    from tests.support.runtime.environment import home_with_node_id

    sub = "12345678-1234-4321-8123-123456789abc"
    home_with_node_id(lifecycle.home)
    commit_test_account(lifecycle.home, owner=LOGIN_OWNER, issuer=ISSUER, user_id=sub)
    cell_id = subject_cell_id("user", "u." + sub)
    assert not (lifecycle.state / CACHE_FILENAME).exists()
    child = lifecycle.spawn(Z3_SERVING_DEVICE="fail")
    lifecycle.serving(child)
    status = lifecycle.call("onboarding.status")
    assert status["authenticated"] is True
    assert status["deviceReady"] is False
    assert status["userCell"] == {"cellId": cell_id, "localRevision": 1, "replication": "pending"}
    local = read_cached_cell(lifecycle.state / CACHE_FILENAME, cell_id)
    assert local is not None and not local.members
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=90) == 0, lifecycle.child_log(child)
    lifecycle.assert_nothing_left(child.pid)


@pytest.mark.parametrize("failure", ["authority-unbound", "cache-unreadable"])
def test_user_cell_recovery_failure_is_coded_and_restart_after_repair_starts(lifecycle, failure):
    """A pre-L3 binding or damaged cache fails closed, then a repaired home starts."""
    from mobe.core.domain.cells.runtime import CACHE_FILENAME
    from mobe.kernel import subject_cell_id
    from tests.daemon.onboarding.wire.wire_support import commit_test_account
    from tests.support.runtime.environment import home_with_node_id

    sub = "12345678-1234-4321-8123-123456789abc"
    pin = {"issuer": ISSUER, "userId": sub, "owner": LOGIN_OWNER}
    home_with_node_id(lifecycle.home)
    commit_test_account(lifecycle.home, owner=LOGIN_OWNER, issuer=ISSUER, user_id=sub)
    settings_path = lifecycle.home / "settings.json"
    cache_path = lifecycle.state / CACHE_FILENAME
    if failure == "authority-unbound":
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        del settings["homeAccount"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        expected_code = "USER_CELL_AUTHORITY_UNBOUND"
    else:
        lifecycle.state.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(b"not a sqlite cache")
        expected_code = "USER_CELL_CACHE_UNREADABLE"

    failed = lifecycle.spawn(Z3_SERVING_DEVICE="fail")
    assert failed.wait(timeout=90) != 0, lifecycle.child_log(failed)
    failure_log = lifecycle.child_log(failed)
    assert '"event":"daemon.start.failed"' in failure_log, failure_log
    assert f'"code":"{expected_code}"' in failure_log, failure_log
    lifecycle.assert_nothing_left(failed.pid)

    if failure == "authority-unbound":
        settings["homeAccount"] = pin
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
    else:
        cache_path.unlink()

    child = lifecycle.spawn(Z3_SERVING_DEVICE="fail")
    lifecycle.serving(child)
    status = lifecycle.call("onboarding.status")
    assert status["authenticated"] is True
    assert status["deviceReady"] is False
    assert status["userCell"] == {
        "cellId": subject_cell_id("user", "u." + sub),
        "localRevision": 1,
        "replication": "pending",
    }
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=90) == 0, lifecycle.child_log(child)
    lifecycle.assert_nothing_left(child.pid)
