# Decision record (file header; no inline comments by repository rule):
# - From before the stop of a terminal agent that moves to another machine until
#   its source copy is removed, restarted, put back or left stopped, nobody may
#   start that agent here: two programs would write one session.
# - ``HarnessLauncher.start_with_observer`` is the one point every start passes,
#   headless and terminal, whoever asked.  It runs inside ``starting``.  Check
#   and take share one lock: ``take`` refuses while a start of the agent is
#   between its check and its end, and a start after ``take`` is refused.
# - A start changes the agent record, its launch policy, its home and its retired
#   sessions long before the launcher.  So the request entries (``agent.start``,
#   the shared start funnel, a PAC worker start) and the cell worker's start of
#   another member run inside ``requesting``: refused before they change
#   anything, and counted as a start until they end, so ``take`` cannot come
#   between their check and their changes.  The cell worker asks before the
#   harness actor, which would keep a refused member and start it by itself.
# - ``refuse_operation`` is the answer for a lifecycle start that came another
#   way, so that a refused start leaves no liveness binding.  The launcher check
#   decides.
# - Only the move's own restart passes.  It begins at the lifecycle operation,
#   below the request entries.  The first check there knows it by the
#   operation object itself, the launcher check by the id of the unfinished
#   lifecycle receipt that owns the launch.  A request cannot supply either: an
#   id sent in a request arrives in another object.
# - A move that ends with the source copy neither removed nor put back keeps the
#   agent closed (``keep_closed``): it may be running on the other machine.
#   That holds for this copy only, known by its entity token.  Once the copy is
#   deleted, a new agent with the name, or the agent moving back, may start.
# - The fence is held in memory only.  A daemon that restarts before the stop
#   finds the launch row and the agent runs on.  After the stop the row is gone,
#   so nothing starts the agent at boot, but the row with its session reference
#   was only in memory, and a start by hand is no longer refused.  Before the
#   landing that starts the only copy; after it, it runs the agent on two
#   machines, so the other machine must be looked at first.  After a restart, a
#   put-back or the removal of the copy nothing depends on the fence.
# - Known limit: a start that was queued before the move and reaches the launcher
#   after the fence is released is not refused.
"""Keep an agent from being started while it moves to another machine."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import wraps
from shlex import quote
from threading import Lock
from typing import Any

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

_START_KINDS = frozenset({"create", "resume", "transfer"})
_create_lock = Lock()


class AgentMoving(DaemonRequestError):
    """A start refused because of a move; it costs the agent no start attempt."""

    start_precondition_failure = True
    suppress_retry_alarm = True

    def __init__(self, message: str) -> None:
        super().__init__(ipc_errors.AGENT_MIGRATION_BUSY, message)


@dataclass
class _Move:
    message: str
    restart: Any = None
    left_copy: str | None = None


def _entity(app: Any, name: str) -> str | None:
    return getattr(app.agents.get(name), "entity_token", None)


def _owning_operations(app: Any, spec: HarnessLaunchSpec) -> frozenset[str]:
    from .members import launch_resource_token

    state = app.desired_state.load()
    token = launch_resource_token(state, spec)
    key = f"harness:{spec.harness}:{spec.member or spec.name}"
    return frozenset(
        receipt.operation_id
        for receipt in state.lifecycle_receipts
        if token
        and receipt.domain == "harness"
        and receipt.resource_key == key
        and not receipt.completed
        and receipt.provenance.resource_token == token
    )


class MoveFence:
    """Which agents may not be started now, and which are being started."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._starting: Counter[str] = Counter()
        self._moves: dict[str, _Move] = {}

    def _current(self, app: Any, name: str) -> _Move | None:
        move = self._moves.get(name)
        if move is None or move.left_copy is None:
            return move
        if _entity(app, name) == move.left_copy:
            return move
        with self._lock:
            if self._moves.get(name) is move:
                del self._moves[name]
        return None

    @contextmanager
    def starting(self, app: Any, spec: HarnessLaunchSpec) -> Iterator[None]:
        """Run one start of any member of the agent, or refuse it."""

        moving = self._current(app, spec.name) is not None
        owners = _owning_operations(app, spec) if moving else frozenset()
        with self._counted(spec.name, owners):
            yield

    @contextmanager
    def requesting(self, app: Any, name: str) -> Iterator[None]:
        """Run one request that starts the agent, or refuse it before it begins."""

        self._current(app, name)
        with self._counted(name, frozenset()):
            yield

    @contextmanager
    def _counted(self, name: str, owners: frozenset[str]) -> Iterator[None]:
        with self._lock:
            move = self._moves.get(name)
            if move is not None and (
                move.restart is None or move.restart.operation_id not in owners
            ):
                raise AgentMoving(move.message)
            self._starting[name] += 1
        try:
            yield
        finally:
            with self._lock:
                self._starting[name] -= 1
                if not self._starting[name]:
                    del self._starting[name]

    def refuse_operation(self, app: Any, operation: Any) -> None:
        """Refuse a lifecycle start of a moving agent before it changes anything."""

        if not self._moves or operation.kind.value not in _START_KINDS:
            return
        move = self._current(app, operation.target.agent_name)
        if move is not None and move.restart is not operation:
            raise AgentMoving(move.message)

    def take(self, app: Any, name: str) -> None:
        """Close the agent for starts, unless one is under way."""

        self._current(app, name)
        with self._lock:
            if name in self._moves:
                raise AgentMoving(self._moves[name].message)
            if self._starting[name]:
                raise AgentMoving(
                    f"agent {name!r} is being started right now; try again in a moment"
                )
            self._moves[name] = _Move(
                f"agent {name!r} is being moved to another machine; "
                "try again when that is done"
            )

    def let_pass(self, name: str, operation: Any) -> None:
        """Name the one operation that may start the agent during its move."""

        with self._lock:
            self._moves[name].restart = operation

    def release(self, name: str) -> None:
        with self._lock:
            self._moves.pop(name, None)

    def keep_closed(self, app: Any, name: str) -> None:
        """Leave the agent closed after a move that did not remove its copy here."""

        left_copy = _entity(app, name)
        if left_copy is None:
            self.release(name)
            return
        with self._lock:
            self._moves[name] = _Move(
                f"agent {name!r} was moved to another machine and its copy here was "
                "not removed; look at the other machine first. If the agent is "
                "there, do not start this copy; delete it with "
                f"`mobe agent destroy {quote(name)}`. If it is not there, restart "
                "the daemon here, then start the agent",
                left_copy=left_copy,
            )


def move_fence(app: Any) -> MoveFence:
    """The application's one fence, built on first use."""

    with _create_lock:
        fence = getattr(app, "_move_fence", None)
        if fence is None:
            fence = app._move_fence = MoveFence()
        return fence


def start_request(app: Any, name: str) -> AbstractContextManager[None]:
    """The fence around one request that starts the agent ``name``."""

    return move_fence(app).requesting(app, name)


def refused_while_moving(start: Callable[..., Any]) -> Callable[..., Any]:
    """Run a ``(self, method, params)`` start inside the fence of its agent."""

    @wraps(start)
    def guarded(self: Any, method: Any, params: Any, **kwargs: Any) -> Any:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return start(self, method, params, **kwargs)
        try:
            name = getattr(self.agents.get(name), "actor", name)
        except Exception:
            return start(self, method, params, **kwargs)
        with start_request(self, name):
            return start(self, method, params, **kwargs)

    return guarded
