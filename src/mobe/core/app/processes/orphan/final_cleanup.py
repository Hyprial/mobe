"""Identity-fenced cleanup for member processes during final daemon exit."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Literal

from mobe.kernel import (
    ProcessLivenessProbeError,
    ProcessLivenessState,
    kill_leaderless_process_group,
    leads_own_process_group,
    probe_process_group_or_pid,
    process_exited_unreaped,
)

_FORCE_KILL_GRACE_SECONDS = 0.1
_POLL_INTERVAL_SECONDS = 0.01
_KillSignal = Literal["term", "kill"]
_Candidate = tuple[str, Any, Any]


def cleanup_owned_processes(
    registry: Any,
    timeout: float,
    *,
    identities_match: Callable[[str, str], bool],
    identities_comparable: Callable[[str, str], bool],
    terminate: Callable[..., bool],
) -> bool:
    """Terminate current-daemon custody with one shared TERM/KILL sequence."""

    deadline = time.monotonic() + max(0.0, timeout)
    prepared: list[_Candidate] = []
    exited_group_leaders: set[str] = set()
    for orphan_id, entry, process in _candidates(registry):
        try:
            entry, process = _refresh_active_pid(registry, entry, process)
            entry, process = _backfill_pid(registry, orphan_id, entry, process)
            if entry is None or entry.pid is None or entry.marker is None:
                _skip(registry, entry, "final cleanup has no recorded pid and identity marker")
                continue
            if not _identity_matches(
                registry, orphan_id, entry, identities_match, identities_comparable
            ):
                continue
            if _exited(registry, process, entry.pid, entry.marker):
                if not (
                    process_exited_unreaped(entry.pid, entry.marker)
                    and leads_own_process_group(entry.pid)
                ):
                    registry.retire_entry(orphan_id)
                    continue
                exited_group_leaders.add(orphan_id)
            prepared.append((orphan_id, entry, process))
        except (ProcessLivenessProbeError, OSError, RuntimeError) as error:
            _skip(registry, entry, f"final cleanup could not inspect pid {entry.pid}: {error}")

    if not prepared:
        return not _candidates(registry)
    if time.monotonic() >= deadline:
        return False

    term_attempted: list[_Candidate] = []
    leaders: list[_Candidate] = []
    for candidate in prepared:
        if time.monotonic() >= deadline:
            return False
        orphan_id, entry, _process = candidate
        already_exited = orphan_id in exited_group_leaders
        try:
            target = _kill(
                registry,
                orphan_id,
                entry,
                signal="term",
                group_only=already_exited,
                identities_match=identities_match,
                identities_comparable=identities_comparable,
                terminate=terminate,
            )
            if target == "group":
                leaders.append(candidate)
            elif already_exited:
                _skip(registry, entry, f"final cleanup could not signal the group of pid {entry.pid}")
            if not already_exited:
                term_attempted.append(candidate)
        except (ProcessLivenessProbeError, OSError, RuntimeError) as error:
            _skip(registry, entry, f"final cleanup could not terminate pid {entry.pid}: {error}")

    grace_deadline = min(deadline, time.monotonic() + _FORCE_KILL_GRACE_SECONDS)
    remaining = _wait_for_all(registry, term_attempted, grace_deadline)
    outlived: set[int] = set()
    for orphan_id, entry, _process in leaders:
        try:
            signalled = kill_leaderless_process_group(
                entry.pid, entry.marker, grace_seconds=grace_deadline - time.monotonic()
            )
            if signalled:
                outlived.add(entry.pid)
            if orphan_id in exited_group_leaders:
                if signalled or probe_process_group_or_pid(entry.pid).state is ProcessLivenessState.DEAD:
                    registry.retire_entry(orphan_id)
                else:
                    _skip(registry, entry, f"final cleanup could not finish the group of pid {entry.pid}")
        except (ProcessLivenessProbeError, OSError, RuntimeError) as error:
            _skip(registry, entry, f"final cleanup could not inspect the group of pid {entry.pid}: {error}")
    if not remaining:
        return not _candidates(registry)
    if time.monotonic() >= deadline:
        return False

    killed: list[_Candidate] = []
    for orphan_id, entry, _process in remaining:
        if time.monotonic() >= deadline:
            return False
        if entry.pid in outlived:
            killed.append((orphan_id, entry, _process))
            continue
        try:
            if _kill(
                registry,
                orphan_id,
                entry,
                signal="kill",
                identities_match=identities_match,
                identities_comparable=identities_comparable,
                terminate=terminate,
            ):
                killed.append((orphan_id, entry, _process))
        except (ProcessLivenessProbeError, OSError, RuntimeError) as error:
            _skip(registry, entry, f"final cleanup could not terminate pid {entry.pid}: {error}")

    _wait_for_all(registry, killed, deadline)
    return not _candidates(registry)


def _kill(
    registry: Any,
    orphan_id: str,
    entry: Any,
    *,
    signal: _KillSignal,
    identities_match: Callable[[str, str], bool],
    identities_comparable: Callable[[str, str], bool],
    terminate: Callable[..., bool],
    group_only: bool = False,
) -> Literal["group", "pid"] | None:
    if not _identity_matches(
        registry, orphan_id, entry, identities_match, identities_comparable
    ):
        return None
    if leads_own_process_group(entry.pid):
        try:
            if terminate(entry.pid, birth_marker=entry.marker, process_group=True, force=signal == "kill"):
                return "group"
        except OSError:
            if group_only:
                raise
        if not _identity_matches(
            registry, orphan_id, entry, identities_match, identities_comparable
        ):
            return None
    if group_only:
        return None
    if terminate(entry.pid, birth_marker=entry.marker, process_group=False, force=signal == "kill"):
        return "pid"
    return None


def _identity_matches(
    registry: Any,
    orphan_id: str,
    entry: Any,
    identities_match: Callable[[str, str], bool],
    identities_comparable: Callable[[str, str], bool],
) -> bool:
    marker = registry.identity_marker(entry.pid)
    if marker is None:
        _skip(
            registry,
            entry,
            f"identity unavailable for pid {entry.pid}; process left untouched",
        )
        return False
    if identities_match(entry.marker, marker):
        return True
    _retire_or_skip(
        registry, orphan_id, entry, marker, identities_comparable
    )
    return False


def _refresh_active_pid(registry: Any, entry: Any, process: Any) -> tuple[Any, Any]:
    if entry is None or process is None:
        return entry, process
    source = getattr(process, "custody_source", process)
    pid = getattr(source, "pid", None)
    if type(pid) is not int or pid <= 0:
        return entry, process
    if entry.pid == pid and entry.marker is not None:
        return entry, process
    marker = registry.identity_marker(pid)
    if marker is None:
        return entry, process
    registry.refresh_active_pid(
        entry.harness_id, source, pid=pid, marker=marker
    )
    return registry.current_entry(entry.orphan_id), process


def _backfill_pid(registry: Any, orphan_id: str, entry: Any, process: Any) -> tuple[Any, Any]:
    if entry is None or entry.pid is not None or process is None:
        return entry, process
    pid = getattr(process, "pid", None)
    if type(pid) is not int or pid <= 0:
        return entry, process
    registry.refresh_pid(
        entry.harness_id,
        process,
        pid=pid,
        marker=registry.identity_marker(pid),
    )
    return registry.current_entry(orphan_id), process


def _wait_for_all(
    registry: Any, candidates: list[_Candidate] | tuple[_Candidate, ...], deadline: float
) -> list[_Candidate]:
    pending = list(candidates)
    while pending and time.monotonic() < deadline:
        still_pending: list[_Candidate] = []
        for orphan_id, entry, process in pending:
            if _exited(registry, process, entry.pid, entry.marker):
                registry.retire_entry(orphan_id)
            else:
                still_pending.append((orphan_id, entry, process))
        pending = still_pending
        if pending:
            time.sleep(min(_POLL_INTERVAL_SECONDS, max(0.0, deadline - time.monotonic())))
    still_pending = []
    for orphan_id, entry, process in pending:
        if _exited(registry, process, entry.pid, entry.marker):
            registry.retire_entry(orphan_id)
        else:
            still_pending.append((orphan_id, entry, process))
    return still_pending


def _exited(registry: Any, process: Any, pid: int, marker: str) -> bool:
    if process_exited_unreaped(pid, marker):
        return True
    poll = getattr(process, "poll", None)
    if callable(poll) and poll() is not None:
        return True
    return registry.probe_identity(pid, marker).state is ProcessLivenessState.DEAD


def _retire_or_skip(
    registry: Any,
    orphan_id: str,
    entry: Any,
    marker: str,
    identities_comparable: Callable[[str, str], bool],
) -> None:
    if identities_comparable(entry.marker, marker):
        registry.retire_replaced(
            orphan_id,
            entry,
            "final cleanup saw a different process identity (pid reused)",
        )
    else:
        _skip(registry, entry, f"identity mismatch for pid {entry.pid}; process left untouched")


def _candidates(registry: Any) -> tuple[_Candidate, ...]:
    return registry.final_cleanup_candidates()


def _skip(registry: Any, entry: Any, detail: str) -> None:
    if entry is not None:
        registry.mark_cleanup_skipped(entry.orphan_id, detail)
