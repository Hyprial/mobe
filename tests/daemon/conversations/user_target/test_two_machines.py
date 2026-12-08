"""UA2b item 10a: two machines of one owner derive one owner conversation.

The bound UID selects the local inbox in both homes. Historical Agent
addresses do not select that inbox, including when a retained marker exists.

Decision (2026-12-03, product rename): the derived ids in this file were
recorded again. The seed tags hold the product name and changed with it, by
owner ruling (the derivation seeds follow the rename as a breaking migration,
R2). Each new value had to agree between two sources: the renamed
derivation, and a standard-library reference that had first reproduced
every previous value from the source before the rename. The framing and
the formulas did not change. The record of the re-recording is in the
module docstring of ``tests/daemon/conversations/keys/test_frozen_keys.py``.
Only ``DEFAULT_ALPHA_USER`` changed.
"""

from __future__ import annotations

import pytest

from mobe.core.app.composition.conversations import compose_conversation_recorder

from mobe.kernel import DaemonRequestError, canonical_agent_uri, ipc_errors
from tests.daemon.acceptance.acceptance_support import attach_cell_orgfs
from tests.daemon.conversations.bypass.bypass_support import stored
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, user_agent_id_address
from tests.support.golden.app import (
    ALPHA,
    OWNER,
    SESSIONS,
    golden_daemon as golden_daemon,
)

DEFAULT_ALPHA_USER = "dc.274nyuw5e3t2r2mjhevbzyqpse"
SECOND = "node-2"
SECOND_ALPHA = canonical_agent_uri(OWNER, SECOND, "alpha")


def _machine(golden_daemon, monkeypatch, **options):
    daemon = golden_daemon(user_agent=True, bound_owner=True, links=False, **options)
    attach_cell_orgfs(daemon.app, monkeypatch)
    assert compose_conversation_recorder(daemon.app, start=False, clock_ms=daemon.clock.ms)
    return daemon.app


def _send(app, sender: str, to: str, key: str) -> dict:
    params = {"from": sender}
    if sender != BOUND_TARGET:
        params["sessionRef"] = SESSIONS["alpha"]
    return app.handle("message.send", {
        **params, "to": [to], "summary": "s", "message": f"body {key}",
        "idempotencyKey": f"key-{key}",
    }, _trusted_message_origin="ipc")


def test_both_machines_derive_the_same_owner_conversation(golden_daemon, monkeypatch) -> None:
    first = _machine(golden_daemon, monkeypatch)
    second = _machine(golden_daemon, monkeypatch, node=SECOND)
    assert (first.node_id, second.node_id) == ("node-1", SECOND)

    agent_to_owner = _send(first, ALPHA, BOUND_TARGET, "agent-to-owner")
    owner_to_agent = _send(second, BOUND_TARGET, ALPHA, "owner-to-agent")

    assert first.mobe_home != second.mobe_home
    assert agent_to_owner["conversationId"] == owner_to_agent["conversationId"] != DEFAULT_ALPHA_USER
    assert _send(first, ALPHA, BOUND_TARGET, "agent-to-owner")["deliveries"] == agent_to_owner["deliveries"]
    assert stored(first, agent_to_owner["messageId"])["inbox"]["recipient"] == BOUND_TARGET
    assert stored(second, agent_to_owner["messageId"]) == {}


def test_the_other_machines_instance_cannot_select_the_local_owner(golden_daemon, monkeypatch) -> None:
    first = _machine(golden_daemon, monkeypatch)
    second = _machine(golden_daemon, monkeypatch, node=SECOND)
    with pytest.raises(DaemonRequestError) as on_second:
        _send(second, SECOND_ALPHA, f"agent:{OWNER}:node-1:mobe-user", "via-first")
    with pytest.raises(DaemonRequestError) as on_first:
        _send(first, ALPHA, f"agent:{OWNER}:{SECOND}:mobe-user", "via-second")
    assert on_first.value.code == on_second.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not first._inbox.pending_messages(BOUND_TARGET)
    assert not second._inbox.pending_messages(BOUND_TARGET)


def test_each_machines_own_user_agent_id_form_cannot_select_the_local_owner(
    golden_daemon, monkeypatch
) -> None:
    """Each machine recognises the retained instance by its registry marker.

    The golden daemon pins ``uuid4``, so both machines mint the same token
    here; that two homes get different ids is pinned against real registries
    in ``tests/daemon/user_agent/test_user_agent_ensure.py``.
    """

    first = _machine(golden_daemon, monkeypatch)
    second = _machine(golden_daemon, monkeypatch, node=SECOND)
    mine, theirs = user_agent_id_address(first), user_agent_id_address(second)

    with pytest.raises(DaemonRequestError) as on_first:
        _send(first, ALPHA, mine, "via-own-id")
    with pytest.raises(DaemonRequestError) as on_second:
        _send(second, SECOND_ALPHA, theirs, "via-their-id")
    assert on_first.value.code == on_second.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not first._inbox.pending_messages(BOUND_TARGET)
    assert not second._inbox.pending_messages(BOUND_TARGET)
