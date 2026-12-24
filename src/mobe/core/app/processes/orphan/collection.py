# Only ownerless custody entries need collection. Harness actors observe exit
# for current-daemon entries, and a restart clears the old owner.
# Round-robin batches avoid starving later entries. One durable delta covers
# each pass, and recovery can observe and retire an uncommitted entry again.
# Unprobeable entries retire after the grace period with a warning. Replaced
# identities retain the same diagnostic fields as confirmed exits.
"""Bounded collection and retirement of ownerless process custody."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mobe.kernel import ProcessLivenessProbeError, ProcessLivenessState

from .diagnostics import process_error

if TYPE_CHECKING:
    from ..orphan_processes import OrphanProcessRegistry


_IDENTITY_REPLACED_DETAIL = "process identity replaced (pid reused)"


def collect_orphans(registry: OrphanProcessRegistry) -> int:
    with registry._lock:
        vanished = [
            orphan_id
            for orphan_id, entry in registry._entries.items()
            if entry.harness_id in registry._retired_harnesses
        ]
        for orphan_id in vanished:
            entry = registry._entries.get(orphan_id)
            if entry is not None:
                registry._retire_locked(orphan_id)
                registry._log(
                    "warn", "harness.orphan.harness_gone_retired", entry, None
                )
        if vanished:
            registry._save_locked(*vanished)
        orphan_ids = tuple(
            orphan_id
            for orphan_id, entry in registry._entries.items()
            if entry.owner_id != registry._owner_id
        )
        if orphan_ids:
            start = registry._collect_cursor % len(orphan_ids)
            orphan_ids = (orphan_ids[start:] + orphan_ids[:start])[:registry._collect_batch_size]
            registry._collect_cursor = start + len(orphan_ids)
    retired = len(vanished)
    dirty: set[str] = set()
    for orphan_id in orphan_ids:
        with registry._lock:
            entry = registry._entries.get(orphan_id)
            process = registry._processes.get(orphan_id)
        if entry is None:
            continue
        owned_by_current_daemon = entry.owner_id == registry._owner_id
        if (
            not owned_by_current_daemon
            and process is None
            and (entry.pid is None or entry.marker is None)
        ):
            if registry._clock_ms() - entry.first_seen_ms < registry._unknown_threshold_ms:
                continue
            with registry._lock:
                if orphan_id in registry._entries:
                    registry._retire_locked(orphan_id)
                    dirty.add(orphan_id)
                    retired += 1
            registry._log(
                "warn",
                "harness.orphan.unprobeable_retired",
                entry,
                "no live handle and no pid+identity marker to probe",
            )
            continue
        now_ms = registry._clock_ms()
        if entry.next_probe_ms is not None and now_ms < entry.next_probe_ms:
            continue
        try:
            observation = registry._observe(entry, process)
        except ProcessLivenessProbeError as error:
            with registry._lock:
                current = registry._entries.get(orphan_id)
                if current is None:
                    continue
                if not owned_by_current_daemon:
                    current.gc_attempts += 1
                current.probe_failures += 1
                current.last_probe_ms = now_ms
                exponent = min(current.probe_failures - 1, 32)
                delay = min(
                    registry._probe_backoff_base_ms << exponent,
                    registry._probe_backoff_cap_ms,
                )
                current.next_probe_ms = now_ms + delay
                current.state = "probe-failed"
                current.last_probe_error = str(error)
                current.detail = str(error)
                dirty.add(orphan_id)
            registry._log("error", "harness.orphan.probe_failed", entry, str(error))
            continue
        with registry._lock:
            current = registry._entries.get(orphan_id)
            if current is None:
                continue
            if not owned_by_current_daemon:
                current.gc_attempts += 1
            current.probe_failures = 0
            current.next_probe_ms = None
            current.last_probe_ms = now_ms
            current.state = observation.state.value
            current.observed = observation.observed
            current.pid = observation.pid if observation.pid is not None else current.pid
            current.marker = (
                observation.marker
                if observation.marker is not None
                else current.marker
            )
            current.detail = observation.detail
            current.last_probe_error = None
            if (
                not owned_by_current_daemon
                and observation.state is ProcessLivenessState.UNKNOWN
            ):
                current.unknown_since_ms = current.unknown_since_ms or now_ms
            else:
                current.unknown_since_ms = None
            if observation.state is ProcessLivenessState.DEAD:
                registry._retire_locked(orphan_id)
                if not owned_by_current_daemon and hasattr(process, "observe_end") and not hasattr(process.custody_source, "identities") and not process.custody_source.running:
                    process.observe_end()
                dirty.add(orphan_id)
                retired += 1
                fields = {
                    "state": str(observation.state.value),
                    "pidKnown": entry.pid is not None,
                    "markerKnown": entry.marker is not None,
                    "lifetimeMs": (
                        now_ms - entry.first_seen_ms
                        if entry.first_seen_ms is not None
                        else None
                    ),
                    "processError": process_error(process),
                }
                detail = observation.detail or entry.detail
                if observation.detail == _IDENTITY_REPLACED_DETAIL:
                    registry._log(
                        "warn",
                        "harness.orphan.identity_replaced",
                        entry,
                        detail,
                        **fields,
                    )
                else:
                    registry._log(
                        "info",
                        "harness.orphan.retired",
                        entry,
                        detail,
                        **fields,
                    )
                continue
            dirty.add(orphan_id)
        if (
            not owned_by_current_daemon
            and observation.state is ProcessLivenessState.ALIVE
        ):
            registry._request_cleanup(orphan_id, entry, process)
    if dirty:
        with registry._lock:
            registry._save_locked(*dirty)
    return retired
