"""Installed user Agent routes, sender Cell routes and adapter echo suppression."""

import pytest

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkSdkError
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import queue_rows, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, bound_sender as bound_sender, record_ends,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent, edit_gateway, fail_chats, install_cell, push_cell, user_agent_cell

DM, GROUP = "oc_dm_chat", "oc_group_chat"
SAMPLES = ("agent", "operator", "on-behalf", "routes", "empty", "unreadable", "unknown", "missing", "sender-cell")
SENDER_CELL = (True, None, "cell", ("",))
LOCAL_INBOX_ONLY = (False, ipc_errors.TARGET_UNRESOLVED, None, ())
INSTALLED_ROUTES = {
    "agent": (True, None, "user-agent", ("",)),
    "operator": (True, None, "user-agent", ("",)),
    "on-behalf": (True, None, "user-agent", ("",)),
    "routes": (True, None, "user-agent", ("group", "dm")),
    "empty": (False, ipc_errors.TARGET_UNRESOLVED, None, ()),
    "unreadable": (False, ipc_errors.USER_DELIVERY_UNAVAILABLE, None, ()),
    "unknown": (False, ipc_errors.SUBMIT_OUTCOME_UNKNOWN, None, ("",)),
    "sender-cell": SENDER_CELL,
}


def _installed(golden_daemon, monkeypatch, case):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=case != "missing")
    app = booted.app
    edit_gateway(app, defaultRoute="dm")
    cell = None
    if case != "missing":
        connections = tuple({"from": "im", "on": "user", "to": "im", "route": route}
                            for route in ("group", "dm")) if case == "routes" else ()
        cell = user_agent_cell(app, {} if case == "empty" else {"im": ADAPTER}, connections=connections)
        install_cell(app, cell)
        if case == "unreadable":
            lookup = app._cell_runtime.lookup
            monkeypatch.setattr(app._cell_runtime, "lookup", lambda key: None if key == cell.cell_id else lookup(key))
    if case == "unknown":
        fail_chats(booted.daemon.gateway, monkeypatch, {DM: LarkSdkError("returned no message id")})

    if case == "sender-cell":
        alpha = app.agents.require("alpha")
        cell = push_cell(alpha, {alpha.uri: ("harness", None), "im": ("adapter", ADAPTER)})
        install_cell(app, cell)
    return booted, cell


def _refused_alias(booted, params, *, origin="ipc"):
    app = booted.app
    before = {table: queue_rows(app, table) for table in ("inbox", "sender_copies")}
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("message.send", {**params, "to": [OWNER_USER]}, _trusted_message_origin=origin)
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert {table: queue_rows(app, table) for table in before} == before
    assert not booted.daemon.gateway.calls and not booted.daemon.user_delivery.requests


@pytest.mark.parametrize("case", SAMPLES)
@pytest.mark.parametrize("target", [OWNER_USER, BOUND_TARGET])
def test_installed_routes_observe_the_requested_recipient(golden_daemon, monkeypatch, bound_sender, case, target):
    booted, cell = _installed(golden_daemon, monkeypatch, case)
    app = booted.app
    caller = {"from": OWNER_USER} if case in ("operator", "on-behalf") else session(ALPHA)
    if case == "on-behalf":
        caller["onBehalfOf"] = ALPHA
    params = {**caller, "summary": "installed", "message": "body installed ☃", "idempotencyKey": "key-installed"}

    if target == BOUND_TARGET:
        expected = SENDER_CELL if case == "sender-cell" else LOCAL_INBOX_ONLY
    else:
        expected = INSTALLED_ROUTES.get(case)
    if expected is None:
        assert target == OWNER_USER
        _refused_alias(booted, params)
        return

    answer = (bound_sender(app, params) if target == BOUND_TARGET
              else app.handle("message.send", {**params, "to": [target]}))
    delivery, = answer["deliveries"]
    pushed, code, via, routes = expected
    assert (delivery["target"], delivery["accepted"], delivery["pushed"],
            delivery.get("pushCode"), delivery.get("via")) == (target, True, pushed, code, via)
    assert set(stored(app, answer["messageId"])) == {"inbox", "sender_copies"}
    assert stored(app, answer["messageId"])["inbox"]["recipient"] == target
    assert not booted.daemon.user_delivery.requests
    calls = booted.daemon.gateway.calls
    assert [(chat, key) for chat, _, key in calls] == [
        (GROUP if route == "group" else DM, f"key-installed:{target}:push:{cell.cell_id}:im:{route}")
        for route in routes
    ]
    record, = booted.logs.named("send.user_push")
    if pushed and case in ("agent", "sender-cell"):
        assert "receiverAdapter" not in delivery and answer["messageId"] == delivery["messageId"]
        assert calls[0][1] == f"转述自 {ALPHA}：\n\nbody installed ☃"
        assert record["targets"] == [{"member": "im", "adapter": ADAPTER, "route": "dm", "state": "sent",
                                      "code": None, "reason": None}]
    if target == OWNER_USER and case in ("empty", "unreadable"):
        assert record["pushSkipped"] == ("no-user-agent-target" if case == "empty" else "cell-unavailable")
    if case == "empty" or (pushed and case in ("agent", "sender-cell")):
        settle(booted)
        assert record_ends(app, answer["messageId"]) == {
            ("inbox", ALPHA, target), ("sender_copies", ALPHA, target),
        }


@pytest.mark.parametrize("target", [OWNER_USER, BOUND_TARGET])
@pytest.mark.parametrize(
    "members,connections",
    [
        (
            {"w2": ("harness", None), "im": ("adapter", ADAPTER)},
            ({"from": "w2", "on": "user", "to": "im"},),
        ),
        ({"im": ("adapter", None)}, ()),
    ],
    ids=["silenced-by-its-own-cell", "adapter-member-without-datum"],
)
def test_a_bound_sender_is_never_rescued_by_the_user_agent_cell(
    golden_daemon, monkeypatch, bound_sender, target, members, connections
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    alpha = app.agents.require("alpha")
    install_cell(app, push_cell(
        alpha, {alpha.uri: ("harness", None), **members},
        entry=alpha.uri, connections=connections,
    ))

    params = {**session(ALPHA), "summary": "s", "message": "bound", "idempotencyKey": "bound"}
    if target == OWNER_USER and not INSTALLED_ROUTES:
        _refused_alias(booted, params)
        return
    answer = bound_sender(app, params) if target == BOUND_TARGET else app.handle("message.send", {**params, "to": [target]})
    [delivery] = answer["deliveries"]
    assert delivery["target"] == target

    assert (delivery["pushed"], delivery["pushCode"]) == (False, ipc_errors.TARGET_UNRESOLVED)
    assert booted.daemon.gateway.calls == []


@pytest.mark.parametrize(("target", "entry"), [(OWNER_USER, "public"), (BOUND_TARGET, "local")])
@pytest.mark.parametrize(
    "sender",
    [f"adapter:lark:{ADAPTER}", f"adapter:lark:{ADAPTER}:oc_x"],
    ids=["adapter", "adapter-chat"],
)
def test_a_message_from_an_adapter_address_is_never_pushed(
    golden_daemon, monkeypatch, sender, target, entry
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)

    params = {"from": sender, "summary": "loop", "message": "loop", "idempotencyKey": "key-loop"}
    if target == OWNER_USER and not INSTALLED_ROUTES:
        _refused_alias(booted, params, origin="daemon")
        return
    if entry == "local":
        answer = app._send_local_user_message(target, params)
    else:
        answer = app.handle("message.send", {**params, "to": [target]}, _trusted_message_origin="daemon")
    if target == OWNER_USER:
        log, = booted.logs.named("send.user_push")
        assert (log["code"], log["pushSkipped"]) == (ipc_errors.TARGET_UNRESOLVED, "sender-is-adapter")

    [delivery] = answer["deliveries"]
    assert delivery.get("pushed") is not True
    assert booted.daemon.gateway.calls == []
    assert delivery["accepted"] and delivery["target"] == target
    assert "via" not in delivery
    assert booted.daemon.user_delivery.requests == []
