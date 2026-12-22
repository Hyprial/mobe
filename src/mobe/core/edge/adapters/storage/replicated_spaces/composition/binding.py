# Decision record (#1808, O1, design docs/design/orgfs-space-cost-2026-12-21.md §1):
# - The announce lists every bound space, so one put describes any number of
#   changes, and an empty list says that the last space is gone.  The
#   directory sends it, not the sync of some space.  ``AnnounceWindow`` sends
#   the first change at once and the others of the same second once, when that
#   second ends.  A window is never extended, so a steady stream of changes
#   cannot postpone the announce.
# - The last change always goes out: changes are counted and only a successful
#   send settles its count; a failed one is retried by the timer.  A peer that
#   comes online gets two successful announces, one window apart, because the
#   first can reach it before its subscription.  A timer that cannot start
#   counts as refused: the next request sends.  Then the two go out back to
#   back, and a peer that subscribes late can miss both.
# - Changes, peers, retries and the end of binding all go through this one
#   window: one timer, at most one send in progress, always the current list.
#   Known limit: a put that outlives the transport's wait still runs and can
#   land after a newer one; the port does not say when it ends.
# - Only bound spaces are announced.  A peer that pulls an announced space and
#   gets no answer counts ``no-holder-online`` against the whole node.
# - The transport has a fixed number of registrations.  Create and join are
#   refused, and startup leaves spaces unbound, when fewer than
#   ``REGISTRATION_RESERVE`` would be left: the rest of the daemon needs them.
#   A space takes one, its update subscription (#1833, O2a).
# - No space is bound while the node's query handlers are not declared
#   (``node_queries``): a peer would pull a space that cannot answer.
# - ``registration_room`` reports declarations and callback registrations.  It
#   does not see rebuild hooks, which the transport also counts; the
#   directory holds one, so it is subtracted here.
#   Declarations in progress and hooks of other owners are covered by the
#   reserve.  The node's two query handlers count while they are missing
#   (lead ruling r2 item 2), so a failed declaration frees no room for spaces.
# - Checking and declaring are two steps.  A created or joining space keeps its
#   room reserved until it is bound; a declaration that still finds the
#   transport full leaves a complete, unbound space that maintenance retries.
#   A failed bind never gives the room back (lead ruling r3 item 1): it ends
#   when the space is bound, when its creation or join is rolled back, or when
#   it is purged.  A reserved space that binds counts only itself; admission
#   and a space without a reservation also count every outstanding one.
#   Reservations are not made again after a restart: a home may hold more
#   spaces than fit, and startup does not fail or wait for it.
# - Lead ruling r4 item 1: the check and the claim of a bind are one critical
#   section; ``_binding`` holds the spaces whose bind runs, from the check to
#   its end (bound, failed or closed).  A reserved space counts itself and
#   the other running binds; a new space or a bind without a reservation
#   counts, by space id, the outstanding reservations, the running binds and
#   itself.  Reservations whose bind has not started do not count for a
#   reserved one.  No lock is held across the transport, so a bind that is
#   half registered may be counted twice: near the limit that refuses early,
#   and the next maintenance binds it.
"""Announce coalescing and bounded binding of spaces to the transport."""

from __future__ import annotations

from collections.abc import Callable
from threading import Condition, Lock
from typing import Any, Protocol

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.sync.space import announce_payload
from mobe.core.runtime.ports import KeySpace
from mobe.kernel import ipc_errors

ANNOUNCE_WINDOW_SECONDS = 1.0
ANNOUNCE_RETRY_LIMIT_SECONDS = 10.0
REGISTRATION_RESERVE = 64
REGISTRATIONS_PER_SPACE = 1
DIRECTORY_HOOKS = 1
REGISTRATIONS_FULL = "registrations-full"
BIND_FAILED = "bind-failed"
_TIMER_KEY = "orgfs-announce"
_CLOSE_WAIT_SECONDS = 5.0


class WindowTimer(Protocol):
    """The part of the daemon's generation scheduler that a window uses."""

    def schedule(
        self, key: str, generation: int, delay: float, callback: Callable[[int], None]
    ) -> bool: ...

    def cancel(self, key: str) -> bool: ...


class AnnounceWindow:
    """Runs ``announce_all`` at once, then at most once per window while changes come.

    ``announce_all`` answers whether the announce went out.  Every change has a number;
    only a successful send settles the number it started from.
    """

    def __init__(self, announce_all: Callable[[], bool], timer: WindowTimer | None) -> None:
        self._announce_all = announce_all
        self._timer = timer
        self._state = Condition(Lock())
        self._holds = 0
        self._changes = 0
        self._sent = 0
        self._target = 0
        self._failures = 0
        self._repeat = False
        self._repeating = False
        self._open = False
        self._sending = False
        self._closed = False

    def hold_announces(self) -> None:
        """Only count changes until ``release_announces``."""

        with self._state:
            self._holds += 1

    def release_announces(self) -> None:
        with self._state:
            self._holds -= 1
            if self._open or not self._begin_locked():
                return
        self._announce_until_settled()

    def note_change(self, *, repeat: bool = False) -> None:
        """Announce a change; ``repeat`` sends once more when the window ends."""

        with self._state:
            self._changes += 1
            self._repeat = self._repeat or repeat
            if self._open or not self._begin_locked():
                return
        self._announce_until_settled()

    def close_window(self, timeout: float = _CLOSE_WAIT_SECONDS) -> bool:
        """Refuse further sends and wait for the one in progress."""

        with self._state:
            self._closed = True
        if self._timer is not None:
            self._timer.cancel(_TIMER_KEY)
        with self._state:
            return self._state.wait_for(lambda: not self._sending, timeout)

    def _begin_locked(self) -> bool:
        if self._holds or self._closed or self._sent == self._changes:
            return False
        self._open = self._sending = True
        self._target = self._changes
        self._repeating, self._repeat = self._repeat, False
        return True

    def _announce_until_settled(self) -> None:
        while True:
            try:
                sent = self._announce_all()
            except Exception:  # noqa: BLE001 - a send that raises is a failed send
                sent = False
            with self._state:
                self._sending = False
                if sent:
                    self._sent = self._target
                    self._changes += self._repeating and self._timer is not None
                else:
                    self._repeat = self._repeat or self._repeating
                self._failures = 0 if sent else self._failures + 1
                delay = ANNOUNCE_WINDOW_SECONDS * 2 ** min(max(0, self._failures - 1), 4)
                closed = self._closed
                self._state.notify_all()
            if not closed and self._armed(min(delay, ANNOUNCE_RETRY_LIMIT_SECONDS)):
                return
            with self._state:
                self._open = False
                if not sent or not self._begin_locked():
                    return

    def _armed(self, delay: float) -> bool:
        if self._timer is None:
            return False
        try:
            return self._timer.schedule(_TIMER_KEY, 0, delay, self._expired)
        except Exception:  # noqa: BLE001 - a timer that cannot start counts as refused
            self._timer.cancel(_TIMER_KEY)
            return False

    def _expired(self, _generation: int) -> None:
        with self._state:
            self._open = False
            if not self._begin_locked():
                return
        self._announce_until_settled()


class RuntimeBinding:
    """Binds spaces to the transport while the daemon keeps enough room."""

    def _init_binding(self, timer: WindowTimer | None) -> None:
        self._announce_window = AnnounceWindow(lambda: self._announce_all(), timer)
        self._registration_room: Callable[[], tuple[int, int]] | None = None
        self._announce_failing = False
        self._room_lock = Lock()
        self._room_reserved: set[str] = set()
        self._binding: set[str] = set()
        self._unbound: dict[str, str] = {}

    def _request_announce(self, *, repeat: bool = False) -> None:
        self._announce_window.note_change(repeat=repeat)

    def _announce_all(self) -> bool:
        """Send the bound spaces now; answer whether the announce went out."""

        with self._resource_lock:
            transport = self._session
            if self._closing or transport is None:
                return True
        try:
            self._announce_event("announce.broadcast", node=self.node_id)
            transport.put(
                KeySpace().orgfs_announce(self.node_id),
                announce_payload(self.node_id, self._announcement_spaces()),
            )
        except Exception as error:  # noqa: BLE001 - the window retries
            if not self._announce_failing:
                self._announce_failing = True
                self._log("warn", "orgfs.announce.failed", node=self.node_id, detail=type(error).__name__)
            return False
        self._announce_failing = False
        return True

    def _has_room(self, space_id: str) -> bool:
        """Whether the reserve is still free after this space is bound; see the header."""

        room = self._registration_room
        if room is None:
            return True
        declarations, callbacks = room()
        with self._resource_lock:
            bound = set(self._meshes)
        if space_id in self._room_reserved:
            others = self._binding - {space_id}
        else:
            others = ((self._room_reserved - bound) | self._binding) - {space_id}
        spaces = len(others) + 1
        missing = self._node_queries.missing
        return (
            declarations - DIRECTORY_HOOKS - missing - spaces * REGISTRATIONS_PER_SPACE >= REGISTRATION_RESERVE
            and callbacks - spaces * REGISTRATIONS_PER_SPACE >= REGISTRATION_RESERVE
        )

    def reserve_space_room(self, space_id: str) -> None:
        """Keep room for one new space, or refuse it before anything is written."""

        with self._resource_lock:
            if space_id in self._purging_spaces:
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "message": "this space was removed; its id is free after a restart"},
                )
        with self._room_lock:
            if not self._has_room(space_id):
                raise spaces_full(space_id)
            if self._registration_room is not None:
                self._room_reserved.add(space_id)

    def release_space_room(self, space_id: str) -> None:
        with self._room_lock:
            self._room_reserved.discard(space_id)

    def _may_bind(self, space_id: str) -> bool:
        """Check the room and claim it for a bind that ``_bind_ended`` settles."""

        if not self._node_queries.ready:
            self._note_unbound(space_id, BIND_FAILED)
            return False
        with self._room_lock:
            if self._has_room(space_id):
                self._binding.add(space_id)
                return True
        self._note_unbound(space_id, REGISTRATIONS_FULL)
        return False

    def _bind_ended(self, space_id: str) -> None:
        with self._room_lock:
            self._binding.discard(space_id)

    def _note_bound(self, space_id: str) -> None:
        self.release_space_room(space_id)
        with self._room_lock:
            self._unbound.pop(space_id, None)

    def _note_unbound(self, space_id: str, reason: str, error: Exception | None = None) -> None:
        """Remember why a space has no sync; one log line per reason.  The room stays reserved."""

        with self._room_lock:
            known = self._unbound.get(space_id)
            self._unbound[space_id] = reason
        if known != reason:
            detail = {} if error is None else {"detail": f"{type(error).__name__}: {error}"}
            self._log("warn", "orgfs.sync.not-bound", spaceId=space_id, reason=reason, **detail)

    def _forget_binding(self, space_id: str) -> None:
        self._note_bound(space_id)

    def _sync_blocked(self, space_id: str) -> str | None:
        with self._room_lock:
            return self._unbound.get(space_id)

    def _bound_sync(self, space_id: str) -> Any:
        """The sync of a space, or None; for loops that one space must not end."""

        try:
            return self._mesh(space_id)
        except Exception as error:  # noqa: BLE001 - recorded per space and retried by maintenance
            self._note_unbound(space_id, REGISTRATIONS_FULL if transport_full(error) else BIND_FAILED, error)
            return None

    def _bind_spaces(self, first: tuple[str, ...]) -> None:
        """Bind every stored space, ``first`` before the others, and announce once."""

        stored = self.stores.snapshot_ids()
        known = set(stored)
        for space_id in dict.fromkeys((*(item for item in first if item in known), *stored)):
            self._bound_sync(space_id)


def transport_full(error: BaseException) -> bool:
    return isinstance(error, RuntimeError) and "capacity exhausted" in str(error)


def spaces_full(space_id: str) -> OrgFsError:
    return OrgFsError(
        ipc_errors.ORGFS_SPACES_FULL,
        {
            "spaceId": space_id,
            "message": "this device already syncs as many spaces as it can; "
                       "remove a space or leave an org, then try again",
        },
    )


__all__ = [
    "ANNOUNCE_RETRY_LIMIT_SECONDS",
    "ANNOUNCE_WINDOW_SECONDS",
    "BIND_FAILED",
    "REGISTRATIONS_FULL",
    "REGISTRATION_RESERVE",
    "AnnounceWindow",
    "RuntimeBinding",
    "WindowTimer",
    "spaces_full",
    "transport_full",
]
