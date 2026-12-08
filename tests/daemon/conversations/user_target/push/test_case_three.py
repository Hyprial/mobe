"""Retained user agent routes cannot override a sender Cell or reflect an adapter message."""

import pytest

from mobe.kernel import ipc_errors
from tests.daemon.acceptance.acceptance_support import send
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, boot_with_bound_owner
from tests.support.golden.app import ADAPTER, ALPHA, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent, install_cell, push_cell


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
    golden_daemon, monkeypatch, members, connections
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    alpha = app.agents.require("alpha")
    install_cell(app, push_cell(
        alpha, {alpha.uri: ("harness", None), **members},
        entry=alpha.uri, connections=connections,
    ))

    [delivery] = send(app, ALPHA, BOUND_TARGET, "bound")["deliveries"]

    assert (delivery["pushed"], delivery["pushCode"]) == (False, ipc_errors.TARGET_UNRESOLVED)
    assert booted.daemon.gateway.calls == []


@pytest.mark.parametrize(
    "sender",
    [f"adapter:lark:{ADAPTER}", f"adapter:lark:{ADAPTER}:oc_x"],
    ids=["adapter", "adapter-chat"],
)
def test_a_message_from_an_adapter_address_is_never_pushed(
    golden_daemon, monkeypatch, sender
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)

    answer = app.handle("message.send", {
        "from": sender, "to": [BOUND_TARGET], "summary": "loop",
        "message": "loop", "idempotencyKey": "key-loop",
    }, _trusted_message_origin="daemon")

    [delivery] = answer["deliveries"]
    assert delivery.get("pushed") is not True
    assert booted.daemon.gateway.calls == []
    assert delivery["accepted"] and delivery["target"] == BOUND_TARGET
    assert "via" not in delivery
    assert booted.daemon.user_delivery.requests == []
