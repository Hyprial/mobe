"""Exact durable results for bounded harness restore operations."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import replace

from mobe.core.runtime.ports import StoredLifecycleResource
from mobe.kernel import DesiredStateError, HarnessLaunchSpec, MemberLaunchKey

from ..documents import (
    DesiredState,
    _reconcile_resource,
    _resource_map,
    _with_external_resource,
    harness_receipt_in_flight,
    with_start_failure,
    without_start_failure,
)

HARNESS_SETTLEMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS harness_restore_settlements (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    attempted INTEGER NOT NULL,
    restored INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    deferred INTEGER NOT NULL
);
"""

_CAPACITY = 256


def _row(state: DesiredState, harness: str, member: str) -> HarnessLaunchSpec | None:
    return next(
        (
            item for item in state.harnesses
            if item.harness == harness and (item.member or item.name) == member
        ),
        None,
    )


def _with_row(
    state: DesiredState,
    spec: HarnessLaunchSpec,
    resource: StoredLifecycleResource | None = None,
) -> DesiredState:
    rows = {MemberLaunchKey(item.member or item.name, item.harness): item for item in state.harnesses}
    rows[MemberLaunchKey(spec.member or spec.name, spec.harness)] = spec
    resources = _resource_map(state)
    if resource is not None:
        resources[(resource.domain, resource.resource_key)] = resource
    return replace(
        state,
        harnesses=tuple(rows[key] for key in sorted(rows)),
        lifecycle_resources=tuple(resources[key] for key in sorted(resources)),
    )


def _marked_failed(
    state: DesiredState, harness: str, name: str, member: str, reason: str | None
) -> tuple[DesiredState, tuple[str, bool] | None]:
    """``state`` with one row ``failed`` and its reason; the fence keeps its token."""

    current = _row(state, harness, member)
    if current is None or current.name != name or current.status not in ("running", "failed"):
        return state, None
    failed = replace(current, status="failed")
    key = f"harness:{harness}:{member}"
    held = _resource_map(state).get(("harness", key))
    resource = held
    if resource is None or not resource.active:
        resource = _reconcile_resource(held, "harness", key, True, failed.to_json())
    outcome = resource.resource_token, current.status == "running"
    if reason is not None:
        resource = with_start_failure(resource, reason, int(time.time() * 1000))
    else:
        resource = None if resource is not held else without_start_failure(resource)
    if failed == current and resource in (None, held):
        return state, outcome
    return _with_row(state, failed, resource), outcome


class _HarnessSettlementStoreMixin:
    """Persist harness handovers and bounded restore results."""

    def confirm_member_handover(self, name, member, harness, attempt_token, resource_token, sources) -> bool:
        with self._lock:
            updated = self.load().confirmed_member_handover(
                name, member, harness, attempt_token, resource_token, sources,
            )
            if updated is None:
                return False
            self.save(updated)
            return True

    def mark_harness_failed(
        self, harness: str, name: str, member: str | None = None, reason: str | None = None
    ) -> bool:
        """Persist "ran before, did not come back" for an existing row.

        U0b/Allen 2026-09-03: a harness whose last known result was running
        and whose (re)start did not come up is recorded as ``failed`` --
        displayed, never auto-retried. Missing or stopped rows return False.
        An unsuccessful resume must leave the stopped session intact.

        ``reason`` is for users: a fixed sentence without addresses or paths.
        It replaces the stored one, also when there is none now.
        """

        return bool(self.mark_harnesses_failed(((harness, name, member),), reason)[0])

    def mark_harnesses_failed(
        self, targets: tuple[tuple[str, str, str | None], ...], reason: str | None = None
    ) -> tuple[tuple[str, bool] | None, ...]:
        """Mark all ``targets`` in one transaction.

        For each one: the token of its fence and whether it was running, or
        ``None`` for a row that is missing or stopped.
        """

        with self._lock:
            state = updated = self.load()
            marked = []
            for harness, name, member in targets:
                updated, outcome = _marked_failed(updated, harness, name, member or name, reason)
                marked.append(outcome)
            if updated is not state:
                self.save(updated)
            return tuple(marked)

    def mark_harness_running(
        self, harness: str, name: str, member: str | None, resource_token: str
    ) -> bool:
        """Take back a ``failed`` that was written before the start (#2237).

        Only while the row still is the one that was marked: a stop, a removal,
        new settings or a new harness of this name give the fence another token.
        """

        with self._lock:
            state = self.load()
            current = _row(state, harness, member or name)
            key = ("harness", f"harness:{harness}:{member or name}")
            resource = _resource_map(state).get(key)
            if (
                current is None
                or current.name != name
                or current.status != "failed"
                or resource is None
                or not resource.active
                or resource.resource_token != resource_token
            ):
                return False
            self.save(
                _with_row(
                    state, replace(current, status="running"), without_start_failure(resource)
                )
            )
            return True

    def mark_harness_stopped(self, harness: str, name: str, member: str | None = None) -> bool:
        """Shelve an existing launch row without losing its session reference."""

        return self._mark_harness_stopped(harness, name, member)

    def shelve_terminal_launch(self, spec: HarnessLaunchSpec, resource_token: str) -> bool:
        """Stop only the interactive launch observed before reading its terminal."""
        if spec.headless or spec.status != "running" or not resource_token:
            return False
        return self._mark_harness_stopped(
            spec.harness, spec.name, spec.member, expected=(spec, resource_token)
        )

    def _mark_harness_stopped(
        self, harness: str, name: str, member: str | None,
        *, expected: tuple[HarnessLaunchSpec, str] | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            current = _row(state, harness, member or name)
            if current is None or current.name != name:
                return False
            resource_key = f"harness:{harness}:{member or name}"
            if expected is not None:
                observed, token = expected
                resource = _resource_map(state).get(("harness", resource_key))
                if (current != observed or resource is None or not resource.active
                        or resource.resource_token != token or harness_receipt_in_flight(state, resource)):
                    return False
            if current.status == "stopped":
                return True
            stopped = replace(current, status="stopped")
            self.save(_with_external_resource(
                _with_row(state, stopped), "harness", resource_key, True, stopped.to_json(),
            ))
            return True

    def record_harness_restore_settlement(
        self,
        operation_id: str,
        attempted: int,
        restored: int,
        failed: int,
        deferred: int,
    ) -> tuple[int, int, int, int]:
        result = (attempted, restored, failed, deferred)
        with self.state_db.transaction(HARNESS_SETTLEMENT_SCHEMA) as db:
            db.execute(
                "INSERT OR IGNORE INTO harness_restore_settlements("
                "operation_id,attempted,restored,failed,deferred) "
                "VALUES(?,?,?,?,?)",
                (operation_id, *result),
            )
            row = db.execute(
                "SELECT attempted,restored,failed,deferred "
                "FROM harness_restore_settlements WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if row is None or tuple(int(value) for value in row) != result:
                raise DesiredStateError(
                    f"restore operation {operation_id} changed its result"
                )
            db.execute(
                "DELETE FROM harness_restore_settlements WHERE sequence NOT IN ("
                "SELECT sequence FROM harness_restore_settlements "
                "ORDER BY sequence DESC LIMIT ?)",
                (_CAPACITY,),
            )
        return result

    def harness_restore_settlement(
        self, operation_id: str
    ) -> tuple[int, int, int, int] | None:
        if not self.state_db.exists():
            return None
        try:
            with self.state_db.read() as db:
                row = db.execute(
                    "SELECT attempted,restored,failed,deferred "
                    "FROM harness_restore_settlements WHERE operation_id=?",
                    (operation_id,),
                ).fetchone()
        except sqlite3.OperationalError as error:
            if "no such table" in str(error).lower():
                return None
            raise
        if row is None:
            return None
        return tuple(int(value) for value in row)  # type: ignore[return-value]
