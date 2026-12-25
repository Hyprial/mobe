"""Register every local agent as a cell once the cell runtime composes (S3).

Decision notes (phase A final integration, acceptance open issue for S3):

- ``register_agents`` had no production caller, so no agent cell existed
  unless an owner hand-wrote its document.  ``attach_agent_cells`` is called
  by ``cell_runtime(app)`` right after a runtime is published; it never
  composes the runtime itself, so a daemon boot still performs no cell write
  until a consumer asks for a cell.
- Three triggers: the attach itself (every agent existing at composition), the
  agent directory's ``on_mutation`` port (the agents an event names, on the
  agent actor thread after its projection moved), and the runtime's
  ``on_cells_changed`` hook (the agents whose cell was replaced).
- The reconcile reads only the in-memory agent projection
  (``app.agents.list()``) and calls ``CellRuntime.ensure``, which commits to
  the local cell cache and kicks the runtime thread; OrgFS is reached only
  by that thread.  OrgFS being down therefore never slows or fails agent
  creation or messaging: the cell stays dirty and is flushed on return.
- Each agent is handled once per runtime and record state: registered,
  skipped (an owner the runtime's author is not, logged ``cell.agent_skipped``
  once by ``register_agents``) or refused.  A raising directory or ensure is
  logged ``cell.agent_registration_failed`` and retried; a refused agent is
  not retried until its record changes.  A registered agent whose cell is
  retired gets a live cell again at the next revision: the registry decides
  whether an agent exists (#1688).
- An app without an agent directory (test doubles) is left alone.
- Phase B (S8): the registrar remembers, per cell id, the last
  ``registration_key(agent)`` it handled and its outcome, replacing the
  entry on every change (review fix: a set of keys made the second attach
  or detach of an agent look handled forever).  An external agent's key
  carries its attachment state, so every flip is reconciled, including one
  recorded while no runtime was composed (OrgFS down).
- An external agent whose cell was recorded is also checked against the
  live cell on each trigger (``cell_matches``), so a membership written from
  a stale record snapshot, or edited by hand, is put back to the record.
  The record is the authority for an external agent cell's membership.
- Outcomes: ``recorded``; ``skipped`` (owner is not the runtime author,
  phase A rule); ``refused`` (a permanent ``CellError``, for
  example a cell of another authority: not retried until the record changes);
  ``deferred`` (stale revision, unreadable registry or unexpected failure).  A deferred
  outcome schedules a retry timer (``RETRY_BASE_S`` doubling to
  ``RETRY_MAX_S``), so healing never waits for a daemon restart or for an
  unrelated trigger; ``detach`` cancels it.
- ``settle(actor)`` is the attach/detach handlers' path: it reads the agent
  record fresh and reconciles it under the registrar's lock, so a handler
  and the triggers never interleave cell writes from different snapshots.
  The lock never waits on the agent actor: ``get``/``list`` read the
  in-memory projection.

Decision notes (phase B, S10; Allen 2026-11-03 "squire is an ordinary agent"):

- An agent's role is cell data.  After its agent cell is ensured, the
  registrar seeds the cell params of the agent's template
  (``agent_templates.template_cell_params``): only keys the cell does not
  hold yet, through ``CellRuntimePort.update``, so an owner edit of the role
  is never overwritten and a plain agent's cell is untouched.  The seed is a
  local cache commit like ``ensure``; OrgFS is reached only by the runtime
  thread.
- Merge note (S8 onto S10): the seed runs inside ``_register`` right after
  ``register_agents``, so ``reconcile`` and ``settle`` both seed, a seed
  failure takes the same recorded/refused/deferred outcome as the ensure,
  and ``settle`` answers the post-seed revision.

Decision notes (I6-5a last step, ruling §13.1.5, coordinator decision A):

- The registrar seeds the ``managed-worker`` template rules into
  ``cell.members.<m>.allow``/``deny`` of each harness member that declares
  neither and whose harness resolves to ``claude`` (the document's ``kind``,
  else the local launch facts, else the harness a launch names).  The write
  merges into ``cell.members`` (``kind``/``model`` and other members kept)
  under ``expect_revision``; a stale revision defers and retries like the
  ensure.  A document with structure problems is never written to.  Other
  harnesses are not seeded: their launch has no policy mapping.
- ``_current`` also asks whether such a member is still unseeded, so an
  agent registered before its harness was known is seeded once it is.
- ``seed_launch_policy`` is ``lifecycle.start``'s hook (``agent.start``,
  routine and teleport launches; boot restore resumes its operation without
  it), called after the record exists and before the launch.  Launching a
  claude member is a consumer asking for its cell, so it composes the runtime
  if needed like any other consumer, seeds under the registrar's lock and
  waits at most ``SEED_WAIT_S`` on a daemon thread; a timeout or failure is
  logged and the start proceeds with the document as it is.  It never raises.

Decision notes (KP-235, t1rd 2026-12-07):

- A mutation reconciles only the agent it names (``reconcile_changed``).
  The listener runs on the agent actor thread, and the full pass read launch
  facts (desired state, model binding) for every agent, each read itself
  linear in the agent count.  Measured on an isolated daemon with fake
  codex members started one at a time: one mutation's reconcile took 16 ms
  at 8 members and 534 ms at 64, about 8 mutations per ``agent start``, so
  at 64 members 4.8 s of the 4.0 s CLI start and its create went to it, and
  86 s of the 120 s spent in 64 starts.
- A named agent that is gone is left alone: nothing is registered for it.

Decision notes (#1665, docs/design/group-share-incremental-2026-12-21.md §4):

- ``reconcile_changed`` receives every actor an event affects and whether it
  changed anything.  Unchanged events are ignored here, at the registrar's own
  subscription: other readers of the same events still need them.
- A full pass runs only at attach, when the directory's agent set moved and no
  event named the agents (a migration landing), when a changed event names
  nobody (a defect of that event), and to repay a failed directory read.  The
  directory counts each agent added or removed; the registrar compares that
  count with the changes the named agents explain (``_moved``).
- Every full pass after the attach that finds an agent needing registration is
  counted in ``fallbacks`` and logged ``cell.reconcile_fallback_found`` with
  its source; a changed event that names nobody is counted always.  An agent
  created while the cell runtime thread is notifying may be found by that
  thread first, so a rare ``agent-set`` count is not by itself a missed event.
- ``cells_changed`` replaces the ``on_index`` full pass.  It compares the
  content of each changed cell with the content its last settled reconcile
  ended on, so the registrar's own writes wake nothing.  Revisions are not
  compared: a replica of the same revision with a later time can win with
  other content.
- Retries repeat only what is owed: the deferred agents, or one full pass
  after a failed directory read.  A newly deferred agent restarts the backoff.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from mobe.core.domain.cells.agent_templates import template_cell_params
from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import Cell, CellError
from mobe.core.domain.cells.ports import CellRuntimePort
from mobe.core.domain.cells.structure import (
    CELL_MEMBERS_PARAM,
    HARNESS_ROLE,
    StructureMember,
    parse_structure,
)
from mobe.core.domain.cells.runtime.agents import (
    CUSTODY_EXTERNAL,
    agent_custody,
    external_member_matches,
    register_agents,
    registration_key,
)
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.app.composition.cells.seeded_rules import RuleSet, past_rule_sets
from mobe.core.runtime.harness.turn_delivery.channel.templates import (
    load_worker_channel_template,
)

REGISTRATION_FAILED_EVENT = "cell.agent_registration_failed"
FALLBACK_EVENT = "cell.reconcile_fallback_found"
ATTACH = "attach"
AGENT_SET = "agent-set"
UNNAMED = "unnamed"
RETRY = "retry"
RETRY_BASE_S = 1.0
RETRY_MAX_S = 60.0
RECORDED = "recorded"
DEFERRED = "deferred"
SKIPPED = "skipped"
REFUSED = "refused"
SEED_FAILED_EVENT = "cell.member_policy_seed_failed"
SEED_HARNESS = "claude"
SEED_TEMPLATE = "managed-worker"
SEED_WAIT_S = 2.0

HarnessOf = Callable[[Any, str], "str | None"]


def waived_deny_rules(agent: Any) -> tuple[str, ...]:
    """The seeded deny rules that do not apply to *agent*: all of them for the main Agent."""

    if getattr(agent, "is_main", False) is not True:
        return ()
    return load_worker_channel_template(SEED_TEMPLATE).disallowed_tools


@dataclass(frozen=True, slots=True)
class _Settled:
    """How one agent's cell was last left; ``cell`` is the content compared later."""

    actor: str
    key: str | None
    outcome: str
    cell: Cell | None


def _same_content(left: Cell | None, right: Cell | None) -> bool:
    """Whether two copies of one cell differ at most in revision and time."""

    if left is None or right is None or left is right:
        return left is right
    return encode(left) == encode(
        replace(right, revision=left.revision, updated_at_ms=left.updated_at_ms)
    )


def custom_tool_rules(agent: Any, cell: Mapping[str, Any]) -> tuple[str, ...]:
    """``customDeny``/``customAllow`` when a harness member of *agent*'s *cell*,

    as ``agent.cell.get`` returns it, declares rules other than the seeded ones.
    Deny rules waived for *agent* never applied, so they do not count.
    """

    allow, deny = load_worker_channel_template(SEED_TEMPLATE).member_rules()
    waived = set(waived_deny_rules(agent))
    declared = cell["params"].get(CELL_MEMBERS_PARAM.key) or {}
    details = [declared.get(member["ref"]) or {} for member in cell["members"]
               if member["role"] == HARNESS_ROLE]
    return tuple(
        name for name, field, seeded, ignored in (
            ("customDeny", "deny", deny, waived), ("customAllow", "allow", allow, set()),
        )
        if any(item.get(field) is not None and set(item[field]) - ignored != set(seeded) - ignored for item in details)
    )


def seeded_rule_sets() -> tuple[RuleSet, ...]:
    """Every ``(allow, deny)`` pair a version of the daemon has seeded, the current one first."""

    return (load_worker_channel_template(SEED_TEMPLATE).member_rules(), *past_rule_sets())


def has_own_rules(
    agent: Any, allow: tuple[str, ...] | None, deny: tuple[str, ...] | None
) -> bool:
    """Whether the pair is not one that a single version of the daemon seeded as a whole."""

    if allow is None or deny is None:
        return True
    waived = set(waived_deny_rules(agent))
    return all(
        set(allow) != set(seeded_allow) or set(deny) - waived != set(seeded_deny) - waived
        for seeded_allow, seeded_deny in seeded_rule_sets()
    )


class AgentCellRegistrar:
    """Keep the agent cell of each local agent in step with its record."""

    def __init__(
        self,
        runtime: CellRuntimePort,
        agents: Any,
        logger: Any,
        harness_of: HarnessOf | None = None,
    ) -> None:
        self._runtime = runtime
        self._agents = agents
        self._logger = logger
        self._harness_of = harness_of
        self._lock = threading.Lock()
        self._settled: dict[str, _Settled] = {}
        self._known: dict[str, str] = {}
        self._agent_set: int | None = None
        self._owed: set[str] = set()
        self._owe_all = False
        self.fallbacks: dict[str, int] = {}
        self._detachers: list[Callable[[], None]] = []
        self._retry: threading.Timer | None = None
        self._delay = RETRY_BASE_S
        self._closed = False

    def reconcile(self, source: str = ATTACH) -> int:
        """Reconcile every agent not in step yet; returns how many cells were registered."""

        with self._lock:
            registered = self._full(source)
            self._after()
            return registered

    def reconcile_changed(self, actors: tuple[str, ...], changed: bool) -> int:
        """Reconcile the agents a changed event names; an unchanged event costs one comparison."""

        with self._lock:
            if self._closed or (not changed and self._agent_set is None):
                return 0
            if changed and not actors:
                registered = self._full(UNNAMED)
                self._after()
                return registered
            return self._named(actors if changed else ())

    def cells_changed(self, cell_ids: Iterable[str]) -> int:
        """Reconcile the agents whose cell content is not what the registrar left."""

        with self._lock:
            if self._closed:
                return 0
            index = self._runtime.index()
            actors = tuple(
                left.actor
                for cell_id in sorted(cell_ids)
                if (left := self._settled.get(cell_id)) is not None
                and (left.key is None or not _same_content(left.cell, index.get(cell_id)))
            )
            return self._named(actors)

    def _named(self, actors: tuple[str, ...]) -> int:
        """Reconcile *actors*, or everyone when the agent set moved by more than they explain."""

        try:
            revision = self._agents.agent_set_revision()
            agents = {actor: self._read(actor) for actor in actors}
        except Exception as error:  # noqa: BLE001 - the directory never breaks cells
            self.failed(None, error)
            self._owe_all = True
            self._after()
            return 0
        if self._moved(revision, agents):
            registered = self._full(AGENT_SET)
        else:
            registered = 0
            for actor, agent in agents.items():
                if agent is None or agent.actor != actor:
                    self._owed.discard(actor)
                if agent is not None:
                    registered += self._reconcile_one(agent)
        self._after()
        return registered

    def _moved(self, revision: int, agents: dict[str, Any]) -> bool:
        if self._agent_set is None:
            return True
        explained = 0
        for name, agent in agents.items():
            actor = name if agent is None else agent.actor
            before = self._known.get(actor)
            now = None if agent is None else agent.agent_id
            if before != now:
                if before is not None:
                    self._runtime.kick()
                explained += (before is not None) + (now is not None)
                if now is None:
                    self._known.pop(actor, None)
                else:
                    self._known[actor] = now
        moved = revision - self._agent_set != explained
        self._agent_set = revision
        return moved

    def _full(self, source: str) -> int:
        try:
            revision = self._agents.agent_set_revision()
            agents = tuple(self._agents.list())
        except Exception as error:  # noqa: BLE001 - the directory never breaks cells
            self.failed(None, error)
            self._owe_all, self._agent_set = True, None
            return 0
        owed, self._owe_all = frozenset(self._owed), False
        self._agent_set = revision
        self._known = {agent.actor: agent.agent_id for agent in agents}
        self._owed &= self._known.keys()
        registered = found = 0
        for agent in agents:
            count = self._reconcile_one(agent)
            registered += count
            found += bool(count) and agent.actor not in owed
        if source != ATTACH and (found or source == UNNAMED):
            self.fallbacks[source] = self.fallbacks.get(source, 0) + 1
            self._log_event("warn", FALLBACK_EVENT, source=source, found=found,
                            total=self.fallbacks[source])
        return registered

    def _reconcile_one(self, agent: Any) -> int:
        """Bring one agent's cell in step; returns how many cells were registered for it."""

        try:
            cell = self._runtime.index().get(agent.cell_id)
            current = self._current(agent, cell)
        except Exception as error:  # noqa: BLE001 - a broken record is retried
            self.failed(agent, error)
            self._defer(agent)
            return 0
        if current:
            self._settle(agent, replace(self._settled[agent.cell_id], actor=agent.actor, cell=cell))
            return 0
        return len(self._register(agent)[1])

    def settle(self, actor: str) -> dict[str, Any]:
        """Reconcile *actor*'s cell from a fresh read of its record; never raises."""

        with self._lock:
            try:
                agent = self._read(actor)
            except Exception as error:  # noqa: BLE001 - answered as deferred, retried
                self.failed(None, error)
                self._owe_all = True
                self._after()
                return {"state": DEFERRED, "revision": None}
            if agent is None:
                self._owe(actor)
                self._after()
                return {"state": DEFERRED, "revision": None}
            outcome, cells = self._register(agent)
            self._after()
            return {"state": outcome, "revision": cells[0].revision if cells else None}

    def seed_for_launch(self, actor: str, harness: str) -> str:
        """Register *actor*'s cell and seed its member rules for a *harness* launch."""

        with self._lock:
            try:
                agent = self._read(actor)
            except Exception as error:  # noqa: BLE001 - the start proceeds unseeded
                self.failed(None, error)
                agent = None
            if agent is None:
                return DEFERRED
            outcome, _cells = self._register(agent, harness=harness)
            self._after()
            return outcome

    def track(self, undo: Callable[[], None]) -> None:
        self._detachers.append(undo)

    def detach(self) -> None:
        """Stop listening and cancel a pending retry; idempotent."""

        with self._lock:
            self._closed = True
            retry, self._retry = self._retry, None
            undoers, self._detachers = self._detachers, []
        if retry is not None:
            retry.cancel()
        for undo in undoers:
            try:
                undo()
            except Exception:  # noqa: BLE001 - detaching is best effort
                pass

    def _member_harness(
        self, agent: Any, member: StructureMember, harness: str | None
    ) -> str | None:
        if member.kind is not None:
            return member.kind
        if harness is not None and member.name == str(agent.uri):
            return harness
        if self._harness_of is None:
            return None
        return self._harness_of(agent, member.name)

    def _unseeded(
        self, cell: Cell, agent: Any, harness: str | None = None
    ) -> tuple[str, ...]:
        if cell.retired or agent_custody(agent) == CUSTODY_EXTERNAL:
            return ()
        structure = parse_structure(cell)
        if structure.problems:
            return ()
        return tuple(
            member.name
            for member in structure.members
            if member.role == HARNESS_ROLE
            and member.allow is None
            and member.deny is None
            and self._member_harness(agent, member, harness) == SEED_HARNESS
        )

    def _seed_policy(self, cell: Cell, agent: Any, harness: str | None = None) -> Cell:
        names = self._unseeded(cell, agent, harness)
        if not names:
            return cell
        allow, deny = load_worker_channel_template(SEED_TEMPLATE).member_rules()
        raw = cell.param(CELL_MEMBERS_PARAM.key)
        declared = dict(raw) if isinstance(raw, dict) else {}
        for name in names:
            item = declared.get(name)
            entry = dict(item) if isinstance(item, dict) else {}
            entry["allow"] = list(allow)
            entry["deny"] = list(deny)
            declared[name] = entry
        current = {key: cell.param(key) for key in cell.params}
        return self._runtime.update(
            cell.cell_id,
            params={**current, CELL_MEMBERS_PARAM.key: declared},
            expect_revision=cell.revision,
        )

    def _seed_template(self, cell: Cell, agent: Any) -> Cell:
        seeds = template_cell_params(agent)
        missing = {key: value for key, value in seeds.items() if key not in cell.params}
        if not missing:
            return cell
        current = {key: cell.param(key) for key in cell.params}
        return self._runtime.update(cell.cell_id, params={**current, **missing})

    def failed(self, agent: Any, error: BaseException) -> None:
        self._log_event("warn", REGISTRATION_FAILED_EVENT,
                        agent=None if agent is None else str(agent.uri),
                        errorType=type(error).__name__, detail=str(error)[:300])

    def _log_event(self, level: str, event: str, **fields: Any) -> None:
        if self._logger is None:
            return
        try:
            self._logger(level, "cells", event, **fields)
        except Exception:  # noqa: BLE001 - logging never breaks registration
            pass

    def _read(self, actor: str) -> Any:
        get = getattr(self._agents, "get", None)
        if callable(get):
            return get(actor)
        return next((item for item in self._agents.list() if item.actor == actor), None)

    def exclusions_changed(self, agent_id: str) -> None:
        """An exclusion changes publication only. Wake the pass without waiting for registration."""
        self._runtime.kick()

    def _current(self, agent: Any, cell: Cell | None) -> bool:
        left = self._settled.get(agent.cell_id)
        if cell is not None and cell.retired and left is not None and left.outcome == RECORDED:
            return False
        if left is None or left.key != registration_key(agent):
            return False
        if left.outcome != RECORDED:
            return True
        if agent_custody(agent) != CUSTODY_EXTERNAL:
            return cell is None or not self._unseeded(cell, agent)
        return external_member_matches(cell, agent)

    def _register(
        self, agent: Any, *, harness: str | None = None
    ) -> tuple[str, tuple[Cell, ...]]:
        try:
            found = self._runtime.index().get(agent.cell_id)
            key = registration_key(agent)
            cells = register_agents(self._runtime, (agent,), logger=self._logger)
            cells = tuple(self._seed_template(cell, agent) for cell in cells)
            cells = tuple(self._seed_policy(cell, agent, harness) for cell in cells)
        except CellError as error:
            self.failed(agent, error)
            if error.code in {"stale-revision", "registry-unavailable"}:
                self._defer(agent)
                return DEFERRED, ()
            self._settle(agent, _Settled(agent.actor, key, REFUSED, found))
            return REFUSED, ()
        except Exception as error:  # noqa: BLE001 - retried by the timer or the next trigger
            self.failed(agent, error)
            self._defer(agent)
            return DEFERRED, ()
        outcome = RECORDED if cells else SKIPPED
        self._settle(agent, _Settled(agent.actor, key, outcome, cells[0] if cells else found))
        return outcome, cells

    def _settle(self, agent: Any, left: _Settled) -> None:
        self._settled[agent.cell_id] = left
        self._owed.discard(agent.actor)

    def _defer(self, agent: Any) -> None:
        self._settled[agent.cell_id] = _Settled(agent.actor, None, DEFERRED, None)
        self._owe(agent.actor)

    def _owe(self, actor: str) -> None:
        if actor in self._owed:
            return
        self._owed.add(actor)
        self._delay = RETRY_BASE_S
        self._cancel_retry()

    def _cancel_retry(self) -> None:
        retry, self._retry = self._retry, None
        if retry is not None:
            retry.cancel()

    def _after(self) -> None:
        if not self._owed and not self._owe_all:
            self._delay = RETRY_BASE_S
            self._cancel_retry()
            return
        if self._closed or self._retry is not None:
            return
        delay = min(self._delay, RETRY_MAX_S)
        self._delay = min(delay * 2, RETRY_MAX_S)
        retry = threading.Timer(delay, self._retry_now)
        retry.daemon = True
        self._retry = retry
        retry.start()

    def _retry_now(self) -> None:
        with self._lock:
            if self._closed or self._retry is not threading.current_thread():
                return
            self._retry = None
            if self._owe_all:
                self._full(RETRY)
                self._after()
            else:
                self._named(tuple(sorted(self._owed)))


def _launch_harness_of(app: Any) -> HarnessOf:
    facts = AppLocalMemberFacts(app)

    def harness_of(agent: Any, member: str) -> str | None:
        found = facts.facts_for(agent.agent_id, member)
        return None if found is None else found.harness

    return harness_of


def seed_launch_policy(
    app: Any, actor: str, harness: str, *, timeout_s: float = SEED_WAIT_S
) -> str:
    """Seed *actor*'s claude member rules before a launch; bounded, never raises."""

    if harness != SEED_HARNESS:
        return SKIPPED
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            from mobe.core.app.composition.cells.wiring import cell_runtime

            registrar = (
                getattr(app, "_agent_cell_registrar", None)
                if cell_runtime(app) is not None
                else None
            )
            if not isinstance(registrar, AgentCellRegistrar):
                result["state"] = "unavailable"
                return
            result["state"] = registrar.seed_for_launch(actor, harness)
        except Exception as error:  # noqa: BLE001 - a seed failure never fails the start
            result["state"] = "failed"
            result["errorType"] = type(error).__name__

    worker = threading.Thread(target=run, name="mobe-cell-policy-seed", daemon=True)
    worker.start()
    worker.join(max(0.0, timeout_s))
    state = str(result.get("state", "timeout"))
    if state not in {RECORDED, SKIPPED}:
        log = getattr(app, "_log", None)
        if callable(log):
            try:
                log("warn", "cells", SEED_FAILED_EVENT, actor=actor, harness=harness,
                    state=state, errorType=result.get("errorType"))
            except Exception:  # noqa: BLE001 - logging never breaks a start
                pass
    return state


def attach_agent_cells(app: Any, runtime: CellRuntimePort) -> AgentCellRegistrar | None:
    """Register the app's agents on *runtime* now and on every later change.

    Returns the registrar (``detach`` stops it), or None for an app without
    an agent directory; never raises.
    """

    agents = getattr(app, "agents", None)
    if agents is None or not callable(getattr(agents, "list", None)):
        return None
    registrar = AgentCellRegistrar(
        runtime, agents, getattr(app, "_log", None), harness_of=_launch_harness_of(app)
    )
    subscribe = getattr(agents, "on_mutation", None)
    try:
        if callable(subscribe):
            registrar.track(subscribe(registrar.reconcile_changed))
        registrar.track(runtime.on_cells_changed(registrar.cells_changed))
    except Exception as error:  # noqa: BLE001 - attaching never fails composition
        registrar.failed(None, error)
    registrar.reconcile()
    return registrar


__all__ = [
    "CUSTODY_EXTERNAL",
    "DEFERRED",
    "FALLBACK_EVENT",
    "RECORDED",
    "REFUSED",
    "REGISTRATION_FAILED_EVENT",
    "SEED_FAILED_EVENT",
    "SEED_WAIT_S",
    "SKIPPED",
    "AgentCellRegistrar",
    "agent_custody",
    "attach_agent_cells",
    "seed_launch_policy",
]
