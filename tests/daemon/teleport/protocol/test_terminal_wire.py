# Decision record (file header; no inline comments by repository rule):
# - Pins today's headless wire frames byte for byte across all four control
#   operations (prepare, receive, commit, abort), both with the internal
#   terminal-agent switch off and with it on.
# - Verifies dormant landingMode round-tripping for terminal-agent teleports
#   and TELEPORT_BAD_FRAME rejection of unknown landingMode values.
"""Byte-for-byte wire pinning for headless teleport and dormant landingMode codec tests."""

from __future__ import annotations

import json
import struct

import pytest

import mobe.core.engine.teleport as teleport_pkg

from .samples import (
    KINDS,
    MANIFEST_DIGEST,
    OPERATION_ID,
    SOURCE_URI,
    STREAM_SHA256,
    TARGET_URI,
    base_headers,
    codec,
    protocol,
    sample_messages,
)


def _canonical_wire_bytes(header: dict) -> bytes:
    payload = json.dumps(
        header, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return struct.pack(">I", len(payload)) + payload


EXPECTED_HEADLESS_WIRE_HEADERS = {
    "prepare_request": {
        "v": 1,
        "op": "prepare",
        "operationId": OPERATION_ID,
        "sourceNode": "node-a",
        "targetNode": "node-b",
        "owner": "owner-1",
        "agent": "worker",
        "sourceAgentUri": SOURCE_URI,
        "harness": "claude",
        "routines": ["nightly", "weekly"],
        "dryRun": True,
        "landingMode": "stopped",
    },
    "prepare_reply": {
        "v": 1,
        "op": "prepare",
        "operationId": OPERATION_ID,
        "ok": True,
        "targetNode": "node-b",
        "dryRun": True,
        "landingMode": "stopped",
    },
    "receive_request": {
        "v": 1,
        "op": "receive",
        "operationId": OPERATION_ID,
        "manifestDigest": MANIFEST_DIGEST,
        "streamSha256": STREAM_SHA256,
        "harness": "codex",
        "args": ["--model", "m-1"],
        "sessionRef": "sess-1",
        "strictTimeoutSeconds": 12.5,
        "routines": [
            {"name": "nightly", "yaml": "name: nightly\n", "enabled": True},
            {"name": "weekly", "yaml": "name: weekly\n", "enabled": False},
        ],
    },
    "receive_reply": {
        "v": 1,
        "op": "receive",
        "operationId": OPERATION_ID,
        "ok": True,
        "agentUri": TARGET_URI,
        "sessionRef": "sess-1",
        "routines": [
            {"name": "nightly", "restoreEnabled": True},
            {"name": "weekly", "restoreEnabled": False},
        ],
    },
    "commit_request": {
        "v": 1,
        "op": "commit",
        "operationId": OPERATION_ID,
    },
    "commit_reply": {
        "v": 1,
        "op": "commit",
        "operationId": OPERATION_ID,
        "ok": True,
        "routines": [
            {"name": "nightly", "enabled": True, "resumed": True},
            {"name": "weekly", "enabled": False, "resumed": False},
        ],
    },
    "abort_request": {
        "v": 1,
        "op": "abort",
        "operationId": OPERATION_ID,
        "reason": "chunk send failed",
    },
    "abort_reply": {
        "v": 1,
        "op": "abort",
        "operationId": OPERATION_ID,
        "ok": True,
    },
}


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_headless_wire_frames_are_byte_for_byte_identical(
    monkeypatch: pytest.MonkeyPatch, switch: bool, kind: str
) -> None:
    monkeypatch.setattr(
        teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", switch, raising=False
    )
    encode, decode = codec(kind)
    message = sample_messages()[kind]
    encoded = encode(message)
    assert encoded == _canonical_wire_bytes(EXPECTED_HEADLESS_WIRE_HEADERS[kind])
    assert decode(encoded) == message


def test_dormant_landing_mode_round_trips_across_prepare_and_receive() -> None:
    p = protocol()
    prepare_req = p.PrepareRequest(
        operation_id=OPERATION_ID,
        source_node="node-a",
        target_node="node-b",
        owner="owner-1",
        agent="worker",
        source_agent_uri=SOURCE_URI,
        harness="claude",
        routines=("nightly",),
        dry_run=False,
        landing_mode="dormant",
    )
    encoded_prepare_req = p.encode_prepare_request(prepare_req)
    assert teleport_pkg.decode_frame(encoded_prepare_req).header["landingMode"] == "dormant"
    assert p.decode_prepare_request(encoded_prepare_req) == prepare_req

    prepare_rep = p.PrepareReply(
        operation_id=OPERATION_ID,
        target_node="node-b",
        dry_run=False,
        landing_mode="dormant",
    )
    encoded_prepare_rep = p.encode_prepare_reply(prepare_rep)
    assert teleport_pkg.decode_frame(encoded_prepare_rep).header["landingMode"] == "dormant"
    assert p.decode_prepare_reply(encoded_prepare_rep) == prepare_rep

    receive_req = p.ReceiveRequest(
        operation_id=OPERATION_ID,
        manifest_digest=MANIFEST_DIGEST,
        stream_sha256=STREAM_SHA256,
        harness="claude",
        session_ref="sess-1",
        routines=(),
        landing_mode="dormant",
    )
    encoded_receive_req = p.encode_receive_request(receive_req)
    assert teleport_pkg.decode_frame(encoded_receive_req).header["landingMode"] == "dormant"
    assert p.decode_receive_request(encoded_receive_req) == receive_req


@pytest.mark.parametrize("kind", ["prepare_request", "prepare_reply", "receive_request"])
@pytest.mark.parametrize("bad_mode", ["running", "interactive", "", None, 1, True])
def test_unknown_landing_mode_is_bad_frame(kind: str, bad_mode: object) -> None:
    header = dict(base_headers()[kind])
    header["landingMode"] = bad_mode
    _, decode = codec(kind)
    with pytest.raises(teleport_pkg.TeleportError) as caught:
        decode(teleport_pkg.encode_frame(header))
    assert caught.value.code == "TELEPORT_BAD_FRAME"
