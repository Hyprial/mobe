"""A write whose answer was lost runs once, over a real socket and real handlers (#1672).

The daemon side is a real ``DaemonApplication`` that serves accepted local
IPC connections with its own ``_serve_client``.  Only the first answer is
lost, after the handler has produced it: ``close`` drops the connection
without writing the answer, ``late`` holds it until the client has given up.
Only the first attempt of a ``late`` client has a short limit, so a slow
machine cannot lose the second answer too.  Every wait is on an event, so no
test depends on a sleep.
"""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp.client._memory import InMemoryTransport
from mcp.client.session import ClientSession

from mobe.core.edge.api.mcp import (
    DaemonDisconnected,
    DaemonRequestRejected,
    StatelessDaemonProxy,
    UnixDaemonConnectionFactory,
    create_mcp_server,
)
from mobe.kernel import ipc_errors, listen_local_ipc
from tests.daemon.path_authz.test_send_gate import ACTOR, SESSION, gated as gated
from tests.support.runtime._owned_applications import owned_applications as owned_applications

pytestmark = pytest.mark.anyio

_WAIT_SECONDS = 20.0
_CLIENT_TIMEOUT_SECONDS = 0.5


class _Stream:
    """One accepted connection whose answer the rig may lose."""

    def __init__(self, inner: Any, rig: _LossyDaemon) -> None:
        self._inner = inner
        self._rig = rig

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __enter__(self) -> _Stream:
        self._inner.__enter__()
        return self

    def __exit__(self, *error: object) -> None:
        self._inner.__exit__(*error)

    def send_response(self, data: bytes, **options: Any) -> bool:
        if self._rig.take_loss():
            if self._rig.loss == "close":
                return False
            assert self._rig.client_gave_up.wait(_WAIT_SECONDS)
        return self._inner.send_response(data, **options)


class _LossyDaemon:
    """Serve one application on a local socket and lose its first answer."""

    def __init__(self, app: Any, socket_path: Path, loss: str) -> None:
        self.app = app
        self.loss = loss
        self.socket_path = socket_path
        self.client_gave_up = threading.Event()
        self.executions: list[str] = []
        self.request_ids: list[object] = []
        self._changed = threading.Condition()
        self._losses_left = 1
        self._stopped = threading.Event()
        self._threads: list[threading.Thread] = []
        self._respond = app._response
        self._listener = listen_local_ipc(socket_path)
        self._listener.settimeout(0.05)
        app._response = self._run
        self._start(self._accept)

    def _start(self, target: Any, *args: Any) -> None:
        thread = threading.Thread(target=target, args=args, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _accept(self) -> None:
        while not self._stopped.is_set():
            try:
                stream, _peer = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self._start(self.app._serve_client, _Stream(stream, self))

    def _run(self, line: bytes) -> dict[str, Any]:
        answer = self._respond(line)
        request = json.loads(line)
        with self._changed:
            self.executions.append(request["method"])
            self.request_ids.append(request["id"])
            self._changed.notify_all()
        return answer

    def take_loss(self) -> bool:
        with self._changed:
            lost, self._losses_left = self._losses_left > 0, 0
            return lost

    def settled(self, requests: int) -> list[str]:
        """The executions once every request the client sent has run."""

        with self._changed:
            assert self._changed.wait_for(
                lambda: len(self.executions) >= requests, _WAIT_SECONDS
            )
            return list(self.executions)

    def close(self) -> None:
        self.client_gave_up.set()
        self._stopped.set()
        for thread in self._threads:
            thread.join(_WAIT_SECONDS)
            assert not thread.is_alive()
        self._listener.close()
        self.app._response = self._respond


class _Connections(UnixDaemonConnectionFactory):
    """Count the requests of the client and tell the daemon when one ended."""

    def __init__(self, daemon: _LossyDaemon) -> None:
        super().__init__(daemon.socket_path, timeout=_WAIT_SECONDS)
        self.requests = 0
        self._daemon = daemon

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[Any]:
        self.requests += 1
        gives_up = self._daemon.loss == "late" and self.requests == 1
        self.timeout = _CLIENT_TIMEOUT_SECONDS if gives_up else _WAIT_SECONDS
        try:
            async with super().connect() as connection:
                yield connection
        finally:
            self._daemon.client_gave_up.set()


@pytest.fixture(params=["close", "late"])
def lossy(gated: dict[str, Any], request: pytest.FixtureRequest) -> Iterator[Any]:
    with tempfile.TemporaryDirectory(prefix="lost-") as directory:
        daemon = _LossyDaemon(gated["app"], Path(directory) / "d.sock", request.param)
        try:
            yield daemon
        finally:
            daemon.close()


async def _call_tool(factory: _Connections, name: str, arguments: dict[str, Any]) -> Any:
    server = create_mcp_server(
        StatelessDaemonProxy(factory), actor=ACTOR, session_ref=SESSION, workflow_tools=True
    )
    async with (
        InMemoryTransport(server) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as client,
    ):
        await client.initialize()
        return await client.call_tool(name, arguments)


def _outcome_unknown(result: Any, tool: str) -> dict[str, Any]:
    text = result.content[0].text
    prefix = f"Error executing tool {tool}: "
    assert result.is_error is True, text
    assert text.startswith(prefix + "{"), text
    return json.loads(text.removeprefix(prefix))


@pytest.mark.parametrize(
    "tool, method, check",
    [
        ("orgfs_create", "orgfs.create", "orgfs_spaces"),
        ("orgfs_write", "orgfs.write", "orgfs_read"),
        ("orgfs_import", "orgfs.import", "orgfs_stat"),
        ("orgfs_move", "orgfs.move", "orgfs_ls on the source and destination directories"),
    ],
)
async def test_an_orgfs_write_whose_answer_was_lost_runs_once(
    gated: dict[str, Any], lossy: _LossyDaemon, tool: str, method: str, check: str
) -> None:
    fs = gated["app"]._require_orgfs_runtime().facade
    space = fs.create_space("lost").space_id
    fs.write_text(space, "old.md", "moved")
    source = gated["repo"] / "source.bin"
    source.write_bytes(b"imported")
    arguments = {
        "orgfs.create": {"name": "created"},
        "orgfs.write": {"spaceId": space, "node": "new.md", "text": "written"},
        "orgfs.import": {"spaceId": space, "node": "new.bin", "source": str(source)},
        "orgfs.move": {"spaceId": space, "sourcePath": "old.md", "destinationPath": "new.md"},
    }[method]
    connections = _Connections(lossy)

    result = await _call_tool(connections, tool, arguments)

    assert lossy.settled(connections.requests) == [method]
    assert _outcome_unknown(result, tool) == {
        "code": ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        "data": {"commitState": "unknown"},
        "message": f"The OrgFS write outcome is unknown. Check with {check}.",
    }
    names = sorted(node.name for node in fs.listdir(space, ""))
    assert names == {
        "orgfs.create": ["old.md"],
        "orgfs.write": ["new.md", "old.md"],
        "orgfs.import": ["new.bin", "old.md"],
        "orgfs.move": ["new.md"],
    }[method]
    created = [info for info in fs.spaces() if info.name == "created"]
    assert len(created) == (method == "orgfs.create")


@pytest.mark.parametrize(
    "tool, arguments, check",
    [
        ("orgfs_mkdir", {"path": "d"}, "orgfs_stat"),
        ("orgfs_remove", {"node": "n"}, "orgfs_trash"),
        (
            "orgfs_remove",
            {"node": "n", "permanent": True},
            "orgfs_stat (unknown-doc means the node was removed)",
        ),
        ("orgfs_restore", {"node": "n"}, "orgfs_stat"),
        ("orgfs_invite", {"user": "user:reader"}, "orgfs_members"),
        ("orgfs_remove_member", {"user": "user:reader"}, "orgfs_members"),
    ],
)
async def test_the_other_orgfs_writes_are_sent_once_and_name_their_check(
    lossy: _LossyDaemon, tool: str, arguments: dict[str, Any], check: str
) -> None:
    connections = _Connections(lossy)
    result = await _call_tool(connections, tool, {"spaceId": "space-1", **arguments})
    assert len(lossy.settled(connections.requests)) == 1
    answer = _outcome_unknown(result, tool)
    assert answer["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert answer["data"] == {"commitState": "unknown"}
    assert answer["message"].endswith(f"Check with {check}.")


@pytest.mark.parametrize(
    "tool, method, arguments",
    [
        (
            "orgfs_export",
            "orgfs.export",
            {"spaceId": "space-1", "node": "n", "destination": "/nowhere/n"},
        ),
        (
            "harness_admit_member",
            "conversations.members.add",
            {"messageId": "0" * 32, "conversationId": "g.demo"},
        ),
    ],
)
async def test_a_write_without_a_check_says_only_that_its_outcome_is_unknown(
    lossy: _LossyDaemon, tool: str, method: str, arguments: dict[str, Any]
) -> None:
    connections = _Connections(lossy)
    result = await _call_tool(connections, tool, arguments)
    assert lossy.settled(connections.requests) == [method]
    assert result.is_error is True
    assert result.content[0].text == (
        f"Error executing tool {tool}: {ipc_errors.SUBMIT_OUTCOME_UNKNOWN}: "
        f"the answer to {method} was lost, so its outcome is unknown; it was not sent again"
    )


async def _lose_one_answer(
    lossy: _LossyDaemon, method: str, *, mutation: bool
) -> tuple[_Connections, BaseException | None]:
    connections = _Connections(lossy)
    try:
        await StatelessDaemonProxy(connections).call(
            actor=ACTOR, session_ref=SESSION, method=method, params={}, mutation=mutation
        )
    except Exception as error:  # noqa: BLE001 - the caller inspects the failure
        return connections, error
    return connections, None


@pytest.mark.parametrize(
    "method, refusal",
    [
        ("message.send", ipc_errors.SUMMARY_REQUIRED),
        ("message.reply", ipc_errors.SUMMARY_REQUIRED),
        ("message.ack", ipc_errors.INVALID_ARGUMENT),
        ("message.read_body", ipc_errors.INVALID_ARGUMENT),
        ("agent.member.turn.started", ipc_errors.METHOD_NOT_FOUND),
        ("agent.member.turn.ended", ipc_errors.METHOD_NOT_FOUND),
        ("workflow.complete", ipc_errors.WORKFLOW_UNAVAILABLE),
        ("workflow.fail", ipc_errors.WORKFLOW_UNAVAILABLE),
        ("orgfs.join", ipc_errors.INVALID_ARGUMENT),
    ],
)
async def test_a_call_the_daemon_recognises_is_sent_again_with_its_request_id(
    lossy: _LossyDaemon, method: str, refusal: str
) -> None:
    """The second answer arrives.  It is a refusal in every case.

    The arguments are empty, and this daemon runs no workflow service and does
    not serve the turn reports, which go to a member channel.
    """

    connections, error = await _lose_one_answer(lossy, method, mutation=True)
    assert lossy.settled(connections.requests) == [method] * 2
    assert lossy.request_ids[0] == lossy.request_ids[1] is not None
    assert isinstance(error, DaemonRequestRejected), repr(error)
    assert error.code == refusal


async def test_a_read_is_sent_again(lossy: _LossyDaemon) -> None:
    lossy.app._require_orgfs_runtime()
    connections, error = await _lose_one_answer(lossy, "orgfs.spaces", mutation=False)
    assert lossy.settled(connections.requests) == ["orgfs.spaces"] * 2
    assert error is None, repr(error)


async def test_an_unlisted_mutation_is_not_sent_again(lossy: _LossyDaemon) -> None:
    connections, error = await _lose_one_answer(lossy, "example.new_write", mutation=True)
    assert lossy.settled(connections.requests) == ["example.new_write"]
    assert isinstance(error, DaemonDisconnected)
    assert "outcome is unknown" in str(error)


@pytest.mark.parametrize("mutation, expected", [(True, DaemonDisconnected), (False, ipc_errors.IpcTimeoutError)])
async def test_a_timeout_answer_of_the_daemon_is_a_lost_answer_for_a_write(
    mutation: bool, expected: type[Exception]
) -> None:
    requests: list[str] = []

    class TimedOut:
        @asynccontextmanager
        async def connect(self) -> AsyncIterator[Any]:
            yield self

        async def request(self, method: str, _params: Any, *, request_id: Any = None) -> Any:
            requests.append(method)
            raise ipc_errors.IpcTimeoutError("the daemon did not finish in time")

    with pytest.raises(expected):
        await StatelessDaemonProxy(TimedOut()).call(
            actor=ACTOR, session_ref=SESSION, method="orgfs.mkdir", params={}, mutation=mutation
        )
    assert requests == ["orgfs.mkdir"]
