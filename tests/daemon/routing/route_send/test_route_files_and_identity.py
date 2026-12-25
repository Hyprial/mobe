"""Step 2 (#2308): ``adapter.routes.send`` files, identity, partial outcomes, and reserve_crash."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from mobe.cli.commands.message.send import _render_route_send
from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import boot
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
)
from tests.support.golden.app import ADAPTER, ALPHA, BETA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, fail_chats, install_cell, push_cell

DM = "oc_dm_chat"
GROUP = "oc_group_chat"
FANOUT_ROUTES = [
    {"name": "dm", "type": "direct", "nativeId": DM},
    {"name": "group", "type": "direct", "nativeId": GROUP},
    {"name": "both", "type": "fanout", "members": ["dm", "group"]},
]


def _work(booted: Any) -> Path:
    directory = Path(os.path.realpath(booted.daemon.root)) / "work"
    directory.mkdir(exist_ok=True)
    return directory


def _file_spec(work: Path, name: str = "report.txt", data: bytes = b"report-body\n") -> dict[str, str]:
    path = work / name
    path.write_bytes(data)
    return {"path": str(path), "kind": "file", "mediaType": "text/plain"}


def _image_spec(work: Path, name: str = "chart.png", data: bytes = b"\x89PNG\r\n\x1a\nchart") -> dict[str, str]:
    path = work / name
    path.write_bytes(data)
    return {"path": str(path), "kind": "image", "mediaType": "image/png"}


def _add_second_adapter(app: Any, *, name: str = "second-lark", chat_id: str = "oc_second") -> None:
    path = app.mobe_home / "channels.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["gateways"].append({
        "provider": "lark",
        "name": name,
        "appId": "cli_second",
        "credentialRef": f"lark-{name}",
        "routes": [{"name": "group", "type": "direct", "nativeId": chat_id}],
    })
    path.write_text(json.dumps(config), encoding="utf-8")
    (app.mobe_home / "secrets" / f"lark-{name}.json").write_text(
        json.dumps({"appSecret": "isolated-second-secret"}), encoding="utf-8",
    )


def test_route_list_only_adds_bound_agent_audience() -> None:
    list_spec = METHOD_REGISTRY.get("adapter.routes.list")
    send_spec = METHOD_REGISTRY.get("adapter.routes.send")
    assert list_spec is not None and send_spec is not None
    assert set(list_spec.spec.audience) == {"local-operator", "bound-agent"}
    assert set(send_spec.spec.audience) == {"local-operator", "bound-agent"}
    for restricted in ("adapter.routes.candidates", "adapter.routes.add", "adapter.routes.remove"):
        entry = METHOD_REGISTRY.get(restricted)
        assert entry is not None
        assert entry.spec.audience == ("local-operator",)


def test_route_files_file_only_sends_attribution_header_then_file(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    work = _work(booted)
    resource = _file_spec(work, "季度报告.pdf", b"%PDF-1.4\n")

    result = app.handle(
        "adapter.routes.send",
        {**session(ALPHA), "route": "group", "resourcePaths": [resource]},
        _trusted_message_origin="ipc",
    )

    assert result["ok"] is True
    assert (result["adapter"], result["route"]) == (ADAPTER, "group")
    assert len(result["posts"]) == 1
    assert gateway.order == [f"text:{GROUP}", f"file:{GROUP}"]
    assert gateway.calls[0][0] == GROUP
    assert gateway.calls[0][1] == f"转述自 {ALPHA}"
    text_key = gateway.calls[0][2]
    assert gateway.files[0] == (GROUP, "季度报告.pdf", b"%PDF-1.4\n", "text/plain", f"{text_key}:resource:0")
    assert len(result["items"]) == 2
    assert result["items"][0]["kind"] == "text"
    assert result["items"][0]["state"] == "confirmed"
    assert result["items"][0]["nativeMessageId"] == result["posts"][0]["nativeMessageId"]
    assert result["items"][1]["kind"] == "file"
    assert result["items"][1]["index"] == 0
    assert result["items"][1]["state"] == "confirmed"
    assert result["items"][1]["fileName"] == "季度报告.pdf"


def test_route_files_empty_content_refused_with_zero_outbound(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway

    for payload in (
        {**session(ALPHA), "route": "group"},
        {**session(ALPHA), "route": "group", "message": "   "},
        {**session(ALPHA), "route": "group", "resourcePaths": []},
    ):
        with pytest.raises(DaemonRequestError) as raised:
            app.handle("adapter.routes.send", payload, _trusted_message_origin="ipc")
        assert raised.value.code == ipc_errors.INVALID_ARGUMENT

    assert gateway.calls == [] and gateway.files == [] and gateway.images == []


def test_route_files_mixed_order_and_fanout_single_gateway(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    edit_gateway(app, routes=FANOUT_ROUTES)
    work = _work(booted)
    resources = [_file_spec(work, "a.txt", b"aaa"), _image_spec(work, "b.png", b"bbb")]

    resolve_orig = app._route_lark_gateway
    resolved_count = 0

    def counting_resolve(config: Any) -> Any:
        nonlocal resolved_count
        resolved_count += 1
        return resolve_orig(config)

    monkeypatch.setattr(app, "_route_lark_gateway", counting_resolve)

    result = app.handle(
        "adapter.routes.send",
        {**session(ALPHA), "route": "both", "message": "summary text", "resourcePaths": resources},
        _trusted_message_origin="ipc",
    )

    assert result["ok"] is True
    assert resolved_count == 1
    assert [post["chatId"] for post in result["posts"]] == [DM, GROUP]
    assert gateway.order == [
        f"text:{DM}", f"file:{DM}", f"image:{DM}",
        f"text:{GROUP}", f"file:{GROUP}", f"image:{GROUP}",
    ]
    dm_key, group_key = gateway.calls[0][2], gateway.calls[1][2]
    assert dm_key.endswith(":dm") and group_key.endswith(":group")
    assert gateway.files[0][4] == f"{dm_key}:resource:0"
    assert gateway.images[0][4] == f"{dm_key}:resource:1"
    assert gateway.files[1][4] == f"{group_key}:resource:0"
    assert gateway.images[1][4] == f"{group_key}:resource:1"
    assert [(item["route"], item["chatId"], item["kind"], item.get("index"), item["state"]) for item in result["items"]] == [
        ("dm", DM, "text", None, "confirmed"),
        ("dm", DM, "file", 0, "confirmed"),
        ("dm", DM, "image", 1, "confirmed"),
        ("group", GROUP, "text", None, "confirmed"),
        ("group", GROUP, "file", 0, "confirmed"),
        ("group", GROUP, "image", 1, "confirmed"),
    ]


@pytest.mark.parametrize("fail_stage", ["text", "file", "image"])
def test_route_files_partial_results_for_each_item_failure(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, fail_stage: str
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    work = _work(booted)
    resources = [_file_spec(work, "doc.txt", b"doc"), _image_spec(work, "pic.png", b"pic")]

    if fail_stage == "text":
        fail_chats(gateway, monkeypatch, {GROUP: LarkApiError("send message", 230002, "not in chat")})
    elif fail_stage == "file":
        def fail_file(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise LarkApiError("upload file", 230002, "file refused")

        monkeypatch.setattr(gateway, "send_chat_file", fail_file)
    else:
        def fail_image(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise TimeoutError("image response lost")

        monkeypatch.setattr(gateway, "send_chat_image", fail_image)

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "adapter.routes.send",
            {**session(ALPHA), "route": "group", "message": "hello", "resourcePaths": resources},
            _trusted_message_origin="ipc",
        )

    expected_code = ipc_errors.SUBMIT_OUTCOME_UNKNOWN if fail_stage == "image" else ipc_errors.USER_DELIVERY_FAILED
    assert raised.value.code == expected_code
    data = raised.value.data
    assert isinstance(data, dict)
    items = [(row["kind"], row.get("index"), row["state"]) for row in data["items"]]
    if fail_stage == "text":
        assert data["partial"] is False
        assert items == [("text", None, "not-sent"), ("file", 0, "unattempted"), ("image", 1, "unattempted")]
        assert gateway.files == [] and gateway.images == []
    elif fail_stage == "file":
        assert data["partial"] is True
        assert items == [("text", None, "confirmed"), ("file", 0, "not-sent"), ("image", 1, "unattempted")]
        assert gateway.images == []
    else:
        assert data["partial"] is True
        assert items == [("text", None, "confirmed"), ("file", 0, "confirmed"), ("image", 1, "unknown")]


def test_route_files_fanout_partial_marks_subsequent_chat_unattempted(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    edit_gateway(app, routes=FANOUT_ROUTES)
    work = _work(booted)
    resource = _file_spec(work, "plan.txt", b"plan")

    send_file_orig = gateway.send_chat_file

    def fail_dm_file(chat_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if chat_id == DM:
            raise LarkApiError("upload file", 230002, "dm file refused")
        return send_file_orig(chat_id, *args, **kwargs)

    monkeypatch.setattr(gateway, "send_chat_file", fail_dm_file)

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "adapter.routes.send",
            {**session(ALPHA), "route": "both", "message": "plan", "resourcePaths": [resource]},
            _trusted_message_origin="ipc",
        )

    assert raised.value.code == ipc_errors.USER_DELIVERY_FAILED
    data = raised.value.data
    assert isinstance(data, dict) and data["partial"] is True
    assert data["route"] == "both"
    assert [(row["route"], row["chatId"], row["kind"], row["state"]) for row in data["items"]] == [
        ("dm", DM, "text", "confirmed"),
        ("dm", DM, "file", "not-sent"),
        ("group", GROUP, "text", "unattempted"),
        ("group", GROUP, "file", "unattempted"),
    ]
    assert [line.split("  ")[:4] for line in _render_route_send(data).splitlines()] == [
        ["confirmed", "dm", DM, "text"],
        ["not-sent", "dm", DM, "file[0]"],
        ["unattempted", "group", GROUP, "text"],
        ["unattempted", "group", GROUP, "file[0]"],
    ]
    assert [chat for chat, _, _ in gateway.calls] == [DM]


def test_route_files_port_exception_after_partial_send_marks_all_chat_items_unknown(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    edit_gateway(app, routes=FANOUT_ROUTES)
    work = _work(booted)
    resources = [_file_spec(work, "a.txt", b"aaa"), _image_spec(work, "b.png", b"bbb")]
    accepted: list[tuple[str, str | None, int]] = []

    class _CrashingPlatform:
        def send(self, request: Any) -> Any:
            accepted.append((request.target.native_id, request.text, len(request.attachments)))
            raise RuntimeError("crashed after posting text and first attachment")

    monkeypatch.setattr(app, "_platform_messaging", lambda _config: _CrashingPlatform())

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "adapter.routes.send",
            {**session(ALPHA), "route": "both", "message": "hello", "resourcePaths": resources},
            _trusted_message_origin="ipc",
        )

    assert raised.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    data = raised.value.data
    assert isinstance(data, dict)
    dm_rows = [row for row in data["items"] if row["chatId"] == DM]
    group_rows = [row for row in data["items"] if row["chatId"] == GROUP]
    assert len(dm_rows) == 3
    assert all(row["state"] == "unknown" and row["reason"] == "outcome-unknown" for row in dm_rows)
    assert all(row["state"] not in ("unattempted", "not-sent") for row in dm_rows)
    assert [(row["kind"], row.get("index"), row["state"]) for row in group_rows] == [
        ("text", None, "unattempted"),
        ("file", 0, "unattempted"),
        ("image", 1, "unattempted"),
    ]
    assert len(accepted) == 1 and accepted[0][0] == DM


def test_route_identity_rejects_impersonation_non_operator_legacy_and_unauth_file(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    alpha_session = session(ALPHA)["sessionRef"]
    outside_file = tmp_path / "secret-outside.txt"
    outside_file.write_text("top secret", encoding="utf-8")

    cases = [
        ({"from": BETA, "sessionRef": alpha_session, "route": "group", "message": "spoof"}, ipc_errors.STALE_SESSION, "ipc"),
        ({"from": ALPHA, "route": "group", "message": "no-session"}, ipc_errors.SENDER_NOT_AUTHENTICATED, "ipc"),
        ({"from": ALPHA, "route": "group", "message": "no-session-inproc"}, ipc_errors.SENDER_NOT_AUTHENTICATED, None),
        ({"from": "user:someone-else", "route": "group", "message": "other-user"}, ipc_errors.SENDER_NOT_AUTHENTICATED, "ipc"),
        ({"from": "lark-adapter", "route": "group", "message": "adapter-id"}, ipc_errors.SENDER_NOT_AUTHENTICATED, "ipc"),
        ({"route": "group", "message": "legacy-sender", "sender": ALPHA}, ipc_errors.INVALID_ARGUMENT, "ipc"),
        ({"from": OWNER_USER, "onBehalfOf": "agent:other:elsewhere:ghost", "route": "group", "message": "remote-agent"}, ipc_errors.SENDER_UNRESOLVED, "ipc"),
        (
            {
                **session(ALPHA),
                "route": "group",
                "message": "should not send text either",
                "resourcePaths": [{"path": str(outside_file), "kind": "file", "mediaType": "text/plain"}],
            },
            ipc_errors.ATTACHMENT_PATH_REFUSED,
            "ipc",
        ),
    ]

    for payload, expected_code, origin in cases:
        with pytest.raises(DaemonRequestError) as raised:
            app.handle("adapter.routes.send", payload, _trusted_message_origin=origin)
        assert raised.value.code == expected_code, (payload, raised.value.code)

    assert gateway.calls == [] and gateway.files == [] and gateway.images == []


def test_route_identity_operator_on_behalf_and_explicit_adapter_disambiguation(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    _add_second_adapter(app)

    result = app.handle(
        "adapter.routes.send",
        {"from": OWNER_USER, "onBehalfOf": ALPHA, "route": "group", "adapter": ADAPTER, "message": "via operator"},
        _trusted_message_origin="ipc",
    )

    assert result["ok"] is True
    assert (result["adapter"], result["route"]) == (ADAPTER, "group")
    assert "items" not in result
    assert gateway.calls[-1][:2] == (GROUP, f"转述自 {ALPHA}：\n\nvia operator")

    with pytest.raises(DaemonRequestError) as missing_adapter:
        app.handle(
            "adapter.routes.send",
            {"from": OWNER_USER, "route": "group", "adapter": "no-such-adapter", "message": "x"},
            _trusted_message_origin="ipc",
        )
    assert missing_adapter.value.code == ipc_errors.ADAPTER_NOT_FOUND


def test_reserve_crash_same_key_never_reposts_and_interoperates_with_old_records(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    gateway = booted.daemon.gateway
    edit_gateway(app, routes=FANOUT_ROUTES, defaultRoute="dm")
    agent = app.agents.require("alpha")
    install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    work = _work(booted)
    resource = _file_spec(work, "proof.txt", b"proof-bytes")
    params = {
        **session(ALPHA),
        "to": [BOUND_TARGET],
        "summary": "reserve crash",
        "message": "body reserve",
        "conversationId": "conv-rc",
        "idempotencyKey": "key-rc-1",
        "resourcePaths": [resource],
    }

    with monkeypatch.context() as fault:
        def crash_on_settle(*_args: Any) -> Any:
            raise OSError("crash before settle")

        fault.setattr(app._user_push_attempts, "settle", crash_on_settle)
        first = app.handle("message.send", params)

    del app._user_push_attempts
    replay = app.handle("message.send", params)

    assert replay["deliveries"] == first["deliveries"]
    assert first["deliveries"][0]["pushCode"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert gateway.order == [f"text:{DM}", f"file:{DM}"]

    ok_params = {**params, "idempotencyKey": "key-rc-2"}
    ok_first = app.handle("message.send", ok_params)
    del app._user_push_attempts
    ok_replay = app.handle("message.send", ok_params)
    assert ok_replay["deliveries"] == ok_first["deliveries"]
    assert set(ok_first["deliveries"][0].keys()) <= {
        "target", "messageId", "conversationId", "accepted", "queued",
        "pushed", "via", "resourceDeliveries", "openRequestsFrom",
    }
    assert "items" not in ok_first["deliveries"][0]


@pytest.mark.parametrize("value", [None, "", "0"])
def test_route_send_is_off_by_default_except_operator_text_on_behalf_of_an_agent(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("MOBE_ROUTE_SEND")
    else:
        monkeypatch.setenv("MOBE_ROUTE_SEND", value)
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    notice = {"from": OWNER_USER, "onBehalfOf": ALPHA, "route": "group", "message": "notice"}
    resource = _file_spec(_work(booted), "a.txt", b"aaa")

    for payload in (
        {**session(ALPHA), "route": "group", "message": "hello"},
        {"from": OWNER_USER, "route": "group", "message": "hello"},
        {**notice, "adapter": ADAPTER},
        {**notice, "resourcePaths": [resource]},
    ):
        with pytest.raises(DaemonRequestError) as raised:
            app.handle("adapter.routes.send", payload, _trusted_message_origin="ipc")
        assert raised.value.code == ipc_errors.ADAPTER_OPERATION_FAILED
        assert raised.value.data["kind"] == "unsupported"
        assert raised.value.data["retryable"] is False
    assert gateway.calls == [] and gateway.files == [] and gateway.images == []

    assert app.handle("adapter.routes.send", notice, _trusted_message_origin="ipc")["ok"] is True
    assert [(chat, text) for chat, text, _ in gateway.calls] == [(GROUP, f"转述自 {ALPHA}：\n\nnotice")]
