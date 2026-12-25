"""MCP tool error visibility across SDK 2.0 -> 2.2 error redaction."""

from __future__ import annotations

import asyncio
import errno
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import anyio
import pytest
from mcp.client._memory import InMemoryTransport
from mcp.client.session import ClientSession
from mcp.server.mcpserver.exceptions import ToolError

from mobe.core.edge.api.mcp import (
    DaemonDisconnected,
    DaemonRequestRejected,
    StatelessDaemonProxy,
    UnixDaemonConnectionFactory,
    create_mcp_server,
)
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import org_join_message
from mobe.kernel import ipc_errors, listen_local_ipc

pytestmark = pytest.mark.anyio

ACTOR = "agent:op:node-1:worker"
SESSION_REF = "session-1"


class _RaisingConnection:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        raise self._error


class _RaisingFactory:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[_RaisingConnection]:
        yield _RaisingConnection(self._error)


class _StubChannelAdapter:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def stale_error(self) -> dict[str, Any] | None:
        return None

    async def harness_ack(self, message_id: str) -> dict[str, Any]:
        raise self._error


class _SentinelBaseError(BaseException):
    pass


def _server_raising(
    error: BaseException, *, channel_adapter: Any | None = None
) -> Any:
    proxy = StatelessDaemonProxy(_RaisingFactory(error), reconnect_attempts=0)
    return create_mcp_server(
        proxy,
        actor=ACTOR,
        session_ref=SESSION_REF,
        channel_adapter=channel_adapter,
    )


async def _call_tool_text(
    server: Any, name: str, arguments: dict[str, Any]
) -> tuple[bool | None, str]:
    async with (
        InMemoryTransport(server) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as client,
    ):
        await client.initialize()
        result = await client.call_tool(name, arguments)
    return result.is_error, result.content[0].text


async def test_a_refused_space_join_tells_the_agent_which_commands_to_run(tmp_path: Path) -> None:
    directory, acl = str(uuid4()), str(uuid4())
    message = org_join_message(tmp_path, acl, f"group-{directory}-acl")
    refused = _server_raising(DaemonRequestRejected(ipc_errors.INVALID_ARGUMENT, message))

    is_error, text = await _call_tool_text(refused, "orgfs_join", {"spaceId": acl})

    assert is_error is True
    first, second = (f"mobe org fs space join {space}" for space in (directory, acl))
    assert 0 <= text.index(first) < text.index(second)
    assert "mobe org join <invitation link>" in text


async def test_daemon_error_code_stays_visible_over_mcp() -> None:
    """Daemon rejections, transient IPC errors, and disconnects reach the agent."""

    rejected = _server_raising(
        DaemonRequestRejected(
            ipc_errors.CONVERSATION_NOT_MEMBER,
            "the caller is not a member of this group",
        )
    )
    is_error, text = await _call_tool_text(
        rejected, "harness_read", {"conversationId": "g.demo"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool harness_read: "
        "CONVERSATION_NOT_MEMBER: the caller is not a member of this group"
    )

    body_refused = _server_raising(
        DaemonRequestRejected(
            ipc_errors.MESSAGE_BODY_UNAVAILABLE, "body unavailable"
        )
    )
    is_error, text = await _call_tool_text(
        body_refused, "harness_read_body", {"messageId": "m-1"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool harness_read_body: "
        "MESSAGE_BODY_UNAVAILABLE: body unavailable"
    )

    channel_refused = _server_raising(
        DaemonRequestRejected("UNUSED", "unused"),
        channel_adapter=_StubChannelAdapter(
            DaemonRequestRejected(ipc_errors.CALLER_NOT_AUTHORIZED, "denied")
        ),
    )
    is_error, text = await _call_tool_text(
        channel_refused, "harness_ack", {"messageId": "m-1"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool harness_ack: CALLER_NOT_AUTHORIZED: denied"
    )

    transient = _server_raising(
        ipc_errors.DaemonRestoringError("daemon is restoring")
    )
    is_error, text = await _call_tool_text(transient, "harness_whoami", {})
    assert is_error is True
    assert text == "Error executing tool harness_whoami: daemon is restoring"

    disconnected = _server_raising(
        DaemonDisconnected("daemon closed IPC before responding")
    )
    is_error, text = await _call_tool_text(disconnected, "harness_whoami", {})
    assert is_error is True
    assert text == (
        "Error executing tool harness_whoami: "
        "daemon closed IPC before responding"
    )


async def test_settle_owed_reports_terminal_content_refusal_once() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock, call

    from mobe.core.edge.api.mcp.channel.adapter import ClaudeChannelAdapter

    async def request(method, params, *, mutation):
        if method == "message.settle_hint":
            return {"hint": "ack"}
        assert method == "message.ack" and mutation
        code = {
            "content": ipc_errors.INBOX_CONTENT_INVALID,
            "unavailable": ipc_errors.MESSAGE_ACK_UNAVAILABLE,
            "unrelated": ipc_errors.CALLER_NOT_AUTHORIZED,
        }[params["messageId"]]
        raise DaemonRequestRejected(code, "ack refused")

    channel = SimpleNamespace(
        owed_settle={"content", "unavailable", "unrelated"},
        _call=AsyncMock(side_effect=request),
        watch=Mock(),
    )
    await ClaudeChannelAdapter.settle_owed(channel)
    assert channel.owed_settle == {"unrelated"}
    channel._call.reset_mock()
    await ClaudeChannelAdapter.settle_owed(channel)
    assert channel.owed_settle == {"unrelated"}
    assert channel._call.await_args_list == [
        call("message.settle_hint", {"messageId": "unrelated"}, mutation=False),
        call("message.ack", {"messageId": "unrelated"}, mutation=True),
    ]
    channel.watch.observe_rejection.assert_called_once_with(ipc_errors.INBOX_CONTENT_INVALID)


async def test_argument_error_and_tool_error_stay_visible_over_mcp() -> None:
    """Manual argument validation and explicit ToolError keep exact text."""

    server = _server_raising(DaemonDisconnected("unused"))

    is_error, text = await _call_tool_text(
        server, "harness_targets", {"kind": "channel_route"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool harness_targets: "
        "harness_targets kind must be agent or user"
    )

    is_error, text = await _call_tool_text(
        server, "harness_read", {"cursor": "c-1"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool harness_read: "
        "cursor, limit and mode page a conversation: pass conversationId"
    )

    pending = _server_raising(
        DaemonRequestRejected(
            ipc_errors.ORGFS_CONTENT_PENDING, "pending", {"version": "v1"}
        )
    )
    is_error, text = await _call_tool_text(
        pending, "orgfs_read", {"spaceId": "s-1", "node": "n-1"}
    )
    assert is_error is True
    assert text == (
        "Error executing tool orgfs_read: "
        f'{{"code":"{ipc_errors.ORGFS_CONTENT_PENDING}","data":{{"version":"v1"}}}}'
    )


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("internal secret /var/private/token=abc"),
        ValueError("unexpected internal parse token=xyz"),
        FileNotFoundError(
            errno.ENOENT, "No such file or directory", "/var/private/secret.txt"
        ),
    ],
)
async def test_unexpected_exception_is_not_converted_to_tool_error(
    exc: Exception,
) -> None:
    """Truly unexpected bugs must not be turned into ToolError by our wrapper."""

    server = _server_raising(exc)
    tool = server._tool_manager.get_tool("harness_whoami")
    assert tool is not None
    with pytest.raises(type(exc)) as caught:
        await tool.fn(ctx=None)
    assert caught.value is exc
    assert not isinstance(caught.value, ToolError)


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("internal secret /var/private/token=abc"),
        ValueError("unexpected internal parse token=xyz"),
        FileNotFoundError(
            errno.ENOENT, "No such file or directory", "/var/private/secret.txt"
        ),
    ],
)
async def test_unexpected_exception_shows_only_generic_text_over_mcp(
    exc: Exception,
) -> None:
    """Truly unexpected bugs reach the MCP client only as the generic text."""

    server = _server_raising(exc)
    is_error, text = await _call_tool_text(server, "harness_whoami", {})
    assert is_error is True
    assert text == "Error executing tool harness_whoami"
    assert "secret" not in text
    assert "/var/private" not in text
    assert "token=" not in text


class _CountingUnixFactory(UnixDaemonConnectionFactory):
    def __init__(self, socket_path: Path, *, timeout: float = 2.0) -> None:
        super().__init__(socket_path, timeout=timeout)
        self.attempts = 0

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[Any]:
        self.attempts += 1
        async with super().connect() as connection:
            yield connection


async def test_daemon_not_running_connect_errors_stay_visible_over_mcp() -> None:
    """Missing and un-listened daemon sockets keep exact OS error text with no extra retry."""

    with tempfile.TemporaryDirectory(prefix="mobe-mcp-") as tmpdir:
        missing = Path(tmpdir) / "missing.sock"
        missing_factory = _CountingUnixFactory(missing)
        missing_server = create_mcp_server(
            StatelessDaemonProxy(missing_factory),
            actor=ACTOR,
            session_ref=SESSION_REF,
        )
        is_error, text = await _call_tool_text(
            missing_server, "harness_whoami", {}
        )
        expected_missing = (
            "Error executing tool harness_whoami: "
            f"{FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))}"
        )
        assert is_error is True
        assert text == expected_missing
        assert missing_factory.attempts == 1

        stale = Path(tmpdir) / "stale.sock"
        listener = listen_local_ipc(stale)
        listener.close()
        assert stale.exists()
        stale_factory = _CountingUnixFactory(stale)
        stale_server = create_mcp_server(
            StatelessDaemonProxy(stale_factory),
            actor=ACTOR,
            session_ref=SESSION_REF,
        )
        is_error, text = await _call_tool_text(
            stale_server, "harness_whoami", {}
        )
        expected_refused = (
            "Error executing tool harness_whoami: "
            f"{ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))}"
        )
        assert is_error is True
        assert text == expected_refused
        assert stale_factory.attempts == 1


@pytest.mark.parametrize(
    "make_exc",
    [
        asyncio.CancelledError,
        lambda: anyio.get_cancelled_exc_class()(),
        lambda: _SentinelBaseError("base-sentinel"),
    ],
    ids=["asyncio_cancelled", "anyio_cancelled", "base_exception"],
)
async def test_cancellation_and_base_exception_pass_through_untouched(
    make_exc: Any,
) -> None:
    """Cancellation and BaseException propagate untouched from tool handlers."""

    exc = make_exc()
    server = _server_raising(exc)
    tool = server._tool_manager.get_tool("harness_whoami")
    assert tool is not None
    with pytest.raises(type(exc)) as caught:
        await tool.fn(ctx=None)
    assert caught.value is exc
