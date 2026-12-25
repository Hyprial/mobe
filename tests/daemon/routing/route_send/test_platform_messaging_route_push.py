"""Step 1 (#2308): outbound Lark text sends traverse ``PlatformMessaging.send``.

Verifies single-chat, fanout, and user-copy delivery counts (``route_once``),
proves all three route_push entry points (``push_to_route_name``,
``_post_copy``, ``push_selected_route``) have zero bypass around
``LarkMessaging.send``, and pins failure classification and ``__cause__``
identity for ``LarkApiError``, ``TimeoutError``, and
``GatewayAdmissionRefused``.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from mobe.core.edge.adapters.platform.lark.outbound.gateway import GatewayAdmissionRefused
from mobe.core.edge.adapters.platform.lark.outbound.messaging import LarkMessaging
from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError
from mobe.core.edge.adapters.transport.network.route_delivery import RouteResource
from mobe.core.edge.adapters.transport.network.route_push import (
    NOT_SENT,
    SENT,
    UNKNOWN,
    CopyTarget,
    PushFailure,
    push_selected_route,
    push_to_adapter_route,
    push_user_copy,
)
from mobe.core.runtime.ports.platform_messaging import (
    ChatTarget,
    OperationFailure,
    SendItemReceipt,
    SendReceipt,
    SendRequest,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import send as send_message
from tests.daemon.conversations.bypass.bypass_support import boot
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
)
from tests.daemon.routing.front_door.support import ADAPTER as FRONT_ADAPTER
from tests.daemon.routing.front_door.support import Gateway as FrontGateway
from tests.daemon.routing.front_door.support import make_app
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, install_cell, push_cell
from tests.support.runtime._owned_applications import (
    owned_applications as owned_applications,
)
from tests.support.user_cell.serving import selected_peer as selected_peer

DM = "oc_dm_chat"
GROUP = "oc_group_chat"
FANOUT_ROUTES = [
    {"name": "dm", "type": "direct", "nativeId": DM},
    {"name": "group", "type": "direct", "nativeId": GROUP},
    {"name": "both", "type": "fanout", "members": ["dm", "group"]},
]


def test_platform_messaging_value_types_are_frozen_with_slots() -> None:
    target = ChatTarget("oc_1")
    req = SendRequest(operation_id="op-1", instance="lark", target=target, text="hi")
    receipt = SendReceipt("om-1", items=(SendItemReceipt("text", None, "confirmed", "om-1"),))
    err = RuntimeError("boom")
    failure = OperationFailure("unknown", err, items=(SendItemReceipt("text", None, "unknown"),))

    assert (req.operation_id, req.instance, req.target.native_id, req.text) == (
        "op-1",
        "lark",
        "oc_1",
        "hi",
    )
    assert receipt.native_message_id == "om-1"
    assert (failure.state, failure.cause) == ("unknown", err)
    for obj, attr, val in (
        (target, "native_id", "oc_2"),
        (req, "text", "bye"),
        (receipt, "native_message_id", "om-2"),
        (failure, "state", "not-sent"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(obj, attr, val)
        assert not hasattr(obj, "__dict__")
    with pytest.raises(TypeError):
        SendReceipt("om-missing-items")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        OperationFailure("unknown", err)  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="unsupported failure state"):
        OperationFailure("sent", err, items=())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="confirmed"):
        OperationFailure("not-sent", err, items=(), native_message_id="om-1")
    with pytest.raises(ValueError, match="confirmed"):
        OperationFailure(
            "not-sent",
            err,
            items=(SendItemReceipt("text", None, "not-sent", reason="refused"),),
            native_message_id="om-1",
        )


def test_lark_messaging_resolves_send_chat_dynamically_and_propagates_code_errors() -> None:
    calls: list[tuple[str, str, str]] = []

    class _Gateway:
        def send_chat(self, chat_id: str, text: str, *, idempotency_key: str) -> str:
            return "original"

    gateway = _Gateway()
    port = LarkMessaging(gateway)

    def replaced(chat_id: str, text: str, *, idempotency_key: str) -> str:
        calls.append((chat_id, text, idempotency_key))
        return "replaced-id"

    gateway.send_chat = replaced  # type: ignore[method-assign]
    req = SendRequest("op-dyn", "lark", ChatTarget("oc_dyn"), "hello")
    assert port.send(req) == SendReceipt(
        "replaced-id", items=(SendItemReceipt("text", None, "confirmed", "replaced-id"),)
    )
    assert calls == [("oc_dyn", "hello", "op-dyn")]

    for code_error in (NameError("missing"), ImportError("missing-mod")):
        def fail_code(*_args: Any, _err: BaseException = code_error, **_kwargs: Any) -> str:
            raise _err

        gateway.send_chat = fail_code  # type: ignore[method-assign]
        with pytest.raises(type(code_error)) as raised:
            port.send(req)
        assert raised.value is code_error


def test_route_once_single_chat_and_fanout_via_adapter_routes_send(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    edit_gateway(app, routes=FANOUT_ROUTES)

    single = app.handle(
        "adapter.routes.send",
        {"from": OWNER_USER, "onBehalfOf": ALPHA, "route": "group", "message": "one"},
        _trusted_message_origin="ipc",
    )
    assert single["ok"] is True
    assert [post["chatId"] for post in single["posts"]] == [GROUP]
    assert [(chat, text) for chat, text, _ in gateway.calls] == [
        (GROUP, f"转述自 {ALPHA}：\n\none"),
    ]

    before_fanout = len(gateway.calls)
    fanout = app.handle(
        "adapter.routes.send",
        {"from": OWNER_USER, "onBehalfOf": ALPHA, "route": "both", "message": "many"},
        _trusted_message_origin="ipc",
    )
    assert fanout["ok"] is True
    assert [post["chatId"] for post in fanout["posts"]] == [DM, GROUP]
    assert [(chat, text) for chat, text, _ in gateway.calls[before_fanout:]] == [
        (DM, f"转述自 {ALPHA}：\n\nmany"),
        (GROUP, f"转述自 {ALPHA}：\n\nmany"),
    ]
    fanout_keys = [key for _, _, key in gateway.calls[before_fanout:]]
    assert fanout_keys[0].endswith(":dm") and fanout_keys[1].endswith(":group")


def test_route_once_user_copy_posts_each_chat_once(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    edit_gateway(app, routes=FANOUT_ROUTES, defaultRoute=None)
    agent = app.agents.require("alpha")
    install_cell(
        app,
        push_cell(
            agent,
            {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)},
            connections=({"from": agent.uri, "on": "user", "to": "im", "route": "both"},),
        ),
    )

    [delivery] = send_message(app, ALPHA, BOUND_TARGET, "copy-once")["deliveries"]

    assert (delivery["accepted"], delivery["pushed"], delivery["via"]) == (True, True, "cell")
    assert [chat for chat, _, _ in booted.daemon.gateway.calls] == [DM, GROUP]


def test_blocking_lark_messaging_send_stops_push_to_route_name(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    intercepted: list[SendRequest] = []

    def block(self: LarkMessaging, request: SendRequest) -> SendReceipt:
        intercepted.append(request)
        raise RuntimeError("blocked at PlatformMessaging.send")

    monkeypatch.setattr(LarkMessaging, "send", block)

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "adapter.routes.send",
            {"from": OWNER_USER, "onBehalfOf": ALPHA, "route": "group", "message": "blocked-route-name"},
            _trusted_message_origin="ipc",
        )

    assert raised.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert gateway.calls == []
    assert len(intercepted) == 1
    assert intercepted[0].instance == ADAPTER
    assert intercepted[0].target == ChatTarget(GROUP)
    assert intercepted[0].text == "blocked-route-name"
    assert intercepted[0].sender == ALPHA


def test_blocking_lark_messaging_send_stops_user_copy(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    edit_gateway(app, defaultRoute="dm")
    agent = app.agents.require("alpha")
    install_cell(
        app,
        push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}),
    )
    intercepted: list[SendRequest] = []

    def block(self: LarkMessaging, request: SendRequest) -> SendReceipt:
        intercepted.append(request)
        return SendReceipt(
            "om-stub-copy",
            items=(SendItemReceipt("text", None, "confirmed", "om-stub-copy"),),
        )

    monkeypatch.setattr(LarkMessaging, "send", block)

    [delivery] = send_message(app, ALPHA, BOUND_TARGET, "blocked-copy")["deliveries"]

    assert delivery["accepted"] is True
    assert delivery["pushed"] is True
    assert booted.daemon.gateway.calls == []
    assert len(intercepted) == 1
    assert intercepted[0].instance == ADAPTER
    assert intercepted[0].target == ChatTarget(DM)


def test_blocking_lark_messaging_send_stops_push_selected_route(
    selected_peer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    peer = selected_peer
    intercepted: list[SendRequest] = []

    def block(self: LarkMessaging, request: SendRequest) -> SendReceipt:
        intercepted.append(request)
        raise RuntimeError("blocked selected route")

    monkeypatch.setattr(LarkMessaging, "send", block)

    result = push_selected_route(peer.app, "work", "inbox", peer.request("sel-block"))

    assert result.accepted is False
    assert result.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert peer.gateway.count() == 0
    assert len(intercepted) == 1
    assert intercepted[0].instance == "work"
    assert intercepted[0].target == ChatTarget("fixture-private")


@pytest.mark.parametrize(
    ("error", "expected_state", "expected_reason"),
    [
        (
            LarkApiError(
                "send message",
                99991679,
                "missing scope",
                missing_scopes=("im:message",),
                authorization_url="https://open.example/auth",
            ),
            NOT_SENT,
            "provider-refused",
        ),
        (TimeoutError("gateway timed out"), UNKNOWN, "outcome-unknown"),
        (GatewayAdmissionRefused("overloaded"), UNKNOWN, "outcome-unknown"),
    ],
    ids=["lark-api-error", "timeout-error", "gateway-admission-refused"],
)
def test_failure_classification_preserves_state_reason_and_exact_cause(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    expected_state: str,
    expected_reason: str,
) -> None:
    gateway = FrontGateway({"oc_dm": error})
    app = make_app(tmp_path, monkeypatch, gateway)

    with pytest.raises(PushFailure) as raised:
        push_to_adapter_route(
            app,
            adapter=FRONT_ADAPTER,
            route="dm",
            text="hello",
            sender="agent:alice:fd-mac:worker",
            idempotency_key="op-classify",
        )

    failure = raised.value
    assert (failure.state, failure.reason) == (expected_state, expected_reason)
    assert failure.__cause__ is error


def test_a_push_with_files_uses_one_gateway_and_posts_nothing_around_the_port(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = FrontGateway()
    app = make_app(tmp_path, monkeypatch, gateway)
    resolve = app._route_lark_gateway
    resolved: list[object] = []

    def record(config: Any) -> object:
        resolved.append(resolve(config))
        return resolved[-1]

    def block(self: LarkMessaging, request: SendRequest) -> OperationFailure:
        return OperationFailure(
            "not-sent",
            RuntimeError("blocked"),
            items=(SendItemReceipt("text", None, "not-sent", reason="blocked"),),
        )

    monkeypatch.setattr(app, "_route_lark_gateway", record)
    monkeypatch.setattr(LarkMessaging, "send", block)

    with pytest.raises(PushFailure) as raised:
        push_to_adapter_route(
            app,
            adapter=FRONT_ADAPTER,
            route="dm",
            text="with a file",
            sender="agent:alice:fd-mac:worker",
            idempotency_key="op-file",
            resources=(RouteResource("report.pdf", "file", "application/pdf", b"%PDF"),),
        )

    assert (raised.value.state, raised.value.posts) == (NOT_SENT, ())
    assert gateway.posted == 0
    assert len(resolved) == 1


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("", "no-att"),
        ("", "with-att"),
        ("", "second-fail"),
        (None, "no-att"),
        (None, "with-att"),
        (None, "second-fail"),
    ],
    ids=[
        "empty-no-att", "empty-with-att", "empty-second-fail",
        "none-no-att", "none-with-att", "none-second-fail",
    ],
)
def test_attribute_false_empty_string_and_none_matrix_matches_baseline(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    text: str | None,
    mode: str,
) -> None:
    class _MatrixGateway:
        def __init__(self, *, fail_second: bool) -> None:
            self.fail_second = fail_second
            self.calls: list[tuple[str, str, str]] = []
            self.files: list[tuple[str, str, str]] = []
            self._n = 0

        def send_chat(self, chat_id: str, body: str, *, idempotency_key: str) -> str:
            self.calls.append((chat_id, body, idempotency_key))
            self._n += 1
            return f"om_txt_{self._n}"

        def send_chat_file(
            self,
            chat_id: str,
            name: str,
            data: bytes,
            *,
            media_type: str,
            idempotency_key: str,
        ) -> dict[str, Any]:
            self.files.append((chat_id, name, idempotency_key))
            if self.fail_second and len(self.files) == 2:
                raise LarkApiError("send file", 230001, "refused second file")
            self._n += 1
            return {
                "kind": "file",
                "fileName": name,
                "mediaType": media_type,
                "sizeBytes": len(data),
                "fileKey": f"fk_{len(self.files)}",
                "nativeMessageId": f"om_file_{len(self.files)}",
            }

    gw = _MatrixGateway(fail_second=(mode == "second-fail"))
    app = make_app(tmp_path, monkeypatch, gw)
    resources = (
        ()
        if mode == "no-att"
        else (
            RouteResource("a.txt", "file", "text/plain", b"aaa"),
            RouteResource("b.txt", "file", "text/plain", b"bbb"),
        )
    )
    target = CopyTarget(member="im", is_adapter_member=True, adapter=FRONT_ADAPTER, route="dm")
    expected_key = "tk:push:cell-1:im:dm"
    [outcome] = push_user_copy(
        app,
        cell_id="cell-1",
        targets=(target,),
        text=text,  # type: ignore[arg-type]
        sender="agent:alice:fd-mac:worker",
        target_key="tk",
        attribute=False,
        resources=resources,
    )

    if text == "":
        assert gw.calls == [("oc_dm", "", expected_key)]
        if mode == "no-att":
            assert gw.files == []
            assert (outcome.state, outcome.code, outcome.reason) == (SENT, None, None)
            assert outcome.native_message_ids == ("om_txt_1",)
            assert outcome.resource_deliveries == ()
        elif mode == "with-att":
            assert gw.files == [
                ("oc_dm", "a.txt", f"{expected_key}:resource:0"),
                ("oc_dm", "b.txt", f"{expected_key}:resource:1"),
            ]
            assert (outcome.state, outcome.code, outcome.reason) == (SENT, None, None)
            assert outcome.native_message_ids == ("om_txt_1",)
            assert [r["nativeMessageId"] for r in outcome.resource_deliveries] == ["om_file_1", "om_file_2"]
        else:
            assert gw.files == [
                ("oc_dm", "a.txt", f"{expected_key}:resource:0"),
                ("oc_dm", "b.txt", f"{expected_key}:resource:1"),
            ]
            assert (outcome.state, outcome.code, outcome.reason) == (
                SENT, ipc_errors.USER_DELIVERY_FAILED, "resource-partial",
            )
            assert outcome.native_message_ids == ("om_txt_1",)
            assert [r["nativeMessageId"] for r in outcome.resource_deliveries] == ["om_file_1"]
        return

    assert gw.calls == []
    if mode == "no-att":
        assert gw.files == []
        assert outcome.state == NOT_SENT
        assert outcome.code == ipc_errors.USER_DELIVERY_FAILED
        assert outcome.native_message_ids == ()
        assert outcome.resource_deliveries == ()
    elif mode == "with-att":
        assert gw.files == [
            ("oc_dm", "a.txt", f"{expected_key}:resource:0"),
            ("oc_dm", "b.txt", f"{expected_key}:resource:1"),
        ]
        assert (outcome.state, outcome.code, outcome.reason) == (SENT, None, None)
        assert outcome.native_message_ids == ("om_file_1",)
        assert [r["nativeMessageId"] for r in outcome.resource_deliveries] == ["om_file_1", "om_file_2"]
    else:
        assert gw.files == [
            ("oc_dm", "a.txt", f"{expected_key}:resource:0"),
            ("oc_dm", "b.txt", f"{expected_key}:resource:1"),
        ]
        assert (outcome.state, outcome.code, outcome.reason) == (
            SENT, ipc_errors.USER_DELIVERY_FAILED, "resource-partial",
        )
        assert outcome.native_message_ids == ("om_file_1",)
        assert [r["nativeMessageId"] for r in outcome.resource_deliveries] == ["om_file_1"]


@pytest.mark.parametrize("attribute", [True, False], ids=["attributed", "unattributed"])
def test_empty_string_attributed_and_fanout_match_baseline(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, attribute: bool
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    edit_gateway(app, routes=FANOUT_ROUTES)
    target = CopyTarget(member="im", is_adapter_member=True, adapter=ADAPTER, route="both")
    [outcome] = push_user_copy(
        app,
        cell_id="cell-fanout",
        targets=(target,),
        text="",
        sender=ALPHA,
        target_key="tk-empty",
        attribute=attribute,
    )
    expected_text = f"转述自 {ALPHA}：\n\n" if attribute else ""
    base_key = "tk-empty:push:cell-fanout:im:both"
    assert outcome.state == SENT
    assert outcome.code is None and outcome.reason is None
    assert len(outcome.native_message_ids) == 2
    assert gateway.calls == [
        (DM, expected_text, f"{base_key}:dm"),
        (GROUP, expected_text, f"{base_key}:group"),
    ]


def test_a_delivered_push_with_files_resolves_the_gateway_once(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = FrontGateway()
    app = make_app(tmp_path, monkeypatch, gateway)
    resolve = app._route_lark_gateway
    resolved: list[object] = []

    def record(config: Any) -> object:
        resolved.append(resolve(config))
        return resolved[-1]

    monkeypatch.setattr(app, "_route_lark_gateway", record)

    pushed = push_to_adapter_route(
        app,
        adapter=FRONT_ADAPTER,
        route="dm",
        text="with a file",
        sender="agent:alice:fd-mac:worker",
        idempotency_key="op-file",
        resources=(RouteResource("report.pdf", "file", "application/pdf", b"%PDF"),),
    )

    assert len(pushed.posts) == 1
    assert [call[2] for call in gateway.calls] == ["op-file"]
    assert gateway.file_calls == [
        ("oc_dm", "report.pdf", b"%PDF", "application/pdf", "op-file:resource:0")
    ]
    assert len(resolved) == 1
