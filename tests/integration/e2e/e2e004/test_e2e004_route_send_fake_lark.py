"""E2E-004 Step 2 (#2308) steps 1-8 run end-to-end against local FakeLark only."""

from __future__ import annotations

import os
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from tests.integration.e2e.e2e004.test_e2e004_outbound_daemon_owner import load_runner

ROOT = Path(__file__).resolve().parents[4]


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
            return record

        def fake_lark_cli(*args: str, cwd: Path | None = None) -> dict[str, Any]:
            if args[:2] == ("im", "+chat-messages-list"):
                target_chat = args[args.index("--chat-id") + 1]
                chat_items = [
                    msg for msg in reversed(list(fake.state.messages.values()))
                    if msg.get("chat_id") == target_chat
                ]
                return {"ok": True, "data": {"items": chat_items}}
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
                )

        assert [s["step"] for s in steps] == [1, 2, 3, 4, 5, 6, 7, 8]
        assert all(s["status"] == "PASS" for s in steps)
        step7 = steps[6]
        assert step7["spoofRefused"] == "PAC_PRINCIPAL_UNVERIFIED"
        assert step7["daemonSpoofRefused"] == "SENDER_NOT_AUTHENTICATED"
        fake.assert_routes_were_used(
            "POST /open-apis/auth/v3/tenant_access_token/internal",
            "POST /open-apis/im/v1/messages",
            "POST /open-apis/im/v1/files",
            "POST /open-apis/im/v1/images",
        )
        fake.assert_no_unserved_routes()
        fake.assert_every_emitted_url_is_loopback()


def test_e2e004_route_send_blocks_when_chat_listing_unavailable_and_hides_chat_id() -> None:
    e2e_dir = str(ROOT / "contract" / "e2e")
    sys.path.insert(0, e2e_dir)
    try:
        from feishu.evidence import ContractBlocked
        from feishu.scenarios.route_send import _snapshot_bot_messages
    finally:
        sys.path.remove(e2e_dir)

    secret_chat = "oc_secret_group_id_never_log"

    def broken_cli(*_args: str, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(f"permission denied for {secret_chat}")

    with pytest.raises(ContractBlocked) as raised:
        _snapshot_bot_messages(broken_cli, secret_chat)
    assert secret_chat not in str(raised.value)

    with pytest.raises(ContractBlocked) as bad_shape:
        _snapshot_bot_messages(lambda *_a, **_k: {"ok": True, "data": {}}, secret_chat)
    assert secret_chat not in str(bad_shape.value)
