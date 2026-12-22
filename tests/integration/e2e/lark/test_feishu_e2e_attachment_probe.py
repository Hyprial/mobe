from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.core.edge.adapters.platform.lark import normalize_sdk_event

from .test_feishu_e2e_info_hygiene import load_runner


@pytest.mark.parametrize(
    ("message_type", "alteration"),
    [
        ("file", None),
        ("image", None),
        ("post", None),
        ("file", "missing-fetch-command"),
        ("file", "wrong-adapter"),
    ],
)
def test_nontext_probe_checks_agent_text_at_the_harness_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    message_type: str,
    alteration: str | None,
) -> None:
    runner = load_runner()
    chat_id, message_id, reply_id = "oc_test_dm", "om_test_message", "om_test_reply"
    payload = {
        "file": {"file_key": "file_test", "file_name": runner.ATTACHMENT_FILE_NAME},
        "image": {"image_key": "img_test"},
        "post": {"title": "Test title", "content": [[{"tag": "text", "text": "Body"}]]},
    }[message_type]
    event = runner._scenarios_probes.sdk_event(
        message_type=message_type,
        content=json.dumps(payload),
        message_id=message_id,
        chat_id=chat_id,
        event_id="event_test_message",
    )
    normalized = normalize_sdk_event(event)
    nonce = "fixture"
    expected_text: str

    def get_message(native_id: str) -> dict[str, object]:
        if native_id == message_id:
            return {"content": json.dumps(payload)}
        assert native_id == reply_id
        return {
            "reply_to": message_id,
            "content": f"Reply-To: {message_id}\nCONTRACT_LARK_{message_type.upper()}_REPLY_{nonce}",
        }

    monkeypatch.setattr(runner, "get_message", get_message)
    if message_type == "file":
        expected_text = runner.expected_file_text(message_id)
    elif message_type == "image":
        expected_text = runner.expected_image_text(message_id)
    else:
        expected_text = "Test title\nBody"

    adapter, harness, _ = runner._probe_adapter(tmp_path / "adapter.sqlite3", chat_id)
    try:
        inbound = adapter.handle_inbound(normalized)
        assert inbound.status == "forwarded"
        assert len(harness.requests) == 1
        agent_text = harness.requests[0].text
        if alteration == "missing-fetch-command":
            agent_text = normalized.text
        elif alteration == "wrong-adapter":
            agent_text = agent_text.replace(f" {runner.APP_NAME} <ref>", " other <ref>")
        evidence_path = tmp_path / "evidence.ndjson"
        evidence = runner.EvidenceLog(evidence_path)
        evidence.emit(
            "sdk.event",
            message_id=message_id,
            chat_label=runner.native_id_label(chat_id),
            chat_type="p2p",
            message_type=normalized.message_type,
            text_digest=runner.text_digest(normalized.text),
            text_length=len(normalized.text),
        )
        evidence.emit(
            "adapter.inbound",
            message_id=message_id,
            status=inbound.status,
            new_dead_letter=inbound.new_dead_letter,
        )
        evidence.emit(
            "harness.request.accepted",
            native_message_id=message_id,
            harness_message_id=inbound.harness_message_id,
            target_actor_id=harness.requests[0].to.actor_id,
            text_digest=runner.text_digest(agent_text),
            text_length=len(agent_text),
        )
        monkeypatch.setattr(runner, "dump_dead_letters", lambda *_: [])

        def issue_delivery(*_args: object) -> tuple[str, str]:
            evidence.emit(
                "adapter.delivery",
                command_id="cmd",
                status="accepted",
                native_message_id=reply_id,
            )
            evidence.emit("harness.delivery.accepted", delivery_id="delivery")
            return "cmd", "delivery"

        monkeypatch.setattr(runner, "issue_delivery", issue_delivery)

        def verify() -> dict[str, object]:
            return runner.nontext_roundtrip(
                label=message_type,
                message_id=message_id,
                expected_message_type=message_type,
                expected_text=expected_text,
                minimum_text_length=len(expected_text),
                chat_id=chat_id,
                chat_type="p2p",
                nonce=nonce,
                command_dir=tmp_path,
                evidence_path=evidence_path,
                process=None,
            )

        if alteration is not None:
            with pytest.raises(runner.ContractFailure, match="agent-visible text"):
                verify()
        else:
            result = verify()
            assert result["reply_native"] == reply_id
            if message_type in {"file", "image"}:
                assert result["agent_text_digest"] == runner.text_digest(agent_text)
    finally:
        adapter.close()
        assert runner._scenarios_probes._PROBE_HOSTS.shutdown(5.0)
