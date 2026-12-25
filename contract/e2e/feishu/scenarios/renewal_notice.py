# The real CLI owns renewal state and posts through the test daemon. Only the
# OAuth status and device-flow responses are stubbed. The user-side chat reads
# retain the runner's real lark-cli environment and established history anchor.
"""E2E-004 A17: verify renewal and cooldown with named file sends disabled."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import lark_oapi as lark
from lark_oapi.api.im.v1 import DeleteMessageRequest

from _daemon_runner import E2E_TEST_OWNER, paired_user_id
from feishu.evidence import ContractBlocked, ContractFailure
from feishu.scenarios.route_send import _collect_ids, _list_group_messages_until_anchor, _message_text
from feishu.settings import EVENT_TIMEOUT_SECONDS, POLL_SECONDS, TEST_ROUTE_NAME
from feishu.transports.outbound import mobe_cli
from mobe.core.edge.adapters.platform.lark.contracts.endpoint import lark_base_url
from mobe.kernel import canonical_user_uri

ASSERTION = "A17-renewal-notice-switch-off"
SUMMARY = "file_send=refused probe_posts=0 status=awaiting_user notified=true cooldown_notified=false notice_posts=1 content_verified=true"
_NOTICE = "[mobe] lark-cli 用户凭据需要重新授权"
_REFUSAL = "sending to a named route is turned off"


def _write_lark_stub(path: Path, marker: str, url: str, device_code: str) -> None:
    status = {"appId": marker, "identities": {"user": {"status": "expired", "tokenStatus": "expired"}}}
    login = {"verification_url": url, "device_code": device_code, "expire_in": 7200}
    path.write_text(
        "#!/bin/sh\n"
        'case "$#:$*" in\n'
        f"  '4:auth status --json --verify') printf '%s\\n' {shlex.quote(json.dumps(status))} ;;\n"
        f"  '6:auth login --no-wait --json --domain all') printf '%s\\n' {shlex.quote(json.dumps(login))} ;;\n"
        "  *) exit 2 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(0o700)


def _probe_file_send(
    executable: Path, environment: Mapping[str, str], attachment: Path, marker: str,
    cleanup_message_ids: list[str],
) -> None:
    try:
        completed = subprocess.run(
            [str(executable), "message", "send", "--from", canonical_user_uri(E2E_TEST_OWNER),
             "--route", TEST_ROUTE_NAME, "--file", str(attachment), "--json", marker],
            env=environment, capture_output=True, text=True, check=False, timeout=60,
        )
        result = json.loads(completed.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ContractFailure("named file send probe did not return a usable result") from None
    if isinstance(result, dict):
        _collect_ids(result, cleanup_message_ids)
        details = result.get("data")
        if isinstance(details, dict):
            _collect_ids(details, cleanup_message_ids)
        error = result.get("error")
        if (completed.returncode and result.get("ok") is False
            and isinstance(error, str) and error.startswith(_REFUSAL)):
            return
    raise ContractFailure("named file send was not refused by the route switch")


def _check(executable: Path, environment: Mapping[str, str], *, first: bool) -> None:
    stage = "initial" if first else "cooldown"
    try:
        result = mobe_cli(
            executable, environment, "adapter", "user-auth", "check",
            "--notify-route", TEST_ROUTE_NAME, "--json", private_output=True,
        )
    except (ContractFailure, OSError, ValueError, subprocess.TimeoutExpired):
        raise ContractFailure(f"{stage} user-auth check failed") from None
    if result.get("status") != "awaiting_user" or result.get("notified") is not first:
        raise ContractFailure(f"{stage} user-auth check returned an unexpected status or notification result")


def _observe_group(
    scan: Callable[[], tuple[set[str], bool, bool]], *, stage: str,
    expected: set[str] | None, timeout_seconds: float, poll_seconds: float,
) -> set[str]:
    """Require a readable last poll and two successful polls for a full window."""

    deadline = time.monotonic() + timeout_seconds
    successful_polls = 0
    notices: set[str] = set()
    while True:
        try:
            notices, probe_seen, covered = scan()
        except ContractBlocked:
            covered = False
        else:
            if expected is None:
                if probe_seen or len(notices) > 1:
                    raise ContractFailure("unexpected posts appeared during renewal")
                if covered and notices:
                    return notices
            elif not expected:
                if probe_seen:
                    raise ContractFailure("refused file send appeared in the test group")
            elif probe_seen or notices - expected or (covered and notices != expected):
                raise ContractFailure("test group did not retain exactly one renewal notice during cooldown")
            successful_polls += int(covered)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if not covered:
                raise ContractBlocked(f"final group history poll failed during {stage}")
            if expected is None:
                raise ContractFailure("renewal notice was not visible in the test group")
            if successful_polls < 2:
                raise ContractBlocked(f"fewer than two successful group history polls during {stage}")
            return notices
        time.sleep(min(poll_seconds, remaining))


def run_renewal_notice(
    *, root: Path, nonce: str, group_chat_id: str,
    prepare_outbound_daemon: Callable[..., Any], get_message: Callable[[str], Mapping[str, Any]],
    lark_cli: Callable[..., Any], cleanup_message_ids: list[str],
    timeout_seconds: float = EVENT_TIMEOUT_SECONDS, window_seconds: float = 8.0,
    poll_seconds: float = POLL_SECONDS,
) -> tuple[str, ...]:
    """Run the switch-off probe and verify one notification in the approved group."""

    marker = f"e2e004-renewal-{nonce}"
    url = f"https://example.invalid/{marker}"
    device_code = f"e2e004-device-{nonce}"
    probe = f"CONTRACT_LARK_RENEWAL_REFUSED_{nonce}"
    sender = canonical_user_uri(f"u.{paired_user_id(E2E_TEST_OWNER)}")
    anchor = f"ROUTE_STEP7_OK_{nonce}"
    scenario_root = root / "r"
    scenario_root.mkdir(mode=0o700)
    stub = scenario_root / "lark-cli"
    _write_lark_stub(stub, marker, url, device_code)
    attachment = scenario_root / f"{probe}.txt"
    attachment.write_text(probe, encoding="utf-8")

    def scan() -> tuple[set[str], bool, bool]:
        messages, covered = _list_group_messages_until_anchor(lark_cli, group_chat_id, anchor_marker=anchor)
        notices: set[str] = set()
        probe_seen = False
        missing_id = False
        for message in messages:
            serialized = json.dumps(message, ensure_ascii=False)
            is_notice = marker in serialized
            is_probe = probe in serialized
            if not (is_notice or is_probe):
                continue
            probe_seen |= is_probe
            message_id = message.get("message_id")
            if not isinstance(message_id, str) or not message_id:
                missing_id = True
                continue
            if message_id not in cleanup_message_ids:
                cleanup_message_ids.append(message_id)
            if is_notice:
                notices.add(message_id)
        if missing_id:
            raise ContractFailure("marked group message has no native message id")
        return notices, probe_seen, covered

    with ExitStack() as cleanup:
        try:
            executable, environment, _ = prepare_outbound_daemon(
                scenario_root, chat_id=group_chat_id, cleanup=cleanup, renewal_lark_cli=stub,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise ContractFailure("could not start the isolated renewal daemon") from None
        try:
            _probe_file_send(executable, environment, attachment, probe, cleanup_message_ids)
            _observe_group(scan, stage="file refusal", expected=set(),
                           timeout_seconds=window_seconds, poll_seconds=poll_seconds)

            _check(executable, environment, first=True)
            (message_id,) = _observe_group(
                scan, stage="notification readback", expected=None,
                timeout_seconds=timeout_seconds, poll_seconds=poll_seconds,
            )
            try:
                message = get_message(message_id)
                text = _message_text(message)
            except Exception:  # noqa: BLE001
                raise ContractFailure("renewal notice could not be read back") from None
            if (message.get("msg_type") != "text" or message.get("chat_id") != group_chat_id
                or text is None or not text.startswith(f"转述自 {sender}：")
                or _NOTICE not in text or url not in text.splitlines()
                or device_code in text or "device_code" in text.casefold()):
                raise ContractFailure("renewal notice readback did not match its type, chat, attribution, or content")

            _check(executable, environment, first=False)
            _observe_group(scan, stage="cooldown", expected={message_id},
                           timeout_seconds=window_seconds, poll_seconds=poll_seconds)
        except (ContractBlocked, ContractFailure):
            try:
                _, _, covered = scan()
            except (ContractBlocked, ContractFailure):
                covered = False
            if not covered:
                print("CLEANUP WARN E2E-004 renewal group scan incomplete", file=sys.stderr)
            raise

    return url, device_code, sender, marker


def recall_renewal_messages(app_id: str, app_secret: str, message_ids: list[str]) -> None:
    """Recall only the posts collected by A17 using the test App's own identity."""

    if not message_ids:
        return
    try:
        client = (lark.Client.builder().app_id(app_id).app_secret(app_secret)
                  .domain(lark_base_url()).timeout(10).build())
    except Exception:  # noqa: BLE001
        print("CLEANUP WARN E2E-004 could not initialize renewal recall", file=sys.stderr)
        return
    for position, message_id in enumerate(dict.fromkeys(message_ids), start=1):
        try:
            request = DeleteMessageRequest.builder().message_id(message_id).build()
            if client.im.v1.message.delete(request).success():
                continue
        except Exception:  # noqa: BLE001
            pass
        print(f"CLEANUP WARN E2E-004 renewal recall failed for message {position}", file=sys.stderr)
