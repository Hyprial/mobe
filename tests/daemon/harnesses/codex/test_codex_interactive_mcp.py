"""WP5-B: the interactive Codex thread gets the mobe MCP surface.

Mounting is app-server level (step-0 probe, wp5b.md section 1): the TUI sends
thread/start itself, so the server rides ``codex app-server -c`` and reads the
sessionRef lazily from a launch-private file.  Real TUI model calls are
BLOCKED-on-WP8 (docs/evidence/.../wp5b/blocked.txt); everything below proves
the mount, the tool routing and the session fence with test doubles.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp.client._memory import InMemoryTransport
from mcp.client.session import ClientSession

from mobe.core.runtime.harness.capabilities import support
from mobe.core.edge.api.mcp import StatelessDaemonProxy, create_mcp_server
from mobe.core.edge.api.mcp.api import DaemonRequestRejected
from mobe.kernel import Capability, SupportLevel, ipc_errors
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

pytestmark = pytest.mark.anyio

ACTOR = "agent:op:node-1:codex-tui"
THREAD_ID = "thread-11111111-2222-3333-4444-555555555555"
PENDING = "pending"


class FakeDaemon:
    """The daemon's session fence and inbox rows, as far as the tools see them."""

    def __init__(self) -> None:
        self.current: str | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.rows: dict[str, dict[str, Any]] = {
            "m-req": {"owesReply": True, "fetched": False, "body": "do it"},
            "m-fyi": {"owesReply": False, "fetched": False, "body": "fyi"},
        }

    async def request(
        self, method: str, params: dict[str, Any], *, request_id: str | None = None
    ) -> dict[str, Any]:
        self.calls.append((method, params))
        ref = params["sessionRef"]
        if self.current is None:
            raise DaemonRequestRejected(ipc_errors.STALE_SESSION, "no session")
        if ref != self.current:
            raise DaemonRequestRejected(ipc_errors.SESSION_SUPERSEDED, "other owner")
        row = self.rows.get(params.get("messageId", ""))
        if method == "message.read_body":
            assert row is not None
            row["fetched"] = True
            return {"ok": True, "body": row["body"], "fetched": True}
        if method == "message.reply":
            assert row is not None and row["owesReply"]
            del self.rows[params["messageId"]]
            return {"ok": True, "replied": True, "replyTo": params["messageId"]}
        if method == "message.ack":
            assert row is not None
            if row["owesReply"]:
                raise DaemonRequestRejected(ipc_errors.MESSAGE_ACK_UNAVAILABLE, "owes")
            del self.rows[params["messageId"]]
            return {"ok": True, "acknowledged": True}
        return {"ok": True}

    @asynccontextmanager
    async def connect(self) -> AsyncIterator["FakeDaemon"]:
        yield self


@asynccontextmanager
async def _thread_tools(
    daemon: FakeDaemon, ref_file: Path
) -> AsyncIterator[ClientSession]:
    """What the model in the interactive thread talks to."""

    from mobe.core.edge.api.mcp.entry import SessionRefFileProxy

    proxy = SessionRefFileProxy(StatelessDaemonProxy(daemon), ref_file, PENDING)
    server = create_mcp_server(proxy, actor=ACTOR, session_ref=PENDING, workflow_tools=True)
    async with (
        InMemoryTransport(server) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as client,
    ):
        await client.initialize()
        yield client


def _registered(daemon: FakeDaemon, ref_file: Path) -> None:
    daemon.current = THREAD_ID
    ref_file.write_text(THREAD_ID, encoding="utf-8")


async def test_interactive_thread_can_reply(tmp_path: Path) -> None:
    daemon, ref_file = FakeDaemon(), tmp_path / "ref"
    _registered(daemon, ref_file)

    async with _thread_tools(daemon, ref_file) as client:
        result = await client.call_tool(
            "harness_reply", {"messageId": "m-req", "summary": "done", "message": "ok"}
        )

    assert result.is_error is not True
    (method, params), = daemon.calls
    assert method == "message.reply"
    assert params["messageId"] == "m-req"
    assert params["summary"] == "done"
    assert params["actor"] == ACTOR
    assert params["sessionRef"] == THREAD_ID
    assert "m-req" not in daemon.rows


async def test_interactive_thread_can_read_body(tmp_path: Path) -> None:
    daemon, ref_file = FakeDaemon(), tmp_path / "ref"
    _registered(daemon, ref_file)

    async with _thread_tools(daemon, ref_file) as client:
        result = await client.call_tool("harness_read_body", {"messageId": "m-req"})

    assert result.is_error is not True
    assert result.structured_content["body"] == "do it"
    assert daemon.rows["m-req"]["fetched"] is True
    assert daemon.calls[0][1]["sessionRef"] == THREAD_ID


async def test_interactive_thread_can_ack(tmp_path: Path) -> None:
    daemon, ref_file = FakeDaemon(), tmp_path / "ref"
    _registered(daemon, ref_file)

    async with _thread_tools(daemon, ref_file) as client:
        closed = await client.call_tool("harness_ack", {"messageId": "m-fyi"})
        owed = await client.call_tool("harness_ack", {"messageId": "m-req"})

    assert closed.is_error is not True
    assert "m-fyi" not in daemon.rows
    assert owed.is_error is True
    assert "m-req" in daemon.rows


async def test_interactive_send_requires_summary(tmp_path: Path) -> None:
    daemon, ref_file = FakeDaemon(), tmp_path / "ref"
    _registered(daemon, ref_file)

    async with _thread_tools(daemon, ref_file) as client:
        missing = await client.call_tool(
            "harness_send", {"to": ["agent:a", "agent:b"], "message": "hi"}
        )
        sent = await client.call_tool(
            "harness_send",
            {"to": ["agent:a", "agent:b"], "summary": "s", "message": "hi"},
        )

    assert missing.is_error is True
    assert sent.is_error is not True
    (method, params), = daemon.calls
    assert method == "message.send"
    assert params["to"] == ["agent:a", "agent:b"]
    assert params["summary"] == "s"
    assert params["sessionRef"] == THREAD_ID


async def test_interactive_mcp_is_session_fenced(tmp_path: Path) -> None:
    daemon, ref_file = FakeDaemon(), tmp_path / "ref"

    async with _thread_tools(daemon, ref_file) as client:
        # sessionRef not yet published: the placeholder is signed and fenced.
        early = await client.call_tool("harness_ack", {"messageId": "m-fyi"})
        assert early.is_error is True
        assert ipc_errors.STALE_SESSION in early.content[0].text
        assert daemon.calls[0][1]["sessionRef"] == PENDING

        _registered(daemon, ref_file)
        ok = await client.call_tool("harness_ack", {"messageId": "m-fyi"})
        assert ok.is_error is not True

        # A newer TUI took the actor: the old server's calls are refused.
        daemon.current = "thread-newer"
        late = await client.call_tool("harness_ack", {"messageId": "m-req"})

    assert late.is_error is True
    assert ipc_errors.SESSION_SUPERSEDED in late.content[0].text


def test_interactive_config_args_carry_no_session_ref() -> None:
    """The file is the only late-bound identity input: actor stays fixed."""

    from mobe.core.edge.adapters.harness.codex.app_server import interactive_channel_config_args

    args = interactive_channel_config_args(
        actor=ACTOR,
        session_ref_file=Path("/tmp/x/ref"),
        mobe_home=Path("/tmp/h"),
        state_dir=Path("/tmp/h/state"),
    )
    assert args[0] == "-c"
    joined = " ".join(args)
    assert "MOBE_WORKER_SESSION_REF" not in joined


async def test_native_capabilities_are_backed_by_a_tool_call(tmp_path: Path) -> None:
    for capability in (Capability.PROACTIVE_SEND, Capability.TOOL_INJECTION):
        entry = support("codex", headless=False, capability=capability)
        assert entry is not None
        assert entry.level is SupportLevel.NATIVE
        assert entry.mechanism == "app_server"

    # The declaration is only true while the thread's reply path works.
    await test_interactive_thread_can_reply(tmp_path)


# Ruling 77: under ``-a never`` codex refuses every MCP tool call, so an
# interactive launch asks for ``on-request`` and refuses the policies that
# would silently disable the mobe tools.
