# Decision (#2837, coordinator ruling t1rd, 2026-12-24):
# - ``check_joined_space`` runs after a holder filled the space and before the
#   space is listed.  What several holders sent is one content, so a refusal
#   ends the join; no other holder is asked.
# - Only a holder that sent content or was cut counts there.  ``busy``,
#   not-ready and "no holder" answers leave nothing in the space, so asking such
#   a holder again (#2588) and the last check do not touch each other.  A holder
#   that the roster marks removed is passed over in every round, also when it
#   answered before; the rounds keep what they noted about the others.
# - The space is still joining then, so its name is read inside ``join_reads``:
#   any other read by id answers that the space is joining (#2790).
# Decision record (#1833, O2a, lead ruling 2026-12-22; #2588):
# - A holder that answers ``busy`` is there and holds the space, so a join asks
#   it again after a short wait.  Several devices that join one new space at
#   the same moment, with one holder, are a normal case (PAC tasks).
# - A device that answers ``unavailable`` cannot serve the space yet: an owner
#   opens the sync of a new space after create has returned.  The join reports
#   ``unavailable`` with reason ``holder-not-ready`` and asks it again like a
#   busy one.  The answer does not say that the device is the owner or has the
#   space: a device that is itself joining answers the same.  So a not-ready
#   answer never costs another device its question: every holder of the first
#   round is asked as if nobody had been not-ready.
# - Only busy and not-ready holders keep a join asking, and only while no
#   holder refused for good.  The waits are random between zero and a limit
#   that doubles, so that devices which were refused together do not come back
#   together.
# - Asking ends ``JOIN_ROUND_TIMEOUT_SECONDS`` after the first busy answer,
#   for every holder after it, in the first round as well, so a slow holder
#   asked before does not use up the time.  With no busy answer the limit
#   starts when asking again starts.  No holder is asked once no caller (the
#   first or one that joined it) waits any more, or once the runtime closes;
#   each question gets the time that is left as its deadline, the callers' own
#   deadlines included.  A refusal for good ends the join: in a round after a
#   not-ready answer once the devices left in it are asked, as in the first
#   round, so that one device does not take away another's question; in a round
#   after only busy answers at once, as before #2588.  The join runs on one of
#   the four workers of the directory lifecycle, as before.
# - While a holder of the last round was not ready, the next round reads the
#   candidates again: after the pause, only if a caller still waits and time is
#   left, and with that time as the limit of the read.  Asked first are those
#   that answered busy or not-ready in the last round, whether or not the list
#   has them; then devices never asked, then the rest.  A device leaves with
#   the list only if it never answered busy or not-ready.  When the list is
#   empty or cannot be read, the previous one is used.  A list whose transport
#   search was cut may miss devices: it is the previous one plus the devices
#   found, previous ones first.  With only busy holders left, only those are
#   asked again.
# - The time of a question in a round after a not-ready answer: the only device
#   to ask may use all the time that is left; with more than one, each gets a
#   short time, whatever it answered before, so that one device cannot take the
#   question of another.  The short time starts at
#   ``OTHER_HOLDER_TIMEOUT_SECONDS`` and doubles after each round that used
#   it, so that a reply which is slow to arrive still gets in.  A busy
#   device keeps all the time that is left (it has the space), and rounds with
#   only busy holders are as before #2588.
# - A device that answered not-ready in this join and then used up its short
#   time counts as not ready again: the asking goes on and it gets the longer
#   time.  Used up means nine tenths of it, as a transport timeout may end a
#   moment early.  A quick answer that it does not hold the space counts as
#   such, as before.
# - #2588 with #2144: a cut question is known by its reason, never by the
#   clock: the pull repeats a cut query inside the time of the question and may
#   give up at any moment before the end of it.  It is no answer of the device:
#   no used up time, and a round of only cut questions does not double the
#   short time.  A cut question that the callers' deadline bounded is asked
#   again at once when a caller now waits beyond the end of that question, or
#   when its time is up as for any question without an answer; that question
#   decides.  The pull may give up early, so this asks who waits and takes no
#   margin, which would ask one same caller again with no time and no pause.
#   Else a device that answered busy or not-ready by its
#   last answer keeps its place and is asked as after that answer.  A cut alone
#   never has another device asked again: with no such device the join ends,
#   and the org join repeats it.  The pause between rounds is as ever, so an
#   early give-up does not spin.
# - Lead ruling r2 (2026-12-22), the commit point: after a holder's pages
#   have been taken in, the join is kept only if a caller still waits at that
#   moment.  A caller that left before it gets its timeout and the space is
#   discarded, on disk too.  A caller that leaves after it gets its timeout,
#   but the space stays joined and the next listing shows it.
# - Lead ruling r3 item 3: a result reached because nobody waited is never
#   given to a caller.  ``HolderRounds`` records that it gave up for that
#   reason at every exit where no caller waits, and the join then raises
#   ``JoinNotAwaited``.  The lifecycle dispatches the callers that came
#   meanwhile again, after the cleanup.
# - Lead ruling r3 item 3a: a question cut short by the callers' deadline is
#   no answer of the holder.  When a caller with a later deadline waits by
#   then, the same holder is asked again before the next one; when nobody
#   waits, the join gives up as above.  Each repeat needs a strictly later
#   deadline, so it ends; the limit, once started, is never reset.
# - Lead ruling r4 item 2: each decision reads the callers' deadline once and
#   the clock once; an empty or passed deadline always records the flag, and
#   the end of the round limit is a separate case.
# - A device that does not hold the space answers since O2a; it was silent
#   before.  For a join both mean "no holder": such a device is asked again
#   here only among the rest, while a holder is not ready, and the org join
#   repeats it until its own limit, as it does a not-ready holder.
# - Of a busy and a not-ready holder the join reports the busy one, whichever
#   answered first: only a device that has the space answers busy.
# - An unreadable device roster (#1940) says nothing about the holder, so it is
#   the error a caller sees first but no refusal for good: busy and not-ready
#   holders are still asked again, and the org join repeats until its own limit.
# - #2144: a question that this node's own session replacement cut says
#   nothing about the holder.  The join goes on with the next one, and
#   ``sync-interrupted`` ranks like an offline holder: above "no holder", never
#   a refusal for good, and the org join repeats it.  A candidate query cut the
#   same way matters only when no other source names a holder.
"""Which holders a join asks, in which order, and when again."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
import random
import time
from typing import Any

from mobe.core.edge.adapters.storage.replicated_spaces.api import ORG_JOIN_REQUIRED, OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import org_join_message
from mobe.core.runtime.ports.interface import KeySpace, TransportSession

JOIN_ROUND_TIMEOUT_SECONDS = 10.0
BUSY_WAIT_SECONDS = 0.2
BUSY_WAIT_LIMIT_SECONDS = 1.0
OTHER_HOLDER_TIMEOUT_SECONDS = 2.0

CANDIDATE_QUERY_SECONDS = 1.0
SYNC_INTERRUPTED = "sync-interrupted"

NOT_READY_REASON = "holder-not-ready"
_NOT_READY_MESSAGE = "a device answered but cannot serve the space yet; try again shortly"
_NO_HOLDER = frozenset({"no-holder-online", "unknown-space"})
_NOT_READY_RANK = 2
_BUSY_RANK = 3
_ROSTER_RANK = 6


class JoinNotAwaited(OrgFsError):
    """A join that ended because no caller waited for it any more."""

    def __init__(self, space_id: str) -> None:
        super().__init__("unavailable", {"spaceId": space_id, "reason": "caller-left",
                                         "message": "no caller waits for the join any more"})


def join_incomplete(space_id: str, message: str, **extra: bool) -> OrgFsError:
    return OrgFsError(
        "unavailable", {"spaceId": space_id, "reason": "join-incomplete", "message": message, **extra}
    )


def join_error_rank(error: OrgFsError) -> int:
    """V defect 4: how informative a failed holder's error is for the caller."""

    reason = error.details.get("reason") if isinstance(error.details, dict) else None
    if error.code == "no-holder-online":
        return 0
    if reason in ("supplier-not-online", SYNC_INTERRUPTED):
        return 1
    if reason == NOT_READY_REASON:
        return _NOT_READY_RANK
    if reason == "busy":
        return _BUSY_RANK
    if error.code == "not-a-member":
        return _ROSTER_RANK if reason == "roster-unavailable" else 5
    return 4


def join_interrupted(space_id: str, message: str, **details: str) -> OrgFsError:
    """The retryable error of a join whose question this node's session replacement cut."""

    return OrgFsError(
        "unavailable", {"spaceId": space_id, **details, "reason": SYNC_INTERRUPTED, "message": message}
    )


def supplier_refused(space_id: str, holder: str, reason: str, *, removed: bool = False) -> OrgFsError:
    """The error of a holder that the node gate did not admit.

    ``supplierRemoved`` tells the caller that the next join leaves a removed holder out.
    """

    message = (
        "the device roster could not be read" if reason == "roster-unavailable"
        else "supplier's device owner is not a current member"
    )
    details = {"spaceId": space_id, "supplier": holder, "reason": reason, "message": message}
    return OrgFsError("not-a-member", {**details, "supplierRemoved": True} if removed else details)


def check_joined_space(fs: Any, hint: object, space_id: str, asked: Iterable[str], spaces_root: Path) -> None:
    """Let a joined space be listed only when every device that answered may supply it."""

    check = getattr(hint, "join_refusal", None)
    with fs.join_reads():
        name = fs.space_meta(space_id).get("name")
    reason = check(space_id, name, frozenset(asked)) if callable(check) else None
    if reason == ORG_JOIN_REQUIRED:
        raise OrgFsError("invalid-argument", {
            "spaceId": space_id, "reason": reason, "message": org_join_message(spaces_root, space_id, str(name)),
        })
    if reason is not None:
        raise OrgFsError("not-a-member", {
            "spaceId": space_id, "reason": reason, "supplierRemoved": True,
            "message": "a device that answered is no longer a member; join again",
        })


def join_error_code(code: str) -> str:
    """The code a join reports for the refusal of one holder."""

    if code == "busy":
        return "unavailable"
    return "no-holder-online" if code in _NO_HOLDER else code


def join_error_details(code: str, details: object, *, space_id: str, holder: str, message: str) -> dict[str, object]:
    """The details of that error; ``unavailable`` from a holder means it is not ready."""

    values: dict[str, object] = {str(key): value for key, value in dict(details or {}).items()}
    values.update(spaceId=space_id, supplier=holder, message=message)
    if code == "unavailable":
        values.update(reason=NOT_READY_REASON, message=_NOT_READY_MESSAGE)
    return values


def transport_holder_candidates(
    session: TransportSession | None, node_id: str, is_host_peer: Callable[[str], bool],
    seconds: float | None = None,
) -> tuple[tuple[str, ...], bool]:
    """Recover host candidates from live transport tokens after a missed announce.

    The second value says that a session replacement cut the query, so that an
    empty result does not mean that no host is online.  A query that used its
    whole time was not cut: a silent peer ends in the same ``TimeoutError``.
    That time is ``CANDIDATE_QUERY_SECONDS``, or ``seconds`` when less is left.
    The last tenth counts as the whole time, because a timer may fire early.
    """

    if session is None:
        return (), False
    given = CANDIDATE_QUERY_SECONDS if seconds is None else min(CANDIDATE_QUERY_SECONDS, seconds)
    started = time.monotonic()
    try:
        samples = session.get_liveliness(
            f"{KeySpace().prefix}/liveliness/actor/*", timeout=given
        )
    except TimeoutError:
        return (), time.monotonic() - started < 0.9 * given
    except Exception:
        return (), False
    prefix = f"{KeySpace().prefix}/liveliness/actor/"
    candidates: set[str] = set()
    for sample in samples:
        if not sample.key.startswith(prefix):
            continue
        node = KeySpace().announced_identity(sample.key[len(prefix):])
        if node is not None and node != node_id and is_host_peer(node):
            candidates.add(node)
    return tuple(sorted(candidates)), False


class CutList(list):
    """A list of candidates whose search was cut: it may miss devices, so it only adds."""


class HolderRounds:
    """Iterate over ``(holder, deadline)``; a busy or not-ready holder comes again.

    ``pause`` waits and answers whether to stop; ``callers`` answers until when
    a caller waits, or None when none waits any more; ``candidates`` lists the
    devices that may be asked now, within the seconds it is given.
    """

    def __init__(
        self,
        holders: Iterable[str],
        pause: Callable[[float], bool],
        callers: Callable[[], float | None] = lambda: float("inf"),
        candidates: Callable[[float], Iterable[str]] = lambda _seconds: (),
    ) -> None:
        self._holders = list(holders)
        self._candidates = candidates
        self._unready = False
        self._answered: dict[str, int] = {}
        self._busy: set[str] = set()
        self._not_ready: set[str] = set()
        self._pause = pause
        self._callers = callers
        self._deadline: float | None = None
        self._again: list[str] = []
        self._final = False
        self.unwaited = False
        self._asked: tuple[float, bool, float | None] | None = None
        self._repeat = False
        self._short_used = False
        self._stopped = False

    def failed(self, holder: str, error: OrgFsError) -> None:
        """Note why ``holder`` did not serve the join."""

        rank = join_error_rank(error)
        cut = isinstance(error.details, dict) and error.details.get("reason") == SYNC_INTERRUPTED
        spent = False
        if self._asked is not None:
            until, from_callers, short = self._asked
            self._repeat = from_callers and rank < _NOT_READY_RANK and (
                time.monotonic() >= until or cut and (self._callers() or 0.0) > until
            )
            if not cut:
                spent = short is not None and time.monotonic() >= until - short / 10
                self._short_used = self._short_used or short is not None
        if cut and not self._repeat:
            rank = self._answered.get(holder, rank)
        elif not cut and holder in self._answered and not spent:
            self._answered[holder] = rank
        if rank < _NOT_READY_RANK and spent and holder in self._not_ready:
            self._again.append(holder)
            self._unready = True
        if _NOT_READY_RANK <= rank <= _BUSY_RANK:
            self._again.append(holder)
            self._answered[holder] = rank
            if rank == _NOT_READY_RANK:
                self._unready = True
                self._not_ready.add(holder)
            else:
                self._busy.add(holder)
                if self._deadline is None:
                    self._deadline = time.monotonic() + JOIN_ROUND_TIMEOUT_SECONDS
        self._final = self._final or _BUSY_RANK < rank < _ROSTER_RANK

    def awaited(self) -> bool:
        """Whether a caller still waits: the commit point of a join."""

        return not self._left()

    def _left(self) -> bool:
        """Whether no caller waits any more; recorded as the reason to give up."""

        until = self._callers()
        if until is None or until <= time.monotonic():
            self.unwaited = True
        return self.unwaited

    def _until(self, most: float | None) -> float | None:
        callers = self._callers()
        now = time.monotonic()
        if callers is None or callers <= now:
            self.unwaited = True
        if self.unwaited or callers is None:
            return None
        limit = now + JOIN_ROUND_TIMEOUT_SECONDS if self._deadline is None else self._deadline
        if limit <= now:
            return None
        short = most if most is not None and now + most < min(limit, callers) else None
        if most is not None:
            limit = min(limit, now + most)
        self._asked = (min(callers, limit), callers <= limit, short)
        return self._asked[0]

    def _ask(self, holder: str, most: float | None = None) -> Iterator[tuple[str, float]]:
        """Ask ``holder``, again while a later caller outlasts a question its predecessor cut short."""

        while True:
            until = self._until(most)
            if until is None:
                self._stopped = True
                return
            self._repeat = False
            yield holder, until
            if not self._repeat:
                return

    def _time_left(self) -> float | None:
        """The seconds left for asking again; None when there are none or nobody waits."""

        callers = self._callers()
        now = time.monotonic()
        if callers is None or callers <= now:
            self.unwaited = True
        if self.unwaited or callers is None or self._deadline is None:
            return None
        left = min(callers, self._deadline) - now
        return left if left > 0 else None

    def _listed(self, previous: list[str], seconds: float) -> list[str]:
        try:
            found = self._candidates(seconds)
            names = list(found)
        except Exception:  # noqa: BLE001 - a failed read keeps the previous list
            return previous
        if isinstance(found, CutList):
            return [*previous, *(name for name in names if name not in previous)]
        return names or previous

    def __iter__(self) -> Iterator[tuple[str, float]]:
        for holder in self._holders:
            yield from self._ask(holder)
            if self._stopped:
                return
        limit = BUSY_WAIT_SECONDS
        known, asked = self._holders, set(self._holders)
        short = OTHER_HOLDER_TIMEOUT_SECONDS
        while self._again and not self._final:
            if self._deadline is None:
                self._deadline = time.monotonic() + JOIN_ROUND_TIMEOUT_SECONDS
            wait = random.uniform(0.0, limit)
            limit = min(2 * limit, BUSY_WAIT_LIMIT_SECONDS)
            if time.monotonic() + wait >= self._deadline or self._pause(wait):
                self._left()
                return
            again, self._again = self._again, []
            unready, self._unready = self._unready, False
            busy, self._busy = self._busy, set()
            others: list[str] = []
            if unready:
                seconds = self._time_left()
                if seconds is None:
                    return
                known = self._listed(known, seconds)
                others = [holder for holder in known if holder not in asked]
                others += [holder for holder in dict.fromkeys((*known, *self._answered))
                           if holder in asked and holder not in again]
                asked.update(others)
            turns = [*again, *others]
            limited = unready and len(turns) > 1
            if self._short_used:
                short, self._short_used = 2 * short, False
            for holder in turns:
                if self._final and not unready:
                    return
                yield from self._ask(holder, short if limited and holder not in busy else None)
                if self._stopped:
                    return


__all__ = [
    "check_joined_space",
    "BUSY_WAIT_LIMIT_SECONDS",
    "BUSY_WAIT_SECONDS",
    "CANDIDATE_QUERY_SECONDS",
    "CutList",
    "HolderRounds",
    "JoinNotAwaited",
    "JOIN_ROUND_TIMEOUT_SECONDS",
    "NOT_READY_REASON",
    "OTHER_HOLDER_TIMEOUT_SECONDS",
    "SYNC_INTERRUPTED",
    "join_error_code",
    "join_error_details",
    "join_error_rank",
    "join_interrupted",
    "supplier_refused",
    "transport_holder_candidates",
]
