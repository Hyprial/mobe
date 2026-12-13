# S8b (2026-12-07, t1rd ruling A applied to the remaining runners): the
# sender-side receipt is read by the local operator on the reporter's behalf
# (``message.status`` with ``onBehalfOf``), not under a session minted by the
# retired ``session.register``.  The reporter never runs a harness here; the
# session existed only to read that receipt.
# 2026-12-10: ``message.history`` is retired; the owner finds the conversation
# cell of the escalation's send-side id with ``conversations.list`` and reads
# it with ``conversations.history``.
"""Verify a UID-addressed Routine alert and its receipt on one isolated POSIX daemon.

Run: uv run --extra test python -m scripts.verify.user_cell_routine_escalation
The login record and task source are fixtures. The daemon, Routine, inbox and queries are real.
"""

from pathlib import Path
from shlex import quote
from tempfile import TemporaryDirectory
import json
import os

import yaml

from contract.e2e._daemon_runner import (
    E2E_TEST_ISSUER, E2E_TEST_OWNER, IsolatedDaemon, mobe_executable, paired_user_id, short_temp_root,
)
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from mobe.core.domain.messaging.conversations.ids import default_conversation_id, endpoint_key

ROUTINE = "uc11-escalation"
TEXT = "UC11 isolated escalation"
SUBJECT = paired_user_id(E2E_TEST_OWNER)
OWNER = "user:u." + SUBJECT


def prepare(daemon: IsolatedDaemon) -> None:
    root = daemon.root
    source = root / "bin"
    source.mkdir()
    task = source / "task"
    records = json.dumps([{"uuid": "uc11-task", "description": TEXT, "tags": []}])
    task.write_text('#!/bin/sh\n[ "$*" = "+uc11 export" ] || exit 1\n'
                    f"printf '%s\\n' {quote(records)}\n")
    task.chmod(0o700)
    daemon.env = {key: daemon.env[key] for key in (
        "MOBE_HOME", "MOBE_NODE_ID", "HARNESS_STATE_DIR",
        "MOBE_PEER_DISCOVERY", "MOBE_NETWORK_ISOLATED",
    )}
    commit_test_account(root / "home", owner=E2E_TEST_OWNER, issuer=E2E_TEST_ISSUER, user_id=SUBJECT)
    profile = root / "profile"
    profile.mkdir(mode=0o700)
    daemon.env.update(HOME=str(profile), PATH=str(source) + os.pathsep + os.defpath,
                      XDG_CONFIG_HOME=str(profile / "config"), XDG_DATA_HOME=str(profile / "data"),
                      XDG_CACHE_HOME=str(profile / "cache"), XDG_STATE_HOME=str(profile / "state"))


def run(daemon: IsolatedDaemon) -> dict:
    workspace = daemon.root / "workspace"
    workspace.mkdir(mode=0o700)
    created = daemon.command("agent", "create", "--name", "uc11-reporter", "--cwd", str(workspace), "--json")
    actor = created["agent"]["uri"]
    document = {
        "version": 2, "mode": "source", "name": ROUTINE, "actor": actor,
        "schedule": {"interval": "60s"}, "source": {"kind": "taskwarrior", "filter": "+uc11"},
        "policy": {"routes": [{"tag": "route:self", "target": "self"}], "default": "escalate",
                   "task_template": "{{task.description}}"},
        "on_task_timeout": {"action": "escalate", "escalate_to": OWNER},
    }
    spec = daemon.root / "routine.yaml"
    spec.write_text(yaml.safe_dump(document))
    plan = daemon.command("routine", "plan", str(spec), "--json")["plan"]
    assert plan["escalateTo"] == OWNER, plan
    daemon.command("routine", "add", str(spec), "--json")
    daemon.wait(lambda: daemon.request("routine.status", {"name": ROUTINE, "actor": "user:" + E2E_TEST_OWNER}),
                lambda row: "escalated" in row["outcomes"], timeout=90)
    conversation = default_conversation_id(endpoint_key(actor), endpoint_key(OWNER))
    listed = daemon.wait(lambda: daemon.request("conversations.list", {"from": OWNER}),
                         lambda result: any(head["legacyConversationId"] == conversation
                                            for head in result["conversations"]))
    cell, = [head["conversationId"] for head in listed["conversations"]
             if head["legacyConversationId"] == conversation]
    page = daemon.wait(lambda: daemon.request("conversations.history", {"from": OWNER, "conversationId": cell}),
                       lambda result: bool(result["entries"]))
    entry, = page["entries"]
    assert (entry["from"], entry["to"], entry["message"]) == (actor, OWNER, TEXT), entry
    message_id = entry["messageId"]
    sender = {"from": OWNER, "onBehalfOf": actor}
    receipt = daemon.wait(lambda: daemon.request("message.status", {**sender, "messageId": message_id}),
                          lambda result: result["state"] == "fetched")
    record, = receipt["records"]
    assert (record["messageId"], record["reason"]) == (message_id, "ACK_RECEIVED"), record
    return {"sender": actor, "recipient": entry["to"], "messageId": message_id,
            "conversationId": conversation, "state": receipt["state"], "reason": record["reason"]}


def main() -> None:
    with TemporaryDirectory(prefix="uc11-", dir=short_temp_root()) as directory:
        daemon = IsolatedDaemon(mobe_executable(), Path(directory), "uc11-node", committed_test_identity=True)
        prepare(daemon)
        try:
            daemon.start()
            result = run(daemon)
        finally:
            daemon.stop()
            if (daemon.root / "state").is_dir():
                daemon.wait_stopped()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
