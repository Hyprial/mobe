"""E2E-004 Step 2 (#2308) steps 1-8 run end-to-end against local FakeLark only."""

from __future__ import annotations

import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from tests.integration.e2e.e2e004.test_e2e004_outbound_daemon_owner import load_runner

ROOT = Path(__file__).resolve().parents[4]


def _as_lark_cli_renders(record: dict[str, Any]) -> dict[str, Any]:
    """The shape ``lark-cli im +messages-mget`` returns: rendered content, no JSON body."""

    raw = record.get("content") or record["body"]["content"]
    body = json.loads(raw) if isinstance(raw, str) else raw
    rendered = {
        "text": lambda: body["text"],
        "file": lambda: f'<file key="{body["file_key"]}"/>',
        "image": lambda: f'[Image: {body["image_key"]}]',
    }[record["msg_type"]]()
    return {**{key: value for key, value in record.items() if key != "body"}, "content": rendered}


@pytest.mark.skipif(os.name == "nt", reason="outbound fixture uses a POSIX fake Codex wrapper")
def test_e2e004_route_send_steps_1_to_8_against_fake_lark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e2e_dir = str(ROOT / "contract" / "e2e")
    sys.path.insert(0, e2e_dir)
    try:
        from _fake_lark import FAKE_APP_ID, FAKE_APP_SECRET, FakeLark
        from feishu.scenarios.route_send import run_route_send_steps
    finally:
        sys.path.remove(e2e_dir)

    runner = load_runner()
    executable = Path(sys.executable).with_name("mobe")
    monkeypatch.setenv("MOBE_BIN", str(executable))
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    monkeypatch.setattr(runner, "APP_ID", FAKE_APP_ID)
    monkeypatch.setattr(runner, "injected_app_credentials", lambda: (FAKE_APP_ID, FAKE_APP_SECRET))

    group_chat_id = "oc_fake_group_chat"
    dm_chat_id = "oc_fake_dm_chat"

    with FakeLark() as fake:
        monkeypatch.setenv("MOBE_LARK_BASE_URL", fake.base_url)
        for proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.delenv(proxy_var, raising=False)

        def fake_get_message(message_id: str) -> dict[str, Any]:
            record = fake.state.messages.get(message_id)
            assert record is not None, f"FakeLark has no message {message_id}"
            return _as_lark_cli_renders(record)

        def fake_lark_cli(*args: str, cwd: Path | None = None) -> dict[str, Any]:
            if args[:2] == ("im", "+chat-messages-list"):
                target_chat = args[args.index("--chat-id") + 1]
                page_size = int(args[args.index("--page-size") + 1]) if "--page-size" in args else 50
                offset = int(args[args.index("--page-token") + 1]) if "--page-token" in args else 0
                chat_items = [
                    msg for msg in reversed(list(fake.state.messages.values()))
                    if msg.get("chat_id") == target_chat
                ]
                page = chat_items[offset : offset + page_size]
                next_offset = offset + len(page)
                has_more = next_offset < len(chat_items)
                return {
                    "ok": True,
                    "data": {
                        "items": page,
                        "has_more": has_more,
                        "page_token": str(next_offset) if has_more else "",
                    },
                }
            assert args[:2] == ("im", "+messages-resources-download")
            key = args[args.index("--file-key") + 1]
            kind = args[args.index("--type") + 1]
            output = args[args.index("--output") + 1]
            dest = (cwd or Path.cwd()) / output
            if kind == "file":
                dest.write_bytes(fake.state.files[key]["data"])
            else:
                dest.write_bytes(fake.state.images[key])
            return {"ok": True}

        cleanup_ids: list[str] = []
        with TemporaryDirectory(prefix="e2e004-r2-", dir=runner._flow.short_temp_root()) as temporary:
            root = Path(temporary)
            with ExitStack() as cleanup:
                mobe_bin, worker_env, _version = runner.prepare_outbound_daemon(
                    root, chat_id=dm_chat_id, group_chat_id=group_chat_id, cleanup=cleanup,
                )
                steps = run_route_send_steps(
                    executable=mobe_bin,
                    environment=fake.environment(worker_env),
                    root=root,
                    nonce="fakelark-s2",
                    group_chat_id=group_chat_id,
                    dm_chat_id=dm_chat_id,
                    group_route="py-test",
                    dm_route="e2e-dm",
                    fanout_route="e2e-both",
                    mobe_cli=runner.mobe_cli,
                    get_message=fake_get_message,
                    lark_cli=fake_lark_cli,
                    cleanup_message_ids=cleanup_ids,
                    zero_outbound_window_seconds=0.04,
                    zero_outbound_poll_seconds=0.01,
                    positive_control_timeout_seconds=0.1,
                )

        assert [s["step"] for s in steps] == [0, 1, 2, 3, 4, 5, 6, 7, 8]
        assert all(s["status"] == "PASS" for s in steps)
        step7 = steps[7]
        assert step7["spoofRefused"] == "PAC_PRINCIPAL_UNVERIFIED"
        assert step7["daemonSpoofRefused"] == "SENDER_NOT_AUTHENTICATED"
        assert step7["zeroOutboundPolls"] >= 2
        fake.assert_routes_were_used(
            "POST /open-apis/auth/v3/tenant_access_token/internal",
            "POST /open-apis/im/v1/messages",
            "POST /open-apis/im/v1/files",
            "POST /open-apis/im/v1/images",
        )
        fake.assert_no_unserved_routes()
        fake.assert_every_emitted_url_is_loopback()


def _load_route_send_helpers() -> tuple[Any, Any, Any, Any]:
    e2e_dir = str(ROOT / "contract" / "e2e")
    sys.path.insert(0, e2e_dir)
    try:
        from feishu.evidence import ContractBlocked, ContractFailure
        from feishu.scenarios.route_send import (
            _assert_markers_absent_over_window,
            _wait_for_anchor,
        )
        return ContractBlocked, ContractFailure, _wait_for_anchor, _assert_markers_absent_over_window
    finally:
        sys.path.remove(e2e_dir)


def test_e2e004_zero_outbound_handles_60_other_messages_delayed_leak_and_missing_sender_type() -> None:
    ContractBlocked, ContractFailure, wait_for_anchor, assert_absent = _load_route_send_helpers()
    secret_chat = "oc_secret_group_id_never_log"
    anchor = "ROUTE_STEP7_OK_n1"
    forbidden = (
        "ROUTE_STEP7_SPOOF_n1",
        "ROUTE_STEP7_UNAUTH_n1",
        "ROUTE_STEP8_DENIED_n1",
        "outside-unauth-n1.txt",
    )

    def paginated_cli(messages_desc: list[dict[str, Any]]) -> Any:
        def _cli(*args: str, **_kwargs: Any) -> dict[str, Any]:
            assert args[:2] == ("im", "+chat-messages-list")
            page_size = int(args[args.index("--page-size") + 1])
            offset = int(args[args.index("--page-token") + 1]) if "--page-token" in args else 0
            page = messages_desc[offset : offset + page_size]
            next_offset = offset + len(page)
            has_more = next_offset < len(messages_desc)
            return {
                "ok": True,
                "data": {
                    "items": page,
                    "has_more": has_more,
                    "page_token": str(next_offset) if has_more else "",
                },
            }
        return _cli

    chatter = [
        {"message_id": f"om_other_{i}", "body": {"content": f"someone else {i}"}}
        for i in range(60)
    ]
    chatter.append({"message_id": "om_anchor", "body": {"content": anchor}})
    clock = [0.0]

    def v_sleep(dt: float) -> None:
        clock[0] += dt

    wait_for_anchor(
        paginated_cli(chatter), secret_chat, anchor_marker=anchor,
        timeout_seconds=20.0, poll_seconds=4.0, sleep=v_sleep, monotonic=lambda: clock[0],
    )
    polls = assert_absent(
        paginated_cli(chatter), secret_chat, anchor_marker=anchor,
        forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
        sleep=v_sleep, monotonic=lambda: clock[0],
    )
    assert polls == 6

    clock_delay = [0.0]

    def delayed_leak_cli(*args: str, **_kwargs: Any) -> dict[str, Any]:
        del args
        items: list[dict[str, Any]] = [{"message_id": "om_anchor", "body": {"content": anchor}}]
        if clock_delay[0] >= 8.0:
            items.insert(0, {"message_id": "om_leak", "body": {"content": "ROUTE_STEP8_DENIED_n1"}})
        return {"ok": True, "data": {"items": items, "has_more": False, "page_token": ""}}

    with pytest.raises(ContractFailure, match="ROUTE_STEP8_DENIED_n1"):
        assert_absent(
            delayed_leak_cli, secret_chat, anchor_marker=anchor,
            forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
            sleep=lambda dt: clock_delay.__setitem__(0, clock_delay[0] + dt),
            monotonic=lambda: clock_delay[0],
        )
    assert clock_delay[0] == 8.0

    no_sender_type_items = [
        {"message_id": "om_leak_2", "body": {"content": "outside-unauth-n1.txt"}},
        {"message_id": "om_anchor", "body": {"content": anchor}},
    ]
    clock_nosender = [0.0]
    with pytest.raises(ContractFailure, match="outside-unauth-n1.txt"):
        assert_absent(
            paginated_cli(no_sender_type_items), secret_chat, anchor_marker=anchor,
            forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
            sleep=lambda dt: clock_nosender.__setitem__(0, clock_nosender[0] + dt),
            monotonic=lambda: clock_nosender[0],
        )

    clock_err = [0.0]
    with pytest.raises(ContractBlocked) as raised_err:
        wait_for_anchor(
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError(f"denied {secret_chat}")),
            secret_chat, anchor_marker=anchor, timeout_seconds=20.0, poll_seconds=4.0,
            sleep=lambda dt: clock_err.__setitem__(0, clock_err[0] + dt),
            monotonic=lambda: clock_err[0],
        )
    assert secret_chat not in str(raised_err.value)

    clock_miss = [0.0]
    with pytest.raises(ContractBlocked) as raised_miss:
        wait_for_anchor(
            paginated_cli([{"message_id": "om_other", "body": {"content": "unrelated"}}]),
            secret_chat, anchor_marker=anchor, timeout_seconds=8.0, poll_seconds=4.0,
            sleep=lambda dt: clock_miss.__setitem__(0, clock_miss[0] + dt),
            monotonic=lambda: clock_miss[0],
        )
    assert secret_chat not in str(raised_miss.value)


def test_e2e004_zero_outbound_retries_transient_glitch_and_blocks_if_final_poll_fails() -> None:
    ContractBlocked, _ContractFailure, wait_for_anchor, assert_absent = _load_route_send_helpers()
    secret_chat = "oc_secret_group_id_never_log"
    anchor = "ROUTE_STEP7_OK_n2"
    forbidden = (
        "ROUTE_STEP7_SPOOF_n2",
        "ROUTE_STEP7_UNAUTH_n2",
        "ROUTE_STEP8_DENIED_n2",
        "outside-unauth-n2.txt",
    )
    ok_page = {
        "ok": True,
        "data": {
            "items": [{"message_id": "om_anchor", "body": {"content": anchor}}],
            "has_more": False,
            "page_token": "",
        },
    }

    anchor_calls = [0]
    clock_anchor = [0.0]

    def anchor_glitch_once(*_args: str, **_kwargs: Any) -> dict[str, Any]:
        anchor_calls[0] += 1
        if anchor_calls[0] == 1:
            raise RuntimeError(f"transient timeout on {secret_chat}")
        return ok_page

    wait_for_anchor(
        anchor_glitch_once, secret_chat, anchor_marker=anchor,
        timeout_seconds=20.0, poll_seconds=4.0,
        sleep=lambda dt: clock_anchor.__setitem__(0, clock_anchor[0] + dt),
        monotonic=lambda: clock_anchor[0],
    )
    assert anchor_calls[0] == 2

    glitch_calls = [0]
    clock_glitch = [0.0]

    def window_glitch_once(*_args: str, **_kwargs: Any) -> dict[str, Any]:
        glitch_calls[0] += 1
        if glitch_calls[0] == 2:
            raise RuntimeError(f"transient 502 on {secret_chat}")
        return ok_page

    polls = assert_absent(
        window_glitch_once, secret_chat, anchor_marker=anchor,
        forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
        sleep=lambda dt: clock_glitch.__setitem__(0, clock_glitch[0] + dt),
        monotonic=lambda: clock_glitch[0],
    )
    assert glitch_calls[0] == 6
    assert polls == 5

    clock_final_fail = [0.0]

    def fail_at_end(*_args: str, **_kwargs: Any) -> dict[str, Any]:
        if clock_final_fail[0] >= 20.0:
            raise RuntimeError(f"final read failed on {secret_chat}")
        return ok_page

    with pytest.raises(ContractBlocked) as final_blocked:
        assert_absent(
            fail_at_end, secret_chat, anchor_marker=anchor,
            forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
            sleep=lambda dt: clock_final_fail.__setitem__(0, clock_final_fail[0] + dt),
            monotonic=lambda: clock_final_fail[0],
        )
    assert secret_chat not in str(final_blocked.value)

    clock_only_one = [0.0]

    def only_last_succeeds(*_args: str, **_kwargs: Any) -> dict[str, Any]:
        if clock_only_one[0] < 20.0:
            raise RuntimeError(f"transient error on {secret_chat}")
        return ok_page

    with pytest.raises(ContractBlocked) as one_blocked:
        assert_absent(
            only_last_succeeds, secret_chat, anchor_marker=anchor,
            forbidden_markers=forbidden, window_seconds=20.0, poll_seconds=4.0,
            sleep=lambda dt: clock_only_one.__setitem__(0, clock_only_one[0] + dt),
            monotonic=lambda: clock_only_one[0],
        )
    assert secret_chat not in str(one_blocked.value)


@pytest.mark.parametrize(
    ("message", "shape"),
    [
        ({"msg_type": "text", "content": "secret words"}, "content=str form=plain text length=12 attributed=False"),
        ({"msg_type": "text", "body": {"content": '{"text": "secret words"}'}}, "body.content=str form=json dict"),
        ({"msg_type": "text"}, "content=NoneType"),
        (None, "nothing read back yet"),
    ],
    ids=["rendered", "json-body", "no-content", "not-found"],
)
def test_a_failed_step_names_itself_and_the_read_back_shape_without_real_ids(
    tmp_path: Path, message: dict[str, Any] | None, shape: str
) -> None:
    e2e_dir = str(ROOT / "contract" / "e2e")
    sys.path.insert(0, e2e_dir)
    try:
        from feishu.evidence import ContractFailure
        from feishu.scenarios.route_send import run_route_send_steps
    finally:
        sys.path.remove(e2e_dir)
    (tmp_path / "outbound-workspace").mkdir()

    def read_back(message_id: str) -> dict[str, Any]:
        if message is None:
            raise ContractFailure(f"message {message_id} was not found in oc_secret for user:u.secret")
        return {**message, "chat_id": "oc_secret"}

    with pytest.raises(ContractFailure) as raised:
        run_route_send_steps(
            executable=Path("mobe"),
            environment={"MOBE_WORKER_ACTOR": "agent:secret", "E2E_OUTBOUND_USER_TARGET": "user:u.secret"},
            root=tmp_path, nonce="n1", group_chat_id="oc_secret", dm_chat_id="oc_secret_dm",
            group_route="group", dm_route="dm", fanout_route="both",
            mobe_cli=lambda *_args, **_kwargs: {"ok": True, "posts": [{"nativeMessageId": "om_secret"}]},
            get_message=read_back,
            lark_cli=lambda *_args, **_kwargs: {}, cleanup_message_ids=[],
        )

    detail = str(raised.value)
    assert "stopped at step 0" in detail
    assert shape in detail
    assert "secret" not in detail
