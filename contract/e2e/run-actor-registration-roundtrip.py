#!/usr/bin/env python3
# S8b (2026-12-07, t1rd ruling A): members come from the product
# ``agent.attach`` entry, which records an external identity without launching
# a harness, instead of the retired ``session.register``; the local operator
# reads, opens and acks on the attached member's behalf, and each member sends
# under its own name because a node name is not a sender.  The internal agent
# id is the only stable route: the canonical address is
# ``agent:<owner>:<node>:<agentId>`` and a bare name resolves only against
# local desired state and the local registry (agents_registry.py
# ``_known_local_agent_alias``), so a remote bare name is refused
# ``TARGET_IS_NODE`` without an outbox row, and cross-node bare ambiguity no
# longer exists; local same-name ambiguity is covered by
# tests/daemon/identity/aliases/test_alias_input_surfaces.py.  The org space
# step is dropped: remote visibility and delivery hold before any org exists,
# and its join now needs a device roster this proof does not exercise.
"""Isolated two-daemon proof for canonical actor registration compatibility."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from mobe.kernel.impl.contracts.daemon.ipc_errors import TransientDaemonError

import sys

# Stand on its own when loaded by path (spec_from_file_location in the CI
# baseline tests), not only when run as a script: the sibling helper module
# lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (
    IsolatedDaemon,
    free_tcp_endpoint,
    mobe_executable,
    teardown_guard,
)

OWNER = "regfix-owner"
OPERATOR = f"user:{OWNER}"
LEFT_ACTOR = "left-adjutant"
RIGHT_ACTOR = "hq-adjutant"


def attach(daemon: IsolatedDaemon, name: str, node: str) -> dict[str, Any]:
    attached = daemon.request("agent.attach", {"name": name})
    expected = f"agent:{OWNER}:{node}:{attached.get('agentId')}"
    if (
        attached.get("actor") != expected
        or attached.get("name") != name
        or attached.get("custody") != "external"
        or attached.get("attached") is not True
        or attached.get("created") is not True
    ):
        raise AssertionError(f"attach of {name} was not canonical: {attached}")
    return attached


def on_behalf(actor: str) -> dict[str, str]:
    return {"from": OPERATOR, "onBehalfOf": actor}


def pending(daemon: IsolatedDaemon, actor: str) -> dict[str, Any]:
    return daemon.request("message.pending.list", on_behalf(actor))


def message_ids(value: dict[str, Any]) -> list[str]:
    messages = value.get("messages", [])
    return [
        str(item["messageId"])
        for item in messages
        if isinstance(item, dict) and isinstance(item.get("messageId"), str)
    ]


def read_body(daemon: IsolatedDaemon, actor: str, message_id: str) -> dict[str, Any]:
    """The message body: pending rows no longer carry it (C07)."""

    return daemon.request(
        "message.read_body", {**on_behalf(actor), "messageId": message_id}
    )


def ack(daemon: IsolatedDaemon, actor: str, message_id: str) -> None:
    result = daemon.request(
        "message.ack", {**on_behalf(actor), "messageId": message_id}
    )
    if result.get("acknowledged") is not True:
        raise AssertionError(f"message acknowledgement failed: {result}")


def visible(daemon: IsolatedDaemon, actor: str) -> None:
    daemon.wait(
        lambda: daemon.command("message", "targets", "--json"),
        lambda value: any(
            isinstance(item, dict) and item.get("actor") == actor
            for item in value.get("targets", [])
        ),
    )


def send(daemon: IsolatedDaemon, sender: str, target: str, text: str) -> dict[str, Any]:
    return daemon.command(
        "message", "send", "--from", sender, "--to", target,
        "--summary", text, text, "--json",
    )


def receive(daemon: IsolatedDaemon, actor: str, sent: dict[str, Any], text: str) -> None:
    message_id = str(sent["messageId"])
    listed = daemon.wait(
        lambda: pending(daemon, actor),
        lambda value: message_ids(value) == [message_id],
    )
    (row,) = listed["messages"]
    if row.get("summary") != text:
        raise AssertionError(f"delivered summary mismatch: {listed}")
    body = read_body(daemon, actor, message_id)
    if body.get("message") != text:
        raise AssertionError(f"delivered body mismatch: {body}")
    ack(daemon, actor, message_id)
    if message_ids(pending(daemon, actor)):
        raise AssertionError(f"acknowledged message is still pending for {actor}")


def main() -> int:
    executable = mobe_executable()
    endpoint = free_tcp_endpoint()
    with tempfile.TemporaryDirectory(prefix="mobe-regfix-") as temporary:
        root = Path(temporary)
        left = IsolatedDaemon(executable, root / "left", "regfix-left", listen=endpoint)
        right = IsolatedDaemon(
            executable, root / "right", "regfix-right", connect=endpoint
        )
        left.env["MOBE_OWNER"] = OWNER
        right.env["MOBE_OWNER"] = OWNER
        with teardown_guard(right.stop, left.stop):
            left.start()
            right.start()

            registration = attach(right, RIGHT_ACTOR, "regfix-right")
            right_uri = str(registration["actor"])
            left_registration = attach(left, LEFT_ACTOR, "regfix-left")
            left_uri = str(left_registration["actor"])
            visible(left, right_uri)
            visible(right, left_uri)

            direct = send(left, LEFT_ACTOR, right_uri, "canonical-direct")
            receive(right, right_uri, direct, "canonical-direct")
            reverse = send(right, RIGHT_ACTOR, left_uri, "canonical-reverse")
            receive(left, left_uri, reverse, "canonical-reverse")

            before = left.ps()["outboxCount"]
            remote_bare = left.command(
                "message",
                "send",
                "--from",
                LEFT_ACTOR,
                "--to",
                RIGHT_ACTOR,
                "--summary",
                "remote-bare",
                "remote-bare",
                "--json",
                exits=(1,),
            )
            if remote_bare.get("code") != "TARGET_IS_NODE":
                raise AssertionError(f"remote bare name was not refused: {remote_bare}")
            if left.ps()["outboxCount"] != before:
                raise AssertionError("refused remote bare send created an outbox row")
            if message_ids(pending(right, right_uri)):
                raise AssertionError("refused remote bare send reached the remote inbox")

            print(
                "EVIDENCE "
                + json.dumps(
                    {
                        "registration": registration["actor"],
                        "reverseRegistration": left_registration["actor"],
                        "canonicalTarget": direct["deliveries"][0]["target"],
                        "reverseCanonicalTarget": reverse["deliveries"][0]["target"],
                        "remoteBareCode": remote_bare["code"],
                        "outboxUnchanged": True,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
    print(
        "RESULT PASS actor-registration canonical=1 remote-visible=1 "
        "direct-bidirectional=1 remote-bare-refused=1 cleanup=1"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    # PR #332 F4②: a surfaced runner transient is the shared registry class
    # (RuntimeError-based), no longer an AssertionError subclass; keep it in
    # the failure report so the RESULT FAIL line still prints for it.
    except (AssertionError, KeyError, OSError, TransientDaemonError) as error:
        print(f"RESULT FAIL actor-registration {error}")
        raise SystemExit(1) from error
