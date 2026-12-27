"""E2E-004 Step 2 (#2308): ``mobe message send --route`` steps 1-8 verification."""

from __future__ import annotations

import hashlib
import json
import re
import struct
import subprocess
import time
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from feishu.content import _lark_message_content
from feishu.evidence import ContractBlocked, ContractFailure

PATTERN_WIDTH = 16
PATTERN_HEIGHT = 16
_REAL_ID = re.compile(r"\b(?:(?:om|oc|ou|on|cli|img|file)_|user:|u\.)[0-9A-Za-z_.-]+")


def make_pattern_png(width: int = PATTERN_WIDTH, height: int = PATTERN_HEIGHT) -> bytes:
    """Deterministic recognizable 16x16 four-quadrant colored PNG (stdlib only)."""

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            if y < height // 2 and x < width // 2:
                rows.extend((220, 40, 40, 255))
            elif y < height // 2:
                rows.extend((40, 180, 75, 255))
            elif x < width // 2:
                rows.extend((40, 100, 220, 255))
            else:
                rows.extend((240, 200, 30, 255))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ContractFailure("downloaded image is not a valid PNG")
    return struct.unpack(">II", data[16:24])


def _run_expect_failure(
    executable: Path, environment: Mapping[str, str], *arguments: str, timeout: float = 60.0
) -> dict[str, Any]:
    completed = subprocess.run(
        [str(executable), *arguments],
        env=dict(environment),
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if completed.returncode == 0:
        raise ContractFailure(f"expected mobe {' '.join(arguments[:2])} to fail, but it succeeded")
    try:
        parsed = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "returncode": completed.returncode, "stderr": completed.stderr[:200]}
    return parsed if isinstance(parsed, dict) else {"ok": False, "returncode": completed.returncode}


def _message_text(message: Mapping[str, Any]) -> str | None:
    """Text of a message: lark-cli renders it plain, the OpenAPI body is JSON."""

    raw = message.get("content")
    if raw is None and isinstance(message.get("body"), Mapping):
        raw = message["body"].get("content")
    if isinstance(raw, Mapping):
        raw = json.dumps(raw)
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    text = parsed.get("text") if isinstance(parsed, dict) else raw
    return text if isinstance(text, str) else None


def _content_shape(message: Mapping[str, Any] | None) -> str:
    """Describe a read-back message without its text, ids or keys."""

    if message is None:
        return "nothing read back yet"
    raw = message.get("content")
    source = "content"
    if raw is None and isinstance(message.get("body"), Mapping):
        raw, source = message["body"].get("content"), "body.content"
    head = f"msg_type={message.get('msg_type')!r} {source}={type(raw).__name__}"
    if not isinstance(raw, str):
        return head
    try:
        parsed = json.loads(raw)
        form = f"json {type(parsed).__name__}"
    except json.JSONDecodeError:
        form = "tag" if raw.startswith("<") else "image marker" if raw.startswith(("[Image", "![Image")) else "plain text"
    return f"{head} form={form} length={len(raw)} attributed={(_message_text(message) or '').startswith('转述自 ')}"


def _verify_text_message(
    get_message: Callable[[str], Mapping[str, Any]], message_id: str, *, expected_chat: str | None = None,
    prefix: str = "转述自 ", contains: str | None = None,
) -> dict[str, Any]:
    msg = get_message(message_id)
    if msg.get("msg_type") != "text":
        raise ContractFailure(f"message expected text, got {msg.get('msg_type')!r}")
    if expected_chat is not None and msg.get("chat_id") != expected_chat:
        raise ContractFailure("message chat mismatch")
    text = _message_text(msg)
    if text is None or not text.startswith(prefix):
        raise ContractFailure("message text does not start with the expected attribution")
    if contains is not None and contains not in text:
        raise ContractFailure(f"message is missing expected body {contains!r}")
    return {"message_id": message_id, "msg_type": "text", "length": len(text)}


def _download_and_verify(
    lark_cli: Callable[..., Any],
    get_message: Callable[[str], Mapping[str, Any]],
    root: Path,
    *,
    message_id: str,
    kind: str,
    expected_key: str,
    expected_bytes: bytes,
    output_name: str,
    expected_chat: str | None = None,
    check_png: bool = False,
) -> dict[str, Any]:
    msg = get_message(message_id)
    if msg.get("msg_type") != kind:
        raise ContractFailure(f"message expected {kind}, got {msg.get('msg_type')!r}")
    if expected_chat is not None and msg.get("chat_id") != expected_chat:
        raise ContractFailure("message chat mismatch")
    content = _lark_message_content(msg)
    key_field = "file_key" if kind == "file" else "image_key"
    if content.get(key_field) != expected_key:
        raise ContractFailure(f"message {key_field} mismatch")
    target = root / output_name
    lark_cli(
        "im", "+messages-resources-download", "--as", "user",
        "--message-id", message_id, "--file-key", expected_key, "--type", kind,
        "--output", target.name, "--json", cwd=root,
    )
    if not target.is_file() or target.read_bytes() != expected_bytes:
        raise ContractFailure(f"downloaded {kind} differs from sent bytes")
    if check_png:
        dims = png_dimensions(target.read_bytes())
        if dims != (PATTERN_WIDTH, PATTERN_HEIGHT):
            raise ContractFailure(f"downloaded PNG dimensions {dims} != {(PATTERN_WIDTH, PATTERN_HEIGHT)}")
    return {
        "message_id": message_id,
        "msg_type": kind,
        "size_bytes": len(expected_bytes),
        "sha256": hashlib.sha256(expected_bytes).hexdigest()[:12],
    }


def _list_group_messages_until_anchor(
    lark_cli: Callable[..., Any],
    chat_id: str,
    *,
    anchor_marker: str,
    max_pages: int = 5,
) -> tuple[list[dict[str, Any]], bool]:
    """Read newest group messages as the test user until *anchor_marker* is seen.

    Does not depend on ``sender_type`` and never mentions *chat_id* in errors.
    """

    collected: list[dict[str, Any]] = []
    page_token: str | None = None
    for _ in range(max_pages):
        args = [
            "im", "+chat-messages-list", "--as", "user",
            "--chat-id", chat_id, "--page-size", "50",
            "--order", "desc", "--no-reactions", "--json",
        ]
        if page_token:
            args.extend(["--page-token", page_token])
        try:
            value = lark_cli(*args)
        except Exception as error:  # noqa: BLE001
            raise ContractBlocked(
                "cannot list group messages as test user to verify zero outbound"
            ) from error
        data = value.get("data") if isinstance(value, Mapping) else None
        items = (
            (data.get("items") if isinstance(data.get("items"), list) else data.get("messages"))
            if isinstance(data, Mapping)
            else None
        )
        if not isinstance(items, list):
            raise ContractBlocked(
                "group message listing returned no list; cannot verify zero outbound"
            )
        for item in items:
            if isinstance(item, Mapping):
                collected.append(dict(item))
        if any(anchor_marker in json.dumps(item, ensure_ascii=False) for item in collected):
            return collected, True
        has_more = bool(data.get("has_more")) if isinstance(data, Mapping) else False
        next_token = data.get("page_token") if isinstance(data, Mapping) else None
        if not has_more or not isinstance(next_token, str) or not next_token:
            break
        page_token = next_token
    return collected, False


def _wait_for_anchor(
    lark_cli: Callable[..., Any],
    chat_id: str,
    *,
    anchor_marker: str,
    timeout_seconds: float,
    poll_seconds: float,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> None:
    deadline = monotonic() + timeout_seconds
    last_error: ContractBlocked | None = None
    while True:
        try:
            _messages, found = _list_group_messages_until_anchor(
                lark_cli, chat_id, anchor_marker=anchor_marker
            )
        except ContractBlocked as error:
            last_error = error
            found = False
        if found:
            return
        remaining = deadline - monotonic()
        if remaining <= 0:
            if last_error is not None:
                raise last_error
            raise ContractBlocked(
                "step 7 positive-control message did not appear in group listing before timeout"
            )
        sleep(min(poll_seconds, remaining))


def _assert_markers_absent_over_window(
    lark_cli: Callable[..., Any],
    chat_id: str,
    *,
    anchor_marker: str,
    forbidden_markers: tuple[str, ...],
    window_seconds: float,
    poll_seconds: float,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> int:
    deadline = monotonic() + window_seconds
    successful_polls = 0
    last_poll_ok = False
    last_error: ContractBlocked | None = None
    while True:
        try:
            messages, anchor_seen = _list_group_messages_until_anchor(
                lark_cli, chat_id, anchor_marker=anchor_marker
            )
        except ContractBlocked as error:
            last_poll_ok = False
            last_error = error
        else:
            for msg in messages:
                blob = json.dumps(msg, ensure_ascii=False)
                for marker in forbidden_markers:
                    if marker in blob:
                        raise ContractFailure(
                            f"refused send leaked forbidden marker {marker!r} into group messages"
                        )
            if not anchor_seen:
                raise ContractBlocked(
                    "group message listing window did not cover the step 7 anchor; cannot verify zero outbound"
                )
            successful_polls += 1
            last_poll_ok = True
        remaining = deadline - monotonic()
        if remaining <= 0:
            if not last_poll_ok:
                raise ContractBlocked(
                    "final group message poll failed during zero-outbound window; cannot verify zero outbound"
                ) from last_error
            if successful_polls < 2:
                raise ContractBlocked(
                    "fewer than 2 successful group message polls in zero-outbound window; cannot verify zero outbound"
                )
            return successful_polls
        sleep(min(poll_seconds, remaining))


def _collect_ids(payload: Mapping[str, Any], bucket: list[str]) -> None:
    for row in payload.get("posts") or ():
        if isinstance(row, Mapping) and isinstance(row.get("nativeMessageId"), str):
            bucket.append(row["nativeMessageId"])
    for row in payload.get("items") or ():
        if isinstance(row, Mapping) and isinstance(row.get("nativeMessageId"), str) and row["nativeMessageId"] not in bucket:
            bucket.append(row["nativeMessageId"])


def run_route_send_steps(
    *, get_message: Callable[[str], Mapping[str, Any]], **options: Any
) -> list[dict[str, Any]]:
    """Run every step; a failure names the first unfinished step and the last read-back shape."""

    steps: list[dict[str, Any]] = []
    last: list[Mapping[str, Any]] = []

    def recorded(message_id: str) -> Mapping[str, Any]:
        last.clear()
        message = get_message(message_id)
        last.append(message)
        return message

    try:
        _run_steps(steps, get_message=recorded, **options)
    except (ContractBlocked, ContractFailure, LookupError, TypeError) as error:
        kind = type(error) if isinstance(error, (ContractBlocked, ContractFailure)) else ContractFailure
        at = "7-8" if len(steps) == 7 else len(steps)
        detail = _REAL_ID.sub("<id>", str(error) if kind is type(error) else repr(error))
        shape = _content_shape(last[0] if last else None)
        raise kind(f"route send stopped at step {at}: {detail}; last read-back: {shape}") from None
    return steps


def _run_steps(
    steps: list[dict[str, Any]],
    *,
    executable: Path,
    environment: Mapping[str, str],
    root: Path,
    nonce: str,
    group_chat_id: str,
    dm_chat_id: str,
    group_route: str,
    dm_route: str,
    fanout_route: str,
    mobe_cli: Callable[..., dict[str, Any]],
    get_message: Callable[[str], Mapping[str, Any]],
    lark_cli: Callable[..., Any],
    cleanup_message_ids: list[str],
    zero_outbound_window_seconds: float = 20.0,
    zero_outbound_poll_seconds: float = 4.0,
    positive_control_timeout_seconds: float = 20.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Run the authorization-notice request (step 0), then steps 1-8, with read-back verification."""

    workspace = root / "outbound-workspace"
    cn_file = workspace / f"季度报告-{nonce}.txt"
    cn_bytes = f"飞书按名发送测试正文-{nonce}\n".encode("utf-8")
    cn_file.write_bytes(cn_bytes)

    only_file = workspace / f"纯文件附件-{nonce}.txt"
    only_bytes = f"仅发文件字节内容-{nonce}\n".encode("utf-8")
    only_file.write_bytes(only_bytes)

    png_file = workspace / f"图案核验-{nonce}.png"
    png_bytes = make_pattern_png()
    png_file.write_bytes(png_bytes)

    actor = environment["MOBE_WORKER_ACTOR"]

    operator_env = {
        key: value for key, value in environment.items()
        if key not in ("MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF")
    }
    operator = environment["E2E_OUTBOUND_USER_TARGET"]
    step0 = mobe_cli(
        executable, operator_env, "message", "send", "--route", group_route,
        "--from", operator, "--json", f"ROUTE_STEP0_{nonce}",
    )
    _collect_ids(step0, cleanup_message_ids)
    v0 = _verify_text_message(get_message, step0["posts"][0]["nativeMessageId"], expected_chat=group_chat_id, prefix=f"转述自 {operator}", contains=f"ROUTE_STEP0_{nonce}")
    steps.append({"step": 0, "status": "PASS", "count": 1, "messages": [v0]})

    step1 = mobe_cli(executable, environment, "message", "send", "--route", group_route, "--json", f"ROUTE_STEP1_{nonce}")
    _collect_ids(step1, cleanup_message_ids)
    if len(step1.get("posts", ())) != 1 or "items" in step1:
        raise ContractFailure("step 1 text-only route send must return 1 post without items")
    v1 = _verify_text_message(get_message, step1["posts"][0]["nativeMessageId"], expected_chat=group_chat_id, contains=f"ROUTE_STEP1_{nonce}")
    steps.append({"step": 1, "status": "PASS", "count": 1, "messages": [v1]})

    step2 = mobe_cli(executable, environment, "message", "send", "--route", group_route, "--file", str(cn_file), "--json", f"ROUTE_STEP2_{nonce}")
    _collect_ids(step2, cleanup_message_ids)
    items2 = step2.get("items") or []
    if [i["kind"] for i in items2] != ["text", "file"]:
        raise ContractFailure(f"step 2 expected [text, file], got {[i.get('kind') for i in items2]}")
    v2_text = _verify_text_message(get_message, items2[0]["nativeMessageId"], expected_chat=group_chat_id, contains=f"ROUTE_STEP2_{nonce}")
    v2_file = _download_and_verify(
        lark_cli, get_message, root,
        message_id=items2[1]["nativeMessageId"], kind="file", expected_key=items2[1]["fileKey"],
        expected_bytes=cn_bytes, output_name="dl-step2.txt", expected_chat=group_chat_id,
    )
    steps.append({"step": 2, "status": "PASS", "count": 2, "messages": [v2_text, v2_file]})

    step3 = mobe_cli(executable, environment, "message", "send", "--route", group_route, "--file", str(only_file), "--json")
    _collect_ids(step3, cleanup_message_ids)
    items3 = step3.get("items") or []
    if [i["kind"] for i in items3] != ["text", "file"]:
        raise ContractFailure(f"step 3 file-only expected [text, file], got {[i.get('kind') for i in items3]}")
    v3_text = _verify_text_message(get_message, items3[0]["nativeMessageId"], expected_chat=group_chat_id, prefix=f"转述自 {actor}")
    v3_file = _download_and_verify(
        lark_cli, get_message, root,
        message_id=items3[1]["nativeMessageId"], kind="file", expected_key=items3[1]["fileKey"],
        expected_bytes=only_bytes, output_name="dl-step3.txt", expected_chat=group_chat_id,
    )
    steps.append({"step": 3, "status": "PASS", "count": 2, "messages": [v3_text, v3_file]})

    step4 = mobe_cli(
        executable, environment, "message", "send", "--route", group_route,
        "--file", str(cn_file), "--image", str(png_file), "--json", f"ROUTE_STEP4_{nonce}",
    )
    _collect_ids(step4, cleanup_message_ids)
    items4 = step4.get("items") or []
    if [i["kind"] for i in items4] != ["text", "file", "image"]:
        raise ContractFailure(f"step 4 expected [text, file, image], got {[i.get('kind') for i in items4]}")
    v4_text = _verify_text_message(get_message, items4[0]["nativeMessageId"], expected_chat=group_chat_id, contains=f"ROUTE_STEP4_{nonce}")
    v4_file = _download_and_verify(
        lark_cli, get_message, root,
        message_id=items4[1]["nativeMessageId"], kind="file", expected_key=items4[1]["fileKey"],
        expected_bytes=cn_bytes, output_name="dl-step4.txt", expected_chat=group_chat_id,
    )
    v4_img = _download_and_verify(
        lark_cli, get_message, root,
        message_id=items4[2]["nativeMessageId"], kind="image", expected_key=items4[2]["imageKey"],
        expected_bytes=png_bytes, output_name="dl-step4.png", expected_chat=group_chat_id, check_png=True,
    )
    steps.append({"step": 4, "status": "PASS", "count": 3, "messages": [v4_text, v4_file, v4_img]})

    step5 = mobe_cli(executable, environment, "message", "send", "--route", dm_route, "--file", str(cn_file), "--json", f"ROUTE_STEP5_{nonce}")
    _collect_ids(step5, cleanup_message_ids)
    items5 = step5.get("items") or []
    if [i["kind"] for i in items5] != ["text", "file"]:
        raise ContractFailure("step 5 DM expected [text, file]")
    v5_text = _verify_text_message(get_message, items5[0]["nativeMessageId"], expected_chat=dm_chat_id, contains=f"ROUTE_STEP5_{nonce}")
    v5_file = _download_and_verify(
        lark_cli, get_message, root,
        message_id=items5[1]["nativeMessageId"], kind="file", expected_key=items5[1]["fileKey"],
        expected_bytes=cn_bytes, output_name="dl-step5.txt", expected_chat=dm_chat_id,
    )
    steps.append({"step": 5, "status": "PASS", "count": 2, "messages": [v5_text, v5_file]})

    step6 = mobe_cli(executable, environment, "message", "send", "--route", fanout_route, "--file", str(cn_file), "--json", f"ROUTE_STEP6_{nonce}")
    _collect_ids(step6, cleanup_message_ids)
    items6 = step6.get("items") or []
    expected_pairs = [(group_chat_id, "text"), (group_chat_id, "file"), (dm_chat_id, "text"), (dm_chat_id, "file")]
    if [(i["chatId"], i["kind"]) for i in items6] != expected_pairs:
        raise ContractFailure(f"step 6 fanout mismatch: got {[i.get('kind') for i in items6]}")
    v6 = [
        _verify_text_message(get_message, items6[0]["nativeMessageId"], expected_chat=group_chat_id, contains=f"ROUTE_STEP6_{nonce}"),
        _download_and_verify(lark_cli, get_message, root, message_id=items6[1]["nativeMessageId"], kind="file", expected_key=items6[1]["fileKey"], expected_bytes=cn_bytes, output_name="dl-step6-group.txt", expected_chat=group_chat_id),
        _verify_text_message(get_message, items6[2]["nativeMessageId"], expected_chat=dm_chat_id, contains=f"ROUTE_STEP6_{nonce}"),
        _download_and_verify(lark_cli, get_message, root, message_id=items6[3]["nativeMessageId"], kind="file", expected_key=items6[3]["fileKey"], expected_bytes=cn_bytes, output_name="dl-step6-dm.txt", expected_chat=dm_chat_id),
    ]
    steps.append({"step": 6, "status": "PASS", "count": 4, "messages": v6})

    step7_ok_marker = f"ROUTE_STEP7_OK_{nonce}"
    spoof_marker = f"ROUTE_STEP7_SPOOF_{nonce}"
    unauth_marker = f"ROUTE_STEP7_UNAUTH_{nonce}"
    step8_marker = f"ROUTE_STEP8_DENIED_{nonce}"

    step7_ok = mobe_cli(executable, environment, "message", "send", "--route", group_route, "--json", step7_ok_marker)
    _collect_ids(step7_ok, cleanup_message_ids)
    v7_ok = _verify_text_message(get_message, step7_ok["posts"][0]["nativeMessageId"], expected_chat=group_chat_id, prefix=f"转述自 {actor}", contains=step7_ok_marker)
    _wait_for_anchor(
        lark_cli,
        group_chat_id,
        anchor_marker=step7_ok_marker,
        timeout_seconds=positive_control_timeout_seconds,
        poll_seconds=zero_outbound_poll_seconds,
        sleep=sleep,
        monotonic=monotonic,
    )
    spoof = _run_expect_failure(
        executable, environment, "message", "send", "--route", group_route,
        "--from", "agent:e2e:e2e004-outbound-file:other-agent", "--json", spoof_marker,
    )
    if spoof.get("code") != "PAC_PRINCIPAL_UNVERIFIED":
        raise ContractFailure(f"step 7 bound-session spoof expected PAC_PRINCIPAL_UNVERIFIED, got {spoof.get('code')!r}")
    daemon_spoof = _run_expect_failure(
        executable, operator_env, "message", "send", "--route", group_route,
        "--from", actor, "--json", unauth_marker,
    )
    if daemon_spoof.get("code") != "SENDER_NOT_AUTHENTICATED":
        raise ContractFailure(f"step 7 daemon spoof expected SENDER_NOT_AUTHENTICATED, got {daemon_spoof.get('code')!r}")

    outside = root / f"outside-unauth-{nonce}.txt"
    outside.write_text("unauthorized-file-body", encoding="utf-8")
    denied = _run_expect_failure(
        executable, environment, "message", "send", "--route", group_route,
        "--file", str(outside), "--json", step8_marker,
    )
    if denied.get("code") != "ATTACHMENT_PATH_REFUSED":
        raise ContractFailure(f"step 8 expected ATTACHMENT_PATH_REFUSED, got {denied.get('code')!r}")

    polls = _assert_markers_absent_over_window(
        lark_cli,
        group_chat_id,
        anchor_marker=step7_ok_marker,
        forbidden_markers=(spoof_marker, unauth_marker, step8_marker, outside.name),
        window_seconds=zero_outbound_window_seconds,
        poll_seconds=zero_outbound_poll_seconds,
        sleep=sleep,
        monotonic=monotonic,
    )
    steps.append({
        "step": 7, "status": "PASS", "count": 1, "messages": [v7_ok],
        "spoofRefused": spoof["code"], "daemonSpoofRefused": daemon_spoof["code"],
        "zeroOutboundPolls": polls,
    })
    steps.append({"step": 8, "status": "PASS", "count": 0, "deniedCode": denied["code"], "zeroOutboundPolls": polls})
