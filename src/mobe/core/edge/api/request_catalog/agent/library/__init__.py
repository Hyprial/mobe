"""An agent's library (资料库): declared ahead of its implementation (GUI rework C).

Decision notes (C-methods §2.6, owner #5, confirmed by the GUI rework line
2026-12-08):

- ``agent.library.list`` lists what an agent works from: files and folders
  in an OrgFS space or its workspace, and web links.  ``locator`` is the
  item's address in its ``source`` (a space path, a workspace path or a
  URL); what opening an item does is decided later, and the GUI does not
  render the library before the method is wired (owner #5).
- The agent is named by ``name`` like ``agent.cell.get``, and an unknown one
  is ``AGENT_NOT_FOUND``.  Attachments and voice (G-A3, G-B6) are not
  declared.
"""

from __future__ import annotations

from mobe.kernel import MethodError, ipc_errors

from ...daemon.declared import (
    AT_MS,
    CURSOR,
    INVALID_ERROR,
    LIMIT,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    obj,
    page,
    text,
)

ITEM = obj(
    id=STRING,
    title=text(200),
    kind={"enum": ["file", "link", "folder"]},
    source={"enum": ["orgfs", "workspace", "web"]},
    locator=text(2048, "A space path, a workspace path or a URL, by source."),
    updatedAtMs=AT_MS,
)
LIST_SPEC = declared_spec(
    "agent.library.list",
    "daemon.agent",
    obj("cursor", "limit", name=STRING, cursor=CURSOR, limit=LIMIT),
    page("items", ITEM),
    (INVALID_ERROR, UNAVAILABLE_ERROR, MethodError(ipc_errors.AGENT_NOT_FOUND, description="no agent has this name")),
    mutates=False,
    scope="agent-library",
)

SPECS = (LIST_SPEC,)
BINDINGS = declared_bindings(*SPECS)

__all__ = ["BINDINGS", "ITEM", "SPECS"]
