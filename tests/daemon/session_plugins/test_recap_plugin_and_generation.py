"""Recap plugin cadence, filtering, restart cursor, Magpie generation and daemon composition."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from mobe.core.app.composition import build_model_provider
from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.hooks import DaemonHookService
from mobe.core.app.session_plugins import (
    RecapDraft,
    RecapGenerationRequest,
    RecapPlugin,
    SessionPluginConfig,
    SessionPluginConfigReader,
    SessionPluginHost,
    VisibleMessage,
    read_session_plugin_config,
    wire_app_session_plugins,
)
from mobe.kernel import HookBus, HookEvent, turn_event_payload
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime._owned_applications import close_application

from .support import InMemoryBlockStore, Routes

AGENT = "agent:owner:node:research"
SENDER = "user:owner"
CONV = "g.conv-recap"
ROUTES = Routes(AGENT, SENDER, {f"d-{key}": CONV for key in ("t-0", "t-1", "t-2", "t-3", "t-4", "t-5", "unknown", "private")})


def _event(turn_id: str, seq: int = 1) -> HookEvent:
    payload = dict(turn_event_payload(
        delivery_id=f"d-{turn_id}", sender=SENDER, conversation=CONV,
        started_at_ms=100 + seq, ended_at_ms=200 + seq, status="completed",
        tool_names=(), output="ok", prompt="work", tool_calls=(),
        fidelity="observed",
    ))
    payload["turnId"] = turn_id
    return HookEvent("turn.completed", "observe", 200 + seq, seq, "daemon.turns", actor=AGENT, payload=payload)


def _write_settings(home: Path, cfg: dict[str, object]) -> None:
    (home / "settings.json").write_text(json.dumps({"sessionPlugins": cfg}), encoding="utf-8")


def test_recap_filters_non_visible_entries_and_resumes_cursor_after_restart(tmp_path: Path) -> None:
    store, seen = InMemoryBlockStore(), []
    store.allow_member(CONV, AGENT)
    store.append_message(CONV, block_id="m-tool", author=AGENT, body="tool", created_at_ms=1, kind="tool")
    store.append_message(CONV, block_id="m-sys", author="system", body="joined", created_at_ms=2, kind="system")
    store.append_message(CONV, block_id="m-priv", author=SENDER, body="secret", created_at_ms=3, private=True)
    store.append_message(CONV, block_id="m-plug", author=AGENT, body="old", created_at_ms=4, plugin_name="other")
    store.append_message(CONV, block_id="m-1", author=SENDER, body="Visible one", created_at_ms=5)

    def gen(req: RecapGenerationRequest) -> RecapDraft:
        seen.append([m.block_id for m in req.new_messages])
        return RecapDraft(body=f"sum:{','.join(m.body for m in req.new_messages)}", tags=("ops",))

    host1 = SessionPluginHost(inbox=ROUTES, plugins=(RecapPlugin(generator=gen),), conversation_port=store.as_port(), config_reader=SessionPluginConfigReader(tmp_path))
    try:
        host1.observe(_event("t-1", 1))
        assert host1.wait_idle(2.0) and seen == [["m-1"]]
        block = store.block_for(CONV, AGENT)
        assert block is not None and block.body == "sum:Visible one"
        assert block.covered_cursor == VisibleMessage("m-1", SENDER, "Visible one", 5, private=False).effective_cursor
    finally:
        assert host1.close(2.0)

    host2 = SessionPluginHost(inbox=ROUTES, plugins=(RecapPlugin(generator=gen),), conversation_port=store.as_port(), config_reader=SessionPluginConfigReader(tmp_path))
    try:
        host2.observe(_event("t-2", 2))
        assert host2.wait_idle(2.0) and seen == [["m-1"]]
        store.append_message(CONV, block_id="m-2", author=SENDER, body="Visible two", created_at_ms=10)
        host2.observe(_event("t-3", 3))
        assert host2.wait_idle(2.0) and seen == [["m-1"], ["m-2"]]
        assert store.block_for(CONV, AGENT).body == "sum:Visible two"
    finally:
        assert host2.close(2.0)


def test_recap_input_limit_does_not_acknowledge_unseen_messages(tmp_path: Path) -> None:
    store = InMemoryBlockStore()
    store.allow_member(CONV, AGENT)
    _write_settings(tmp_path, {"recap": {"maxInputMessages": 2}})
    for i in range(3):
        store.append_message(CONV, block_id=f"m{i}", author=SENDER, body=str(i), created_at_ms=i + 1)

    def generate(req: RecapGenerationRequest) -> RecapDraft:
        return RecapDraft(body=(req.previous_body or "") + "".join(m.body for m in req.new_messages))

    for turn, expected in enumerate(("01", "012"), start=1):
        host = SessionPluginHost(
            inbox=ROUTES, plugins=(RecapPlugin(generator=generate),), conversation_port=store.as_port(),
            config_reader=SessionPluginConfigReader(tmp_path),
        )
        try:
            host.observe(_event(f"t-{turn}", turn))
            assert host.wait_idle(2.0)
            block = store.block_for(CONV, AGENT)
            assert block is not None and block.body == expected
        finally:
            assert host.close(2.0)


def test_runtime_config_cadence_enabled_turns_messages_and_interval(tmp_path: Path) -> None:
    assert read_session_plugin_config(tmp_path, "recap") == SessionPluginConfig()
    _write_settings(tmp_path, {"recap": {"model": "ignored"}})
    assert not hasattr(read_session_plugin_config(tmp_path, "recap"), "model")
    (tmp_path / "settings.json").write_text("{bad", encoding="utf-8")
    assert read_session_plugin_config(tmp_path, "recap") == SessionPluginConfig()

    store, now, generated = InMemoryBlockStore(), [100.0], []
    store.allow_member(CONV, AGENT)
    _write_settings(tmp_path, {"recap": {"enabled": False, "minTurns": 2, "minMessages": 2, "minIntervalSeconds": 60}})
    host = SessionPluginHost(
        inbox=ROUTES, plugins=(RecapPlugin(generator=lambda req: (generated.append([m.body for m in req.new_messages]), RecapDraft(body="|".join(m.body for m in req.new_messages)))[1], monotonic=lambda: now[0]),),
        conversation_port=store.as_port(), config_reader=SessionPluginConfigReader(tmp_path),
    )
    try:
        store.append_message(CONV, block_id="m1", author=SENDER, body="one", created_at_ms=1)
        host.observe(_event("t-0", 1))
        assert host.wait_idle(2.0) and generated == []
        _write_settings(tmp_path, {"recap": {"enabled": True, "minTurns": 2, "minMessages": 2, "minIntervalSeconds": 60}})
        host.observe(_event("t-1", 2))
        assert host.wait_idle(2.0) and generated == []
        store.append_message(CONV, block_id="m2", author=SENDER, body="two", created_at_ms=2)
        host.observe(_event("t-2", 3))
        assert host.wait_idle(2.0) and generated == [["one", "two"]]
        store.append_message(CONV, block_id="m3", author=SENDER, body="three", created_at_ms=3)
        store.append_message(CONV, block_id="m4", author=SENDER, body="four", created_at_ms=4)
        now[0] = 120.0
        host.observe(_event("t-3", 4))
        host.observe(_event("t-4", 5))
        assert host.wait_idle(2.0) and generated == [["one", "two"]]
        now[0] = 165.0
        host.observe(_event("t-5", 6))
        assert host.wait_idle(2.0) and generated == [["one", "two"], ["three", "four"]]
    finally:
        assert host.close(2.0)


def test_magpie_port_normalizes_text_and_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[tuple[str, str, dict[str, object]]] = []

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: object) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/":
                self._send(200, {"name": "magpie", "pid": 4242, "version": "1.0.0"})
            elif self.path == "/v1/models":
                self._send(200, {"data": [{"id": "provider/agent-model"}]})
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
            received.append((self.path, self.headers.get("Authorization", ""), body))
            self._send(200, {
                "choices": [{"message": {"content": "Done."}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            })

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("MAGPIE_ADDR", f"127.0.0.1:{server.server_address[1]}")
    try:
        from mobe.core.runtime.ports import ChatSpeaker, ChatTurn

        turns = [ChatTurn(ChatSpeaker.USER, "question")]
        result = build_model_provider(tmp_path).complete_chat("provider/agent-model", turns)
        assert received[0][2]["messages"] == [{"role": "user", "content": "question"}]
        assert result.text == "Done."
        assert (result.input_tokens, result.output_tokens, result.total_tokens) == (4, 2, 6)
        assert received[0][0] == "/v1/chat/completions" and received[0][1] == "Bearer magpie" and received[0][2]["model"] == "provider/agent-model"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_private_block_coverage_fields_are_validated_by_messaging():
    from mobe.core.domain.messaging.interface import BlockEdit

    edit = BlockEdit("b", "author", "recap", 1, (), "recap", "c2")
    raw = json.loads(edit.to_wire())
    assert raw["coveredCursor"] == "c2" and raw["pluginName"] == "recap"
    assert BlockEdit.from_wire(edit.to_wire(), expected_block_id="b") == edit
    for change in ({"pluginName": ""}, {"pluginName": None}, {"coveredCursor": 7}, {"coveredCursor": " "}):
        assert BlockEdit.from_wire(json.dumps(raw | change), expected_block_id="b") is None
    del raw["pluginName"]
    assert BlockEdit.from_wire(json.dumps(raw), expected_block_id="b") is None


def test_privacy_is_required_and_unknown_denies_input():
    from dataclasses import replace
    from mobe.core.app.session_plugins import ConversationBlockPort

    store = InMemoryBlockStore()
    port = store.as_port()
    with pytest.raises(TypeError):
        ConversationBlockPort(port.read_visible_messages, port.read_own_block, port.write_block, port.edit_own_block)
    with pytest.raises(TypeError):
        VisibleMessage("m", SENDER, "message", 1)
    store.append_message(CONV, block_id="m1", author=SENDER, body="private", created_at_ms=1, private=None)
    plugin = RecapPlugin(generator=lambda _: RecapDraft("leaked"))
    host = SessionPluginHost(inbox=ROUTES, plugins=(plugin,), conversation_port=port)
    try:
        host.observe(_event("private"))
        assert host.wait_idle(2) and not store.calls
        store.append_message(CONV, block_id="m2", author=SENDER, body="speech", created_at_ms=2)
        host.bind_conversation_port(replace(port, is_private_conversation=lambda _: None))
        host.observe(_event("unknown"))
        assert host.wait_idle(2) and not store.calls
    finally:
        host.close()


def test_daemon_application_wires_late_bind_seam_and_shuts_down_cleanly(tmp_path: Path) -> None:
    store, calls = InMemoryBlockStore(), []
    store.allow_member(CONV, AGENT)
    store.append_message(CONV, block_id="m1", author=SENDER, body="Wired", created_at_ms=10)
    app = DaemonApplication(
        state_dir=tmp_path / "state", mobe_home=tmp_path, socket_path=tmp_path / "daemon.sock",
        node_id="test-node", owner="owner",
        recap_generator=lambda req: (calls.append(req.conversation_id), RecapDraft(body="wired-recap"))[1],
        **daemon_dependencies(),
    )
    try:
        bus = HookBus(actor_host=new_actor_host())
        hooks = DaemonHookService(bus=bus, config_path_for_agent=lambda _a: tmp_path / "missing.json", consumers={}, handler_notifier=lambda *_a, **_kw: None)
        wire_app_session_plugins(
            app, daemon_hooks=hooks, inbox=Routes(AGENT, SENDER, {"d-t-bound": CONV}), conversation_port=None,
            recap_generator=app._recap_generator, plugins=None,
        )
        host = app._session_plugins
        try:
            assert host.plugin_names == ("recap",)
            host.observe(_event("t-unbound", 1))
            assert host.wait_idle(2.0) and calls == []
            app.bind_session_conversation_port(store.as_port())
            host.observe(_event("t-bound", 2))
            assert host.wait_idle(2.0) and calls == [CONV] and store.block_for(CONV, AGENT).body == "wired-recap"
        finally:
            assert bus.close(2.0)
    finally:
        close_application(app)
    assert app._session_plugins is None
