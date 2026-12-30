"""Only a confirmed, pinned, still-current assignment may precede a switch."""

from dataclasses import replace
import json

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from .support import confirmation, operator as operator, prepare


def verify(rig, proposal, **overrides):
    from mobe.core.app.application.actors.communications.operator import authorize

    return authorize(rig.app, "foo", {**confirmation(rig, proposal), **overrides})


def test_unique_approval_previews_current_visibility_and_cannot_act_as_a_launch(operator):
    op = operator
    record = op.app.agents.create("foo", cwd=op.app.test_workspace)
    op.orgs.extend([
        {"org": "shared", "spaceId": "first", "listed": False},
        {"org": "shared", "spaceId": "second", "listed": True},
    ])
    offer = prepare(op)
    assert offer["agent"] == record.uri and offer["member"] == "foo"
    assert offer["account"] == "test-user" and offer["device"] == op.app.node_id
    assert offer["orgs"] == op.orgs
    assert offer["host"] == "installation" and offer["context"] == "route"
    assert "sessionRef" not in json.dumps(offer) and "publicKey" not in offer
    assert not offer["legacy"] and not offer["create"]
    verified = verify(op, offer)
    assert verified.intent.proposed.agent == record.uri
    assert verified.intent.proposed.version == offer["version"]
    assert verified.intent.subject.entity == str(record.entity_token)
    assert not op.store.path.exists()
    assert not op.launcher.launches and op.app.agents.require("foo") == record
    with pytest.raises(DaemonRequestError):
        verify(op, offer)


def test_no_side_effects_when_new_name_is_declined_or_taken_before_confirmation(operator):
    op = operator
    offer = prepare(op)
    assert offer["create"] and offer["agent"] is None
    assert not op.app.agents.get("foo") and not op.store.path.exists()
    op.app.agents.create("foo")
    with pytest.raises(DaemonRequestError):
        verify(op, offer)
    assert not op.store.path.exists() and not op.launcher.launches


@pytest.mark.parametrize("change", [
    "login", "owner", "cancel", "nonce", "version", "op", "signature", "custody", "visible", "untrusted",
    "capabilities", "pending", "ambiguous", "unexpected", "missing-legacy-proof",
])
def test_every_unknown_aborts_before_stopping_a_member(operator, change):
    op = operator
    legacy = change == "missing-legacy-proof"
    record = op.app.agents.create("foo", capabilities={"custody": "external"} if legacy else {})
    if change == "untrusted":
        with pytest.raises(DaemonRequestError):
            prepare(op, host="invented")
        return
    if change == "capabilities":
        with pytest.raises(DaemonRequestError):
            prepare(op, capabilities=["route"])
        return
    offer = prepare(op)
    options = {}
    if change == "login":
        op.login = "test-issuer", "test-user", 5
    if change == "owner":
        op.login = None
    if change == "cancel":
        options["confirm"] = False
    if change == "nonce":
        options["approval"] = "not-this"
    if change == "version":
        options["version"] = "bad"
    if change == "op":
        options["operation"] = "someone-else"
    if change == "signature":
        options["signature"] = "no"
    if change == "visible":
        op.orgs.append({"org": "shared", "spaceId": "space", "listed": True})
    if change == "custody":
        assert op.app.agents.compare_and_swap(record, replace(record, capabilities={"custody": "external"}))
    if change == "pending":
        target = verify(op, prepare(op, operation="first"))
        op.store.begin(target.intent)
    if change == "ambiguous":
        op.supervisor.rows = None
        op.supervisor.core_absent = lambda: False
    if change == "unexpected":
        options["command"] = ["test"]
    with pytest.raises(DaemonRequestError):
        verify(op, offer, **options)
    assert not op.launcher.launches and not op.supervisor.removed
    assert not op.store.path.exists() or change == "pending"
    assert op.app.agents.require("foo").entity_token == record.entity_token


def test_preview_counts_individual_attempts_and_refuses_incomplete_journal(operator):
    op = operator
    actor = op.app.agents.create("foo")
    rows = [
        {"seq": seq, "state": "confirmed", "messageIds": [str(seq)]}
        for seq in range(1, 501)
    ]
    rows.append({"seq": 501, "state": "unknown", "messageIds": ["d2", "d3"]})

    def read(uri, member, *, after, limit):
        assert (uri, member) == (actor.uri, "foo")
        return rows[after:after + limit]

    op.app._inbox.member_deliveries = read
    assert prepare(op)["attempts"] == {"accepted": 500, "uncertain": 2}
    rows[-1]["state"] = "missing"
    with pytest.raises(DaemonRequestError):
        prepare(op)


def test_an_unclaimed_live_managed_terminal_blocks_activation(operator):
    from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence

    op = operator
    agent = op.app.agents.create("foo")
    key = MemberTerminalKey(agent.agent_id, "foo", "tui")
    live = ObservedTerminal(key, "ref", TerminalEvidence.LIVE, "digest", "core", "generation", 1000)
    op.supervisor.rows = (live,)
    with pytest.raises(DaemonRequestError):
        prepare(op)
    assert not op.store.path.exists() and not op.supervisor.removed and not op.launcher.launches
