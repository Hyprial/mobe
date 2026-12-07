"""An isolated bound daemon accepts a self-send across restart without provisioning an Agent."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import (
    IsolatedHarness, _blocking_wait_until,
)
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.runtime._tmp import mobe_test_tmp_root

OWNER = "ua-owner"
SUBJECT = "ou_" + "7" * 32
TARGET = "user:u." + SUBJECT


@contextmanager
def _serving(harness):
    try:
        harness.start_daemon()
        yield
    finally:
        if harness.daemon is not None:
            harness.stop_daemon()


def _no_implicit_work(harness):
    database = harness.state / "agents.sqlite3"
    assert database.is_file()
    assert AgentRegistry.local_names(database) == frozenset()
    assert harness.ipc("agent.list", {})["agents"] == []
    operator = {"actor": "user:" + OWNER, "all": True}
    assert harness.ipc("routine.list", operator)["routines"] == []
    assert harness.ipc("workflow.list", operator)["runs"] == []


def test_a_bound_daemon_restarts_with_the_same_self_send_and_no_implicit_work() -> None:
    with TemporaryDirectory(dir=mobe_test_tmp_root(), prefix="uc11-") as directory:
        harness = IsolatedHarness(Path(directory))
        harness.environment.pop("MOBE_USER_ID", None)
        commit_test_account(harness.home, owner=OWNER, issuer="https://issuer.invalid", user_id=SUBJECT)
        params = {
            "from": TARGET, "to": [TARGET], "summary": "remember", "message": "remember",
            "idempotencyKey": "self-send-before-restart",
        }
        with _serving(harness):
            _no_implicit_work(harness)
            sent = harness.ipc("message.send", params)
            delivery, = sent["deliveries"]
            assert delivery["target"] == TARGET and delivery["accepted"] and not delivery["queued"]
            query = {"from": TARGET, "conversationId": sent["conversationId"]}
            _blocking_wait_until(lambda: bool(harness.ipc("message.history", query)["entries"]))
            entry, = harness.ipc("message.history", query)["entries"]
            assert (entry["messageId"], entry["from"], entry["to"], entry["message"]) == (
                delivery["messageId"], TARGET, TARGET, "remember",
            )
            _no_implicit_work(harness)
        with _serving(harness):
            _no_implicit_work(harness)
            replay = harness.ipc("message.send", params)
            assert replay["deliveries"] == sent["deliveries"]
            assert replay["conversationId"] == sent["conversationId"]
            assert harness.ipc("message.history", query)["entries"] == [entry]
            status = harness.ipc("message.status", {"from": TARGET, "messageId": entry["messageId"]})
            record, = status["records"]
            assert (status["state"], record["messageId"], record["reason"]) == (
                "fetched", entry["messageId"], "ACK_RECEIVED",
            )
            _no_implicit_work(harness)
