"""The agent directory notice port (design gui-polls-and-write-locks §A.3, #1543).

Every writer whose write can change an ``agent.list`` row reports through this
port after the write, naming the agent when it knows it and ``None`` otherwise.
The owner, ``AgentDirectoryRevision`` in ``core/app/composition/views.py``, is
injected by the ``core/app`` composition root; writers in ``core/domain`` and
``core/runtime`` depend on this port only.  A notice must stay cheap and
non-blocking: it may be called inside an actor turn or under the writer's lock.
"""

from __future__ import annotations

from typing import Protocol

__all__ = ["AgentDirectoryNotice", "ignore_agent_directory_notice"]


class AgentDirectoryNotice(Protocol):
    def __call__(self, actor: str | None = None) -> None: ...


def ignore_agent_directory_notice(actor: str | None = None) -> None:
    """The default for writers built without a composition root."""
