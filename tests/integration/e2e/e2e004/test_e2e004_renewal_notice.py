"""Exercise A17 with the real daemon and mobe CLI posting to local FakeLark."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest

from tests.integration.e2e.e2e004.test_e2e004_outbound_daemon_owner import load_runner
from tests.integration.e2e.e2e004.test_e2e004_route_send_fake_lark import _as_lark_cli_renders

ROOT = Path(__file__).resolve().parents[4]
GROUP = "oc_renewal_fixture_group"
NONCE = "renewal-fixture"
ANCHOR = f"ROUTE_STEP7_OK_{NONCE}"


@pytest.mark.skipif(os.name == "nt", reason="the local renewal stub uses a POSIX wrapper")
@pytest.mark.parametrize(
    "case",
    ["ok", "switch-on", "missing", "unsafe-error", "bad-readback", "transient",
     "blocked-probe", "blocked-notice", "blocked-cooldown", "single-probe"],
)
def test_e2e004_renewal_notice_against_fake_lark(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    e2e_dir = str(ROOT / "contract" / "e2e")
    sys.path.insert(0, e2e_dir)
    try:
        from _fake_lark import FAKE_APP_ID, FAKE_APP_SECRET, FakeLark
    finally:
        sys.path.remove(e2e_dir)
    runner = load_runner()
    from feishu.scenarios import renewal_notice

    now = 0.0
    stage = "probe"
    polls = {name: 0 for name in ("probe", "notice", "cooldown")}
    original_check = renewal_notice._check

    def advance(seconds: float) -> None:
        nonlocal now
        now += seconds

    def check(*args: Any, first: bool) -> None:
        nonlocal stage
        original_check(*args, first=first)
        stage = "notice" if first else "cooldown"

    monkeypatch.setattr(renewal_notice, "time", SimpleNamespace(monotonic=lambda: now, sleep=advance))
    monkeypatch.setattr(renewal_notice, "_check", check)

    monkeypatch.setenv("MOBE_BIN", str(Path(sys.executable).with_name("mobe")))
    monkeypatch.setenv("MOBE_ROUTE_SEND", "1")
    monkeypatch.setattr(runner, "APP_ID", FAKE_APP_ID)
    monkeypatch.setattr(runner, "injected_app_credentials", lambda: (FAKE_APP_ID, FAKE_APP_SECRET))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)

    mobe_cli = runner.mobe_cli
    init_states: list[Path] = []

    def cli(executable: Path, environment: dict[str, str], *args: str, **kwargs: Any) -> Any:
        if args[0] == "init":
            assert "MOBE_ROUTE_SEND" not in environment
            assert Path(environment["HOME"]).resolve() != Path.home().resolve()
            assert Path(environment["HARNESS_STATE_DIR"]) == Path(environment["HOME"]) / ".mobe/state"
            init_states.append(Path(environment["HARNESS_STATE_DIR"]))
            if case == "switch-on":
                environment = {**environment, "MOBE_ROUTE_SEND": "1"}
        return mobe_cli(executable, environment, *args, **kwargs)

    monkeypatch.setattr(runner, "mobe_cli", cli)
    errors: list[str] = []
    cleanup_ids: list[str] = []
    with FakeLark() as fake, TemporaryDirectory(prefix="a17-", dir=runner._flow.short_temp_root()) as temporary:
        monkeypatch.setenv("MOBE_LARK_BASE_URL", fake.base_url)
        anchor = {"message_id": "om_anchor", "chat_id": GROUP, "msg_type": "text", "content": ANCHOR}

        def fake_lark_cli(*args: str) -> dict[str, Any]:
            assert args[:2] == ("im", "+chat-messages-list")
            if args[args.index("--chat-id") + 1] != GROUP:
                pytest.fail("readback targeted the wrong group", pytrace=False)
            polls[stage] += 1
            poll = polls[stage]
            if (case == "transient" and poll == 2
                or case == f"blocked-{stage}" and (stage == "notice" or poll >= 3)
                or case == "single-probe" and stage == "probe" and poll < 5):
                raise RuntimeError("fixture group history unavailable")
            visible = [msg for msg in reversed(list(fake.state.messages.values())) if msg["chat_id"] == GROUP]
            if case == "missing" or (case == "transient" and stage == "notice" and poll == 1):
                visible = []
            return {"ok": True, "data": {"items": [*visible, anchor], "has_more": False}}

        def fake_get_message(message_id: str) -> dict[str, Any]:
            message = _as_lark_cli_renders(fake.state.messages[message_id])
            if case == "bad-readback":
                message["msg_type"] = "file"
            return message

        def run_scenario() -> tuple[str, ...]:
            return renewal_notice.run_renewal_notice(
                root=Path(temporary), nonce=NONCE, group_chat_id=GROUP,
                prepare_outbound_daemon=runner.prepare_outbound_daemon,
                get_message=fake_get_message, lark_cli=fake_lark_cli, cleanup_message_ids=cleanup_ids,
                timeout_seconds=8.0, window_seconds=4.0, poll_seconds=1.0,
            )

        if case == "unsafe-error":
            original = runner.prepare_outbound_daemon

            def invalid_check(*args: Any, **kwargs: Any) -> Any:
                executable, environment, version = original(*args, **kwargs)
                sensitive = f"https://example.invalid/e2e004-renewal-{NONCE} e2e004-device-{NONCE} {GROUP} ou_fake_bot"
                stub = Path(environment["MOBE_LARK_CLI"])
                stub.write_text(f"#!/bin/sh\nprintf '%s\\n' '{sensitive}' >&2\nexit 1\n")
                return executable, environment, version

            monkeypatch.setattr(runner, "prepare_outbound_daemon", invalid_check)

        expected = {
            "switch-on": "named file send was not refused by the route switch",
            "missing": "renewal notice was not visible",
            "unsafe-error": "initial user-auth check failed",
            "bad-readback": "renewal notice readback did not match",
        }
        blocked = {
            "blocked-probe": ("final group history poll failed during file refusal", 4.0, 6),
            "blocked-notice": ("final group history poll failed during notification readback", 12.0, 10),
            "blocked-cooldown": ("final group history poll failed during cooldown", 8.0, 6),
            "single-probe": ("fewer than two successful group history polls during file refusal", 4.0, 6),
        }
        if case in {"ok", "transient"}:
            run_scenario()
            if case == "transient":
                assert polls == {"probe": 5, "notice": 3, "cooldown": 5}
        elif case in blocked:
            reason, deadline, expected_polls = blocked[case]
            with pytest.raises(runner.ContractBlocked, match=reason) as caught:
                run_scenario()
            errors.append(str(caught.value))
            assert now == deadline
            assert polls[stage] == expected_polls
        else:
            with pytest.raises(runner.ContractFailure, match=expected[case]) as caught:
                run_scenario()
            errors.append(str(caught.value))

        if case in {"ok", "missing", "bad-readback", "transient", "blocked-notice", "blocked-cooldown"}:
            post_count = len(fake.state.sent)
            assert post_count == 1
            fake.assert_routes_were_used("POST /open-apis/im/v1/messages")
        if case in {"ok", "bad-readback", "transient", "blocked-cooldown"}:
            assert len(cleanup_ids) == 1
        if case == "switch-on":
            fake.assert_routes_were_used("POST /open-apis/im/v1/files", "POST /open-apis/im/v1/messages")
            assert len(cleanup_ids) == 2
        if case in {"missing", "unsafe-error", "blocked-probe", "blocked-notice", "single-probe"}:
            assert not cleanup_ids
        if cleanup_ids:
            renewal_notice.recall_renewal_messages(FAKE_APP_ID, FAKE_APP_SECRET, cleanup_ids)
            remaining = len(fake.state.messages)
            assert remaining == 0
        fake.assert_no_unserved_routes()
        fake.assert_every_emitted_url_is_loopback()
        assert init_states and not (init_states[0] / "daemon.sock").exists()

    captured = capsys.readouterr()
    runner.assert_sanitized_evidence(
        captured.out + captured.err + "\n".join(errors),
        forbidden_values=("https://example.invalid/", "device_code", f"e2e004-device-{NONCE}", GROUP, "ou_fake_bot"),
    )
