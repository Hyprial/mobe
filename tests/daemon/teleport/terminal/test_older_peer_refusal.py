# Decision record (file header; no inline comments by repository rule):
# - Proves that when an upgraded source (TERMINAL_AGENT_TELEPORT_ENABLED=True)
#   teleports a terminal agent to a peer running an older version of mobe (which
#   only accepts landingMode=="stopped" and answers ok:false TELEPORT_BAD_FRAME,
#   or echoes landingMode=="stopped"), the source refuses cleanly during prepare
#   with TELEPORT_RUNTIME_UNSUPPORTED before stopping or exporting the agent and
#   without creating a broken stopped/headless landing on the peer.
# - Also proves cross-version compatibility for headless teleports in both
#   directions even when TERMINAL_AGENT_TELEPORT_ENABLED is on.
"""Cross-version wire compatibility and older-peer refusal tests."""

from __future__ import annotations

from pathlib import Path

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.edge.adapters.transport.transport import TransportSample
from mobe.core.engine.teleport import (
    TeleportError,
    decode_frame,
    encode_error_reply,
    encode_frame,
)
from mobe.core.engine.teleport.source import AgentTeleportService, TeleportLink

from ..source.fakes import (
    AGENT,
    OPERATION_ID,
    TARGET_NODE,
    TARGET_URI,
    FakeHost,
    FakeRoutines,
    expect_failure,
    make_agent,
)
from ..support import QueryCall, ScriptedSession


def _older_peer_responder(received_ops: list[tuple[str, dict]]):
    """Exact wire responder of an older-version target peer (landingMode=='stopped' only)."""

    def respond(call: QueryCall) -> list[TransportSample]:
        frame = decode_frame(call.payload)
        header = frame.header
        op = header["op"]
        op_id = header["operationId"]
        received_ops.append((op, header))
        if op == "prepare":
            if header.get("landingMode") != "stopped":
                body = encode_error_reply(
                    "prepare",
                    op_id,
                    TeleportError("TELEPORT_BAD_FRAME", "Target refused prepare"),
                )
                return [TransportSample(key=call.key, payload=body)]
            reply = encode_frame(
                {
                    "v": 1,
                    "op": "prepare",
                    "operationId": op_id,
                    "ok": True,
                    "targetNode": TARGET_NODE,
                    "dryRun": bool(header.get("dryRun", False)),
                    "landingMode": "stopped",
                }
            )
            return [TransportSample(key=call.key, payload=reply)]
        if op == "chunk":
            persisted = header["offset"] + header["size"]
            reply = encode_frame(
                {"v": 1, "op": "chunk", "operationId": op_id, "ok": True, "persisted": persisted}
            )
            return [TransportSample(key=call.key, payload=reply)]
        if op == "receive":
            assert "landingMode" not in header
            reply = encode_frame(
                {
                    "v": 1,
                    "op": "receive",
                    "operationId": op_id,
                    "ok": True,
                    "agentUri": TARGET_URI,
                    "sessionRef": header["sessionRef"],
                    "routines": [],
                }
            )
            return [TransportSample(key=call.key, payload=reply)]
        if op == "commit":
            reply = encode_frame(
                {"v": 1, "op": "commit", "operationId": op_id, "ok": True, "routines": []}
            )
            return [TransportSample(key=call.key, payload=reply)]
        reply = encode_frame({"v": 1, "op": "abort", "operationId": op_id, "ok": True})
        return [TransportSample(key=call.key, payload=reply)]

    return respond


def _service_over_session(
    tmp_path: Path, session: ScriptedSession, *, headless: bool
) -> tuple[AgentTeleportService, list[tuple]]:
    events: list[tuple] = []
    home = tmp_path / "agents" / AGENT
    (home / "workspace").mkdir(parents=True, exist_ok=True)
    agent = make_agent(home, headless=headless)
    host = FakeHost(events=events, agents={agent.name: agent})
    host.finish = lambda _agent: None
    routines = FakeRoutines()
    workdir_root = tmp_path / f"work-{headless}"
    workdir_root.mkdir(exist_ok=True)
    service = AgentTeleportService(
        host,
        routines,
        TeleportLink(session),
        workdir_root=workdir_root,
        new_operation_id=lambda: OPERATION_ID,
    )
    return service, events


@pytest.mark.parametrize("dry_run", [False, True])
def test_older_peer_refuses_terminal_agent_cleanly_before_quiesce_or_landing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    peer_ops: list[tuple[str, dict]] = []
    session = ScriptedSession(_older_peer_responder(peer_ops))
    service, events = _service_over_session(tmp_path, session, headless=False)

    error = expect_failure(
        lambda: service.run(AGENT, to=TARGET_NODE, dry_run=dry_run)
    )
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert TARGET_NODE in error.message
    assert [op for op, _ in peer_ops] == ["prepare"]
    assert peer_ops[0][1]["landingMode"] == "dormant"
    assert [event[0] for event in events] == ["describe", "require_resumable"]


def test_peer_echoing_stopped_for_dormant_prepare_is_refused_before_quiesce(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)

    def downgrade_responder(call: QueryCall) -> list[TransportSample]:
        header = decode_frame(call.payload).header
        assert header["op"] == "prepare"
        reply = encode_frame(
            {
                "v": 1,
                "op": "prepare",
                "operationId": header["operationId"],
                "ok": True,
                "targetNode": TARGET_NODE,
                "dryRun": False,
                "landingMode": "stopped",
            }
        )
        return [TransportSample(key=call.key, payload=reply)]

    session = ScriptedSession(downgrade_responder)
    service, events = _service_over_session(tmp_path, session, headless=False)
    error = expect_failure(lambda: service.run(AGENT, to=TARGET_NODE))
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert [event[0] for event in events] == ["describe", "require_resumable"]


def test_upgraded_source_still_moves_headless_agent_to_older_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    peer_ops: list[tuple[str, dict]] = []
    session = ScriptedSession(_older_peer_responder(peer_ops))
    service, events = _service_over_session(tmp_path, session, headless=True)

    result = service.run(AGENT, to=TARGET_NODE)
    assert result["ok"] is True
    assert [op for op, _ in peer_ops] == ["prepare", "chunk", "receive", "commit"]
    assert peer_ops[0][1]["landingMode"] == "stopped"
    assert "landingMode" not in peer_ops[2][1]
    assert "remove" in [event[0] for event in events]
