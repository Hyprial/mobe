"""Agents as cells: one ``agent`` cell per local agent (design §2, S3).

Decision notes (phase A, S3):

- The agent cell is the subject cell of the agent's ``a.`` id, so its id is
  exactly ``Agent.cell_id`` (identity owns the derivation; this module checks
  it and refuses a drift rather than minting a second id).
- Today an agent is a single harness: the cell has one member, the agent
  URI, with role ``harness``.
- Scope is every live org directory space.
- Only agents whose owner is the runtime's writer are registered: phase A
  authors cells as the local owner only (plan Q10).  An agent's owner is a
  username, so it is compared with ``identity.writer`` (``user:<username>``),
  never with the uid authority (contract OC0 §1.6).  Each skipped agent is
  logged (``cell.agent_skipped``) when a logger is given, so a drift between
  the agent's owner form and the OrgFS author form is visible.
- Agents are read duck-typed (``agent_id``, ``cell_id``, ``uri``, ``actor``,
  ``owner``) so the daemon does not import the identity implementation.

Decision notes (#2992, attach removed):

- Every local agent is supervised by the daemon.  An agent that an earlier
  version registered with ``mobe agent attach`` keeps its record, ids, inbox
  and history, and waits for the user to start it: ``attached_earlier`` reads
  that from its record, and nothing else may launch it
  (``refuse_before_first_start``; restore, wake and the member facts ask too).
- Pre-removal ``attach`` never stored an external PID, terminal id or session
  id, so the daemon cannot probe an arbitrary external process.  By explicit
  handover contract (#2992 + #2986), the local operator is responsible for
  stopping any legacy external process before invoking the first explicit
  ``mobe agent start``; live session handover with process checks belongs to
  ``adopt`` (#2984).
- Under the default ``MOBE_SENDER_AUTH_MODE=enforce`` (with ``onBehalfOf``
  retired by #3027 and ``interactive_sessions`` deleted by S9), an
  unauthenticated external caller claiming the agent URI is refused with
  ``SENDER_NOT_AUTHENTICATED`` both before and after the first start.  Under
  the explicit non-default ``MOBE_SENDER_AUTH_MODE=observe`` (#3010),
  unauthenticated writes are logged (``send.sender_unauthenticated``) rather
  than blocked, so operators on ``observe`` must stop legacy external processes
  first.
- The first start by the user (``begin_supervision``) turns the record's
  ``custody`` from ``external`` into ``daemon`` via compare-and-swap before
  ``agent.create`` and ``lifecycle.start`` run.  The earlier version reads
  that value as an ordinary agent too, so the two never write the cell back
  and forth.  If that first lifecycle launch then fails before a harness is
  established, ``custody=daemon`` persists (one-way, not rolled back), no
  running harness or desired-state row is recorded, the registrar repairs
  the cell, and a later ``mobe agent start`` retries idempotently.
- Until then the cell is left as it is; an ``agent.custody`` param in it means
  nothing.  After it, ``register_agents`` drops the param and adds the member.
  Only the device that holds that record does so (``owes_repair``), so an
  ordinary agent's own param of that name is never touched, and an interrupted
  or refused write is owed until it succeeds, across restarts too.
- ``custody`` stays a reserved capability of ``agent.create``.

Decision notes (UA1b, 2026-11-18; UA4, 2026-11-19):

- Each machine's user agent is an independent agent with its own ``a.`` id,
  hence its own agent cell; merging the instances after an OrgFS link is
  future work.  Its cell spec has no member because no harness speaks for
  the owner.  Its members (the owner's client surfaces) are a later slice.
  The scope is the org's, like every agent cell.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

from mobe.core.domain.cells.model import Cell, CellBinding, CellError, CellMember, CellScope
from mobe.core.domain.cells.ports import CellRuntimePort, CellSpec
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, subject_cell_id

CUSTODY_CAPABILITY = "custody"
CUSTODY_EXTERNAL = "external"
CUSTODY_DAEMON = "daemon"
EARLIER_CUSTODY_PARAM = "agent.custody"
HARNESS_ROLE = "harness"
SWAP_ATTEMPTS = 16


def _custody(agent: Any) -> Any:
    facts = getattr(agent, "capabilities", None)
    return facts.get(CUSTODY_CAPABILITY) if hasattr(facts, "get") else None


def attached_earlier(agent: Any) -> bool:
    """Whether an earlier version attached *agent* and the user has not started it since."""

    return _custody(agent) == CUSTODY_EXTERNAL


def refuse_before_first_start(agent: Any) -> None:
    """Refuse to launch or bind an agent attached earlier unless the user starts it."""

    if attached_earlier(agent):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"agent {agent.actor!r} was attached by an earlier version and has not been started "
            "since; start it with 'mobe agent start'",
        )


def begin_supervision(agents: Any, agent: Any) -> bool:
    """The user starts *agent*: from here its record is an ordinary one; False if it already was."""

    current = agent
    for _ in range(SWAP_ATTEMPTS):
        if not attached_earlier(current):
            return current is not agent
        facts = {key: value for key, value in current.capabilities.items() if key != "attached"}
        if agents.compare_and_swap(
            current, replace(current, capabilities={**facts, CUSTODY_CAPABILITY: CUSTODY_DAEMON})
        ):
            return True
        current = agents.get(agent.actor)
    raise DaemonRequestError(
        ipc_errors.AGENT_VERSION_CONFLICT, f"agent {agent.actor!r} kept changing; start it again"
    )


def owes_repair(agent: Any, cell: Cell | None) -> bool:
    """Whether *cell* still says what the earlier version wrote for *agent*, started since."""

    return (
        cell is not None
        and not cell.retired
        and _custody(agent) == CUSTODY_DAEMON
        and cell.param(EARLIER_CUSTODY_PARAM) == CUSTODY_EXTERNAL
    )


def require_agent_cell(runtime: Any, agent: Any) -> Cell:
    if runtime is None:
        raise DaemonRequestError(
            ipc_errors.DAEMON_ERROR, "cell runtime is unavailable"
        )
    cell = runtime.lookup(agent.cell_id)
    if cell is None:
        raise DaemonRequestError(
            ipc_errors.DAEMON_ERROR, f"cell {agent.cell_id} is not loaded"
        )
    if cell.kind != "agent":
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"cell {cell.cell_id} has kind {cell.kind!r}; expected 'agent'",
        )
    if cell.retired:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"cell {cell.cell_id} is retired and cannot be accessed",
        )
    agent_id = getattr(agent, "agent_id", None)
    if not isinstance(agent_id, str) or not agent_id:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"agent {getattr(agent, 'actor', '')!r} is missing a valid agent_id",
        )
    expected_cell_id = subject_cell_id("agent", agent_id)
    if cell.cell_id != expected_cell_id:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"cell {cell.cell_id} does not match subject cell {expected_cell_id} for agent {agent_id!r}",
        )
    expected_binding = CellBinding.subject(agent_id)
    if cell.binding != expected_binding:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"cell {cell.cell_id} binding does not match subject({agent_id!r})",
        )
    local_authority = getattr(getattr(runtime, "identity", None), "authority", None)
    if isinstance(local_authority, str) and local_authority and cell.authority != local_authority:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"cell {cell.cell_id} has authority {cell.authority!r}; expected {local_authority!r}",
        )
    return cell


def is_user_agent_cell(agent: Any, cell: Cell) -> bool:
    from mobe.core.domain.cells.user_agent.naming import USER_AGENT_TEMPLATE, is_user_agent

    return is_user_agent(agent) or cell.param("agent.template") == USER_AGENT_TEMPLATE


def owned_harness_members(runtime, agents, owner):
    """Read the current harness member identities of the owner's local agent cells."""
    from mobe.core.domain.cells.structure import parse_structure

    for agent in agents:
        if agent.owner == owner:
            cell = require_agent_cell(runtime, agent)
            if not is_user_agent_cell(agent, cell):
                for member in parse_structure(cell).harness_members:
                    yield agent.agent_id, member.name


def agent_cell_spec(agent: Any) -> CellSpec:
    """The ``agent`` cell spec of one agent record."""

    from mobe.core.domain.cells.user_agent.naming import is_user_agent

    members = () if is_user_agent(agent) else (CellMember(agent.uri, HARNESS_ROLE),)
    params = {}
    if device := getattr(agent, "machine", None):
        params["agent.device"] = device
    return CellSpec(
        kind="agent",
        binding=CellBinding.subject(agent.agent_id),
        scope=CellScope.of_org(),
        name=agent.actor,
        members=members,
        params=params,
    )


def refuse_foreign_owner_launch(agent: Any, owner: str) -> None:
    """Refuse a daemon launch or harness binding for a foreign-owner agent."""

    if agent is None or canonical_user_uri(agent.owner) == canonical_user_uri(owner):
        return
    raise DaemonRequestError(
        ipc_errors.INVALID_ARGUMENT,
        f"agent {agent.actor!r} belongs to foreign owner {agent.owner!r} and cannot run on this daemon",
    )


def refuse_agent_create(agent: Any, capabilities: Any, *, owner: str, harness: Any = None) -> None:
    """The guards of ``agent.create``; *agent* is the record already under the name, or None.

    A new agent may carry neither the ``template: user`` fact, which only the
    daemon's user agent ensure writes (UA1b), nor ``custody``.
    """

    from mobe.core.domain.cells.user_agent.naming import refuse_user_template_capability

    if agent is None:
        refuse_user_template_capability(capabilities)
        if hasattr(capabilities, "get") and CUSTODY_CAPABILITY in capabilities:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, f"capability {CUSTODY_CAPABILITY!r} is reserved"
            )
        return
    refuse_foreign_owner_launch(agent, owner)
    if harness:
        refuse_before_first_start(agent)


def _repaired(runtime: CellRuntimePort, agent: Any, cell: Cell) -> Cell:
    if not owes_repair(agent, cell):
        return cell
    params = {key: cell.param(key) for key in cell.params if key != EARLIER_CUSTODY_PARAM}
    members = {*cell.members, *agent_cell_spec(agent).members}
    return runtime.update(
        cell.cell_id, members=tuple(sorted(members)), params=params, expect_revision=cell.revision,
    )


def repaired_detached_cell_valid(agent: Any, cell: Cell, member: str) -> bool:
    """Whether *cell* after adding *agent*'s own harness member passes Cell structure checks."""
    from mobe.core.domain.cells.structure import parse_structure

    if (
        cell.retired
        or is_user_agent_cell(agent, cell)
        or cell.param(EARLIER_CUSTODY_PARAM) != CUSTODY_EXTERNAL
        or any(row.ref == member and row.role == HARNESS_ROLE for row in cell.members)
    ):
        return False
    params = {key: cell.param(key) for key in cell.params if key != EARLIER_CUSTODY_PARAM}
    members = tuple(sorted({*cell.members, *agent_cell_spec(agent).members}))
    try:
        projected = replace(cell, members=members, params=params)
        structure = parse_structure(projected)
    except Exception:
        return False
    return not structure.problems and any(
        row.name == member and row.role == HARNESS_ROLE for row in structure.members
    )


def register_agents(
    runtime: CellRuntimePort,
    agents: Iterable[Any],
    *,
    logger: Callable[..., None] | None = None,
) -> tuple[Cell, ...]:
    """Ensure the agent cell of every agent the runtime's writer owns."""

    writer = runtime.identity.writer
    registered: list[Cell] = []
    for agent in agents:
        if canonical_user_uri(agent.owner) != writer:
            if logger is not None:
                try:
                    logger("info", "cells", "cell.agent_skipped", agent=agent.uri,
                           reason="owner-mismatch")
                except Exception:  # noqa: BLE001 - logging never breaks registration
                    pass
            continue
        cell = _repaired(runtime, agent, runtime.ensure(agent_cell_spec(agent)))
        if cell.cell_id != agent.cell_id:
            raise CellError("id-mismatch", f"agent {agent.uri} cell id drifted")
        device = getattr(agent, "machine", None)
        if device and cell.param("agent.device") != device:
            current = {key: cell.param(key) for key in cell.params}
            cell = runtime.update(
                cell.cell_id, params={**current, "agent.device": device}, expect_revision=cell.revision,
            )
        registered.append(cell)
    return tuple(registered)


__all__ = [
    "is_user_agent_cell", "owned_harness_members", "require_agent_cell",
    "HARNESS_ROLE",
    "agent_cell_spec",
    "attached_earlier",
    "begin_supervision",
    "owes_repair",
    "refuse_agent_create",
    "refuse_before_first_start",
    "refuse_foreign_owner_launch",
    "register_agents",
    "repaired_detached_cell_valid",
]
