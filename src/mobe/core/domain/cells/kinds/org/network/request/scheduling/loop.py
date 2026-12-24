"""Drive the worker's mailbox schedule and independent upkeep on the existing thread."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from . import IDLE_SECONDS, RECENT_SECONDS, MailboxKey, MailboxSchedule, MailboxWork

if TYPE_CHECKING:
    from ..worker import OrgRequestMailboxWorker


def same_account_relogin(old_gen: object | None, new_gen: object | None) -> bool:
    if not (
        isinstance(old_gen, tuple)
        and isinstance(new_gen, tuple)
        and len(old_gen) == 4
        and len(new_gen) == 4
    ):
        return False
    old_owner, old_uid, old_issuer, _ = old_gen
    new_owner, new_uid, new_issuer, new_login = new_gen
    return (
        bool(old_owner)
        and bool(old_uid)
        and bool(old_issuer)
        and (old_owner, old_uid, old_issuer) == (new_owner, new_uid, new_issuer)
        and new_login is not None
    )


def run_worker(worker: OrgRequestMailboxWorker, clock: Callable[[], float], wall_ms: Callable[[], int]) -> None:
    schedule = MailboxSchedule(clock, fast=worker._interval, gap=worker._query_gap)
    scans: dict[str, tuple[float, list[MailboxWork]]] = {}
    failed_scans: set[str] = set()
    pending_issuance: dict[MailboxKey, int] = {}
    list_mailboxes = worker._list_mailboxes
    while not worker.stop_event.is_set():
        if worker._generation_changed():
            if not worker._handle_generation_change():
                return
            scans.clear()
            failed_scans.clear()
            schedule.reset_attempts()
        with worker._guard:
            worker._wake_event.clear()
            spaces = set(worker._active_spaces)
            dirty, worker._dirty_spaces = worker._dirty_spaces, set()
            invitations, worker._issued = worker._issued, {}
        previous = {key.space_id for key in schedule.entries}
        if list_mailboxes is None:
            schedule.update(MailboxWork(MailboxKey(space)) for space in spaces)
        else:
            failed_scans.intersection_update(spaces)
            for space in scans.keys() - spaces:
                del scans[space]
            for space in spaces:
                deadline, cached_work = scans.get(space, (0, []))
                if clock() < deadline and (space not in dirty or space in failed_scans):
                    continue
                work = worker.polls.discover(space, list_mailboxes)
                if work is None:
                    failed_scans.add(space)
                    scans[space] = (clock() + worker._interval, cached_work)
                else:
                    failed_scans.discard(space)
                    scans[space] = (clock() + (worker._interval if work else IDLE_SECONDS), work)
            schedule.update(item for _, work in scans.values() for item in work)
            for key, issued_ms in invitations.items():
                pending_issuance[key] = max(issued_ms, pending_issuance.get(key, issued_ms))
            for key, issued_ms in list(pending_issuance.items()):
                if key.space_id not in spaces:
                    del pending_issuance[key]
                elif key.space_id not in failed_scans and key in schedule.entries:
                    now_ms = wall_ms()
                    schedule.invitation_issued(key, clock() + (issued_ms - now_ms) / 1000 + RECENT_SECONDS)
                    del pending_issuance[key]
        removed_spaces = previous - {key.space_id for key in schedule.entries}
        for removed in removed_spaces | (worker.polls.pending.keys() - spaces):
            worker.polls.pending.pop(removed, None)

        blocked = {key for key in schedule.entries if key.space_id in failed_scans}
        visited = blocked.copy()
        while (key := schedule.ready(visited)) is not None:
            if worker.stop_event.is_set():
                return
            if worker._generation_changed():
                break
            with worker._guard:
                still_active = key.space_id in worker._active_spaces
            visited.add(key)
            if not still_active:
                continue
            result = worker.polls.run(
                key.space_id, lambda _: worker._poll_mailbox(key), mailbox_operation=key.operation,
            )
            received_ms = worker.polls.latest_request_ms
            request_until = None
            if received_ms is not None:
                now_ms = wall_ms()
                request_until = clock() + (min(received_ms, now_ms) - now_ms) / 1000 + RECENT_SECONDS
            schedule.complete(
                key, result, queried_at=worker.polls.mailbox_started_at,
                refusal=worker.polls.mailbox_refusal, request_until=request_until,
            )
            if worker._list_mailboxes is not None:
                break

        timeout = worker._interval
        if worker.stop_event.is_set():
            return
        if worker._generation_changed():
            continue
        upkeep_delay = worker._upkeep()
        if upkeep_delay is not None:
            timeout = min(timeout, upkeep_delay)
        now = clock()
        scan_delay = min((deadline - now for deadline, _ in scans.values()), default=float("inf"))
        worker._wake_event.wait(timeout=min(timeout, max(0.0, scan_delay), schedule.delay(blocked)))
