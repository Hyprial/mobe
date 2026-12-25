"""Stateless, reconnecting daemon proxy used by MCP tools.

``_REPEATABLE_MUTATIONS`` alone decides which writes may be sent a second time
after a lost answer (#1672).  Each entry names why the daemon does the work
once.  A write that is not listed is sent once: add it only with code in the
daemon that recognises the repeat, or that makes the repeat change nothing.
The lookup is a table and not a comparison, because the method-registration
gate reads a comparison on ``method`` as daemon router dispatch.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from mobe.core.edge.api.mcp.api  import (
    DaemonConnectionFactory,
    DaemonDisconnected,
    DaemonOutcomeUnknown,
)
from mobe.kernel import IPC_MESSAGE_READ_BODY, DirectSendKey, ipc_errors

_REPEATABLE_MUTATIONS = {
    "message.send": "the request id is the idempotency key",
    "message.reply": "the reply id and key derive from the message id",
    "message.ack": "a settled message is acknowledged again without effect",
    IPC_MESSAGE_READ_BODY: "a fetched message returns the same body",
    "agent.member.turn.started": "a known report returns its stored start",
    "agent.member.turn.ended": "ended reports return their stored end",
    "workflow.complete": "the accepted outcome is replayed",
    "workflow.fail": "the receipt of the workflow request is returned",
    "orgfs.join": "running joins are shared and a joined space is returned",
}


class StatelessDaemonProxy:
    """Run every tool call against a fresh daemon connection.

    A lost answer does not tell whether the daemon ran the call, and a slow
    call may still be running.  Reads and the mutations in
    ``_REPEATABLE_MUTATIONS`` are sent once more; a mutation keeps its request
    ID, but the daemon uses that ID as an idempotency key for ``message.send``
    only and does not deduplicate requests in general.  Every other mutation
    is sent once and raises ``DaemonOutcomeUnknown``.
    """

    def __init__(
        self, factory: DaemonConnectionFactory, *, reconnect_attempts: int = 1
    ) -> None:
        if reconnect_attempts < 0:
            raise ValueError("reconnect_attempts must not be negative")
        self._factory = factory
        self._reconnect_attempts = reconnect_attempts

    async def call(
        self,
        *,
        actor: str,
        session_ref: str,
        method: str,
        params: dict[str, Any],
        mutation: bool,
    ) -> dict[str, Any]:
        request = {
            **params,
            "actor": actor,
            "sessionRef": session_ref,
        }
        request_id = DirectSendKey.request_id(method, request, str(uuid4())) if mutation else None
        repeatable = not mutation or _REPEATABLE_MUTATIONS.get(method) is not None
        for attempt in range(self._reconnect_attempts + 1):
            try:
                async with self._factory.connect() as connection:
                    return await connection.request(
                        method, request, request_id=request_id
                    )
            except (DaemonDisconnected, ipc_errors.IpcTimeoutError) as error:
                if not repeatable:
                    raise DaemonOutcomeUnknown(method) from error
                if (
                    not isinstance(error, DaemonDisconnected)
                    or attempt >= self._reconnect_attempts
                ):
                    raise
        raise AssertionError("unreachable reconnect loop")
