"""Inspect the inclusive registry and replay a self-send across two real daemon processes."""

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import (
    IsolatedHarness, _blocking_wait_until,
)
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.runtime._tmp import mobe_test_tmp_root

OWNER = "ua-owner"
SUBJECT = "ou_" + "7" * 32
TARGET = "user:" + OWNER
EXPECTED_AGENTS = frozenset({USER_AGENT_NAME})


@contextmanager
def _serving(harness):
    try:
        harness.start_daemon()
        yield
    finally:
        if harness.daemon is not None:
            harness.stop_daemon()


def _assert_registry_and_work(harness):
    database = harness.state / "agents.sqlite3"
    assert database.is_file()
    assert AgentRegistry.local_names(database) == EXPECTED_AGENTS
    assert harness.ipc("agent.list", {})["agents"] == []
    operator = {"actor": "user:" + OWNER, "all": True}
    assert harness.ipc("routine.list", operator)["routines"] == []
    assert harness.ipc("workflow.list", operator)["runs"] == []


def _events(harness):
    log = harness.state / "logs" / "daemon.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["event"] for line in log.read_text().splitlines() if line.strip()]


def test_owner_only_home_starts_with_its_public_agent_inventory():
    with TemporaryDirectory(dir=mobe_test_tmp_root(), prefix="uc11-") as directory:
        harness = IsolatedHarness(Path(directory))
        harness.write_owner(OWNER)
        with _serving(harness):
            _blocking_wait_until(lambda: any(e.startswith("user_agent.") for e in _events(harness)))
            events = _events(harness)
            first = next(e for e in events if e.startswith("user_agent."))
            assert first == "user_agent.created" and events.index("daemon.ready") < events.index(first)
            assert harness.ipc("agent.get", {"name": USER_AGENT_NAME})["agent"]["capabilities"] == {"template": "user"}
            _assert_registry_and_work(harness)


def test_a_bound_daemon_restarts_with_the_same_self_send_and_assert_registry_and_work() -> None:
    with TemporaryDirectory(dir=mobe_test_tmp_root(), prefix="uc11-") as directory:
        harness = IsolatedHarness(Path(directory))
        harness.environment.pop("MOBE_USER_ID", None)
        commit_test_account(harness.home, owner=OWNER, issuer="https://issuer.invalid", user_id=SUBJECT)
        params = {
            "from": TARGET, "to": [TARGET], "summary": "remember", "message": "remember",
            "idempotencyKey": "self-send-before-restart",
        }
        with _serving(harness):
            _blocking_wait_until(lambda: "user_agent.created" in _events(harness))
            _assert_registry_and_work(harness)
            sent = harness.ipc("message.send", params)
            delivery, = sent["deliveries"]
            assert delivery["target"] == TARGET and delivery["accepted"] and not delivery["queued"]
            query = {"from": TARGET, "conversationId": sent["conversationId"]}
            _blocking_wait_until(lambda: bool(harness.ipc("message.history", query)["entries"]))
            entry, = harness.ipc("message.history", query)["entries"]
            assert (entry["messageId"], entry["from"], entry["to"], entry["message"]) == (
                delivery["messageId"], TARGET, TARGET, "remember",
            )
            _assert_registry_and_work(harness)
        with _serving(harness):
            _assert_registry_and_work(harness)
            replay = harness.ipc("message.send", params)
            assert replay["deliveries"] == sent["deliveries"]
            assert replay["conversationId"] == sent["conversationId"]
            assert harness.ipc("message.history", query)["entries"] == [entry]
            status = harness.ipc("message.status", {"from": TARGET, "messageId": entry["messageId"]})
            record, = status["records"]
            assert (status["state"], record["messageId"], record["reason"]) == (
                "fetched", entry["messageId"], "ACK_RECEIVED",
            )
            _assert_registry_and_work(harness)
