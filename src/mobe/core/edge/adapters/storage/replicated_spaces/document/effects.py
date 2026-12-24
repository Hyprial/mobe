# Decision record (2026-12-13, off-turn abandon_join):
# - Temporary join abandonment runs owner drain, EffectLane.close, ActorCell.stop,
#   store close and store discard on a lazily created off-turn EffectLane
#   ("orgfs-abandon-join-work") whose completions route to the existing facade
#   effect cell ("orgfs-post-commit-effects"), avoiding a second dedicated actor.
# - Pending abandons are reserved atomically under self._lock before removing
#   _spaces/_joining (including the ownerless discard path) and remain tracked
#   until the owner stops and the temporary store is discarded (or fails discard
#   after owner stop). Deferred abandons are bounded by _FACADE_EFFECT_CAPACITY.
#   Timed-out abandons reschedule automatically once the abandoned owner drains
#   its last work, and close_effects drains any remaining retiring owners within
#   the shutdown budget without returning fake success.
from __future__ import annotations


from collections.abc import Callable
from contextlib import contextmanager
import functools




import threading

import time

import uuid

import weakref



from mobe.kernel import (
    ActorSpec,
    AdmissionResult)

from mobe.kernel import EffectCompleted, EffectRequest, release_off_turn


from mobe.core.edge.adapters.storage.replicated_spaces.api  import (
    OrgFsError)


from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _AbandonedJoin, _FACADE_EFFECT_CAPACITY, _FACADE_NETWORK_EFFECT_CAPACITY, _FacadeEffectBatch, _FacadeEffectResult, _FacadeEffectWaiter, _MetaWatchNotification, _WatchNotification

class FacadeEffects:
    """Responsibility methods on the sole LocalOrgFs state host.

    This class never constructs, copies, or persists an independent host.
    """

    def _defer_effect(self, effect: object) -> None:
        pending = getattr(self._effect_context, "pending", None)
        if pending is None:
            raise RuntimeError("orgfs effect was produced without a reservation scope")
        pending.append(effect)


    def effect_failure_snapshot(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._effect_failures)


    def _needs_post_commit_effects(self) -> bool:
        with self._lock:
            has_watcher = any(not watcher.closed for watcher in self._watchers.values())
            has_meta_watcher = any(
                not watcher.closed for watcher in self._meta_watchers.values()
            )
        return has_watcher or has_meta_watcher


    def _ensure_effect_lane(self) -> None:
        with self._lock:
            self._ensure_effect_lane_locked()


    def _ensure_effect_cell_locked(self) -> object:
        if self._effect_cell is not None:
            return self._effect_cell
        owner_ref = weakref.ref(self)

        def handle_completion(command: object) -> None:
            owner = owner_ref()
            if owner is not None:
                owner._on_effect_completion(command)

        host = self._actor_hosts.host
        cell = host.spawn(
            ActorSpec(
                "orgfs-post-commit-effects",
                lambda: handle_completion,
                mailbox_capacity=_FACADE_EFFECT_CAPACITY,
                supervision_profile="state_authority",
            )
        )
        self._effect_cell = cell
        return cell


    def _ensure_effect_lane_locked(self) -> None:
        if self._effect_closed:
            raise OrgFsError("unavailable", {"message": "orgfs is closing"})
        if self._effect_lane is not None:
            return
        owner_ref = weakref.ref(self)

        def execute_batch(batch: _FacadeEffectBatch) -> _FacadeEffectResult:
            owner = owner_ref()
            return (
                owner._execute_effect_batch(batch)
                if owner is not None
                else _FacadeEffectResult(("owner-closed",))
            )

        def execute_network(space_id: str) -> _FacadeEffectResult:
            owner = owner_ref()
            return (
                owner._execute_network_effect(space_id)
                if owner is not None
                else _FacadeEffectResult(("owner-closed",))
            )

        host = self._actor_hosts.host
        cell = self._ensure_effect_cell_locked()
        self._effect_lane = host.effect_lane(
            name="orgfs-post-commit-callbacks",
            execute=execute_batch,
            complete=lambda completion: cell.tell(completion),
            capacity=_FACADE_EFFECT_CAPACITY,
            workers=1,
        )
        self._network_effect_lane = host.effect_lane(
            name="orgfs-post-commit-network",
            execute=execute_network,
            complete=lambda completion: cell.tell(completion),
            capacity=_FACADE_NETWORK_EFFECT_CAPACITY,
            workers=4,
        )


    def _execute_effect_batch(
        self, batch: _FacadeEffectBatch
    ) -> _FacadeEffectResult:
        failures: list[str] = []
        self._effect_context.in_effect_worker = True
        try:
            for effect in batch.effects:
                try:
                    if isinstance(effect, _WatchNotification):
                        with self._lock:
                            watcher = self._watchers.get(effect.watch_id)
                            callback = (
                                watcher.callback
                                if watcher is not None and not watcher.closed
                                else None
                            )
                        if callback is not None:
                            callback(effect.event)
                    elif isinstance(effect, _MetaWatchNotification):
                        with self._lock:
                            watcher = self._meta_watchers.get(effect.watch_id)
                            callback = (
                                watcher.callback
                                if watcher is not None and not watcher.closed
                                else None
                            )
                        if callback is not None:
                            callback()
                except Exception as exc:
                    failures.append(type(exc).__name__)
            return _FacadeEffectResult(tuple(failures))
        finally:
            self._effect_context.in_effect_worker = False


    def _pump_network_effects(self) -> None:
        lane = self._network_effect_lane
        if lane is None:
            return
        while True:
            with self._lock:
                available = self._network_due_spaces - self._network_active_spaces
                if not available or self._effect_closed:
                    return
                space_id = min(available)
                operation_id = uuid.uuid4().hex
                self._network_due_spaces.discard(space_id)
                self._network_active_spaces.add(space_id)
                self._network_effect_spaces[operation_id] = space_id
                generation = self._effect_generation
            admission = lane.submit(
                EffectRequest(operation_id, generation, space_id)
            )
            if admission is AdmissionResult.ACCEPTED:
                continue
            with self._lock:
                self._network_effect_spaces.pop(operation_id, None)
                self._network_active_spaces.discard(space_id)
                self._network_due_spaces.add(space_id)
            return


    def request_broadcast_drain(self, space_id: str) -> None:
        with self._lock:
            if (
                self._effect_closed
                or self._network_effect_draining
                or space_id in self._detached_spaces
            ):
                return
            self._ensure_effect_lane()
            self._network_due_spaces.add(space_id)
        self._pump_network_effects()


    def flush_broadcasts(
        self, space_id: str, timeout: float = 5.0
    ) -> bool:
        """Wait for queued broadcasts of ``space_id`` to publish once without draining."""
        queued = self._space_has_unbroadcast(space_id)
        with self._lock:
            if self._effect_closed or space_id in self._detached_spaces:
                return False
            if self._network_effect_lane is None and not queued:
                return True
            self._ensure_effect_lane_locked()
            if queued:
                self._network_due_spaces.add(space_id)
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            self._pump_network_effects()
            queued = self._space_has_unbroadcast(space_id)
            with self._lock:
                active = space_id in self._network_active_spaces
                due = space_id in self._network_due_spaces
            if not active and not due and not queued:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)


    def drain_broadcasts(
        self, space_ids: tuple[str, ...], timeout: float = 5.0
    ) -> bool:
        targets = frozenset(space_ids)
        if not targets:
            return True
        with self._lock:
            if self._effect_closed:
                return False
            self._ensure_effect_lane_locked()
            self._network_due_spaces.update(targets)
            self._network_effect_draining = True
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            self._pump_network_effects()
            with self._lock:
                lane = self._network_effect_lane
                active = self._network_active_spaces & targets
                due = self._network_due_spaces & targets
            outstanding = lane.snapshot().outstanding if lane is not None else 0
            if not active and not due and outstanding == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)


    def _submit_post_commit_effects(
        self,
        operation_id: str,
        generation: int,
        effects: tuple[object, ...],
    ) -> bool:
        callbacks = tuple(effects)
        lane = self._effect_lane
        submitted_callbacks = lane is not None and bool(callbacks)
        if submitted_callbacks:
            with self._lock:
                self._effect_sequence += 1
                sequence = self._effect_sequence
            lane.submit_reserved(
                EffectRequest(
                    operation_id,
                    generation,
                    _FacadeEffectBatch(sequence, callbacks),
                )
            )
        elif lane is not None:
            lane.cancel_reservation(operation_id, generation)
            with self._lock:
                self._effect_waiters.pop(operation_id, None)
        return submitted_callbacks


    def _on_effect_completion(self, command: object) -> None:
        if not isinstance(command, EffectCompleted):
            raise TypeError("orgfs effect owner received an invalid completion")
        with self._lock:
            is_abandon = command.operation_id in self._abandon_operations
            if is_abandon:
                self._abandon_operations.discard(command.operation_id)
                abandon_lane = self._abandon_lane
                self._retiring_abandons = [
                    item
                    for item in self._retiring_abandons
                    if not (
                        item.stopped
                        and item.done.is_set()
                        and self._pending_abandons.get(item.space_id) is not item
                    )
                ]
            else:
                abandon_lane = None
        if is_abandon:
            if abandon_lane is not None:
                abandon_lane.acknowledge(command.operation_id, command.generation)
            self._pump_abandon_deferred()
            return
        with self._lock:
            space_id = self._network_effect_spaces.get(command.operation_id)
            can_retry = (
                space_id is not None
                and not self._effect_closed
                and not self._network_effect_draining
                and space_id not in self._detached_spaces
            )
        retry = bool(
            can_retry
            and space_id is not None
            and self._space_has_unbroadcast(space_id)
        )
        with self._lock:
            if space_id is not None:
                self._network_effect_spaces.pop(command.operation_id, None)
                self._network_active_spaces.discard(space_id)
                if retry and space_id not in self._detached_spaces:
                    self._network_due_spaces.add(space_id)
            if command.generation == self._effect_generation:
                if command.error is not None:
                    self._effect_failures.append(command.error)
                elif isinstance(command.result, _FacadeEffectResult):
                    self._effect_failures.extend(command.result.failures)
                del self._effect_failures[:-32]
            waiter = self._effect_waiters.pop(command.operation_id, None)
        lane = self._network_effect_lane if space_id is not None else self._effect_lane
        if lane is not None:
            lane.acknowledge(command.operation_id, command.generation)
        if waiter is not None:
            waiter.done.set()
        if space_id is not None:
            self._pump_network_effects()


    def _wait_for_effect(self, operation_id: str | None) -> None:
        if operation_id is None:
            return
        with self._lock:
            waiter = self._effect_waiters.get(operation_id)
        if waiter is not None:
            waiter.done.wait(60.0)


    def detach_space(
        self, space_id: str, timeout: float = 5.0, *, before_drop: Callable[[], None] | None = None,
    ) -> bool:
        """Fence one space, drain its command loop and effects, and drop its facade state."""

        deadline = time.monotonic() + timeout
        with self._lock:
            self._detached_spaces.add(space_id)
            self._network_due_spaces.discard(space_id)
            owner = self._space_state_owners.get(space_id)
            pending_abandon = self._pending_abandons.get(space_id)
        if pending_abandon is not None:
            if not pending_abandon.done.wait(max(0.0, deadline - time.monotonic())):
                return False
            if not pending_abandon.stopped and not self._execute_abandon_cleanup(
                pending_abandon, deadline_override=deadline
            ):
                return False
        if owner is not None:
            while time.monotonic() < deadline:
                snapshot = owner.runtime.snapshot()
                if (
                    snapshot.queued == 0
                    and snapshot.in_flight == 0
                    and not owner.deferred
                ):
                    break
                time.sleep(0.005)
            else:
                return False
            if not owner.effects.close(max(0.0, deadline - time.monotonic())):
                return False
            if not owner.runtime.stop(
                timeout=max(0.0, deadline - time.monotonic())
            ):
                return False
        while time.monotonic() < deadline:
            with self._lock:
                network_drained = space_id not in self._network_active_spaces
                effects_drained = not any(
                    waiter.space_id == space_id for waiter in self._effect_waiters.values()
                )
            if network_drained and effects_drained:
                break
            time.sleep(0.005)
        else:
            return False
        with self._space_lock(space_id):
            if before_drop is not None:
                before_drop()
            with self._lock:
                space = self._spaces.pop(space_id, None)
                if space is not None:
                    for watcher in (*space.watches, *space.meta_watches):
                        watcher.close()
                        self._watchers.pop(watcher.watch_id, None)
                        self._meta_watchers.pop(watcher.watch_id, None)
                self._space_state_owners.pop(space_id, None)
                self._events.pop(space_id, None)
                self._space_locks.pop(space_id, None)
        return True


    def _ensure_abandon_lane_locked(self) -> object:
        if self._abandon_lane is not None:
            return self._abandon_lane
        owner_ref = weakref.ref(self)

        def execute_abandon(abandon: _AbandonedJoin) -> bool:
            owner = owner_ref()
            if owner is None:
                return False
            return owner._execute_abandon_cleanup(abandon)

        host = self._actor_hosts.host
        cell = self._ensure_effect_cell_locked()
        lane = host.effect_lane(
            name="orgfs-abandon-join-work",
            execute=execute_abandon,
            complete=lambda completion: cell.tell(completion),
            capacity=_FACADE_EFFECT_CAPACITY,
            workers=2,
        )
        self._abandon_lane = lane
        return lane


    def _abandon_owner_settled_locked(self, abandon: _AbandonedJoin) -> bool:
        owner = abandon.owner
        if owner is None:
            return True
        if owner.commands or owner.deferred:
            return False
        return owner.effects.snapshot().outstanding == 0


    def _abandon_eligible_for_submit_locked(self, abandon: _AbandonedJoin) -> bool:
        if abandon.stopped or abandon.scheduled:
            return False
        if not abandon.done.is_set():
            return True
        return self._abandon_owner_settled_locked(abandon)


    def _submit_abandon_request(
        self, abandon: _AbandonedJoin, *, operation_id: str | None = None
    ) -> bool:
        op_id = abandon.operation_id if operation_id is None else operation_id
        with self._lock:
            if self._space_state_closing or abandon.stopped or abandon.scheduled:
                return False
            abandon.scheduled = True
            lane = self._ensure_abandon_lane_locked()
            self._abandon_operations.add(op_id)
        admission = lane.submit(EffectRequest(op_id, 1, abandon))
        if admission is AdmissionResult.ACCEPTED:
            return True
        with self._lock:
            self._abandon_operations.discard(op_id)
            abandon.scheduled = False
            if (
                admission is AdmissionResult.OVERLOADED
                and not abandon.stopped
                and not self._space_state_closing
                and len(self._abandon_deferred) < _FACADE_EFFECT_CAPACITY
                and all(
                    item.operation_id != abandon.operation_id
                    for item in self._abandon_deferred
                )
            ):
                self._abandon_deferred.append(abandon)
                return True
        return False


    def _nudge_pending_abandon(self, space_id: str) -> None:
        with self._lock:
            if self._space_state_closing:
                return
            pending = self._pending_abandons.get(space_id)
            if (
                pending is None
                or not self._abandon_eligible_for_submit_locked(pending)
                or any(
                    item.operation_id == pending.operation_id
                    for item in self._abandon_deferred
                )
            ):
                return
            pending.deadline = max(pending.deadline, time.monotonic() + 5.0)
        self._submit_abandon_request(pending, operation_id=uuid.uuid4().hex)


    def _pump_abandon_deferred(self) -> None:
        while True:
            with self._lock:
                lane = self._abandon_lane
                if lane is None or self._space_state_closing:
                    return
                abandon: _AbandonedJoin | None = None
                from_deferred = False
                while self._abandon_deferred:
                    candidate = self._abandon_deferred.pop(0)
                    if getattr(candidate, "stopped", False) or getattr(
                        candidate, "scheduled", False
                    ):
                        continue
                    abandon = candidate
                    from_deferred = True
                    break
                if abandon is None:
                    abandon = next(
                        (
                            item
                            for item in self._pending_abandons.values()
                            if self._abandon_eligible_for_submit_locked(item)
                        ),
                        None,
                    )
                    if abandon is None:
                        return
                if abandon.done.is_set():
                    abandon.deadline = max(abandon.deadline, time.monotonic() + 5.0)
                abandon.scheduled = True
                op_id = uuid.uuid4().hex
                self._abandon_operations.add(op_id)
            admission = lane.submit(EffectRequest(op_id, 1, abandon))
            if admission is AdmissionResult.ACCEPTED:
                continue
            with self._lock:
                self._abandon_operations.discard(op_id)
                abandon.scheduled = False
                if (
                    from_deferred
                    and admission is AdmissionResult.OVERLOADED
                    and not abandon.stopped
                    and not self._space_state_closing
                    and len(self._abandon_deferred) < _FACADE_EFFECT_CAPACITY
                    and all(
                        item.operation_id != abandon.operation_id
                        for item in self._abandon_deferred
                    )
                ):
                    self._abandon_deferred.insert(0, abandon)
            return


    def _maybe_reschedule_settled_abandon(self, space_id: str, owner: object) -> None:
        if owner.effects.snapshot().outstanding != 0:
            return
        with self._lock:
            if self._space_state_closing or owner.commands or owner.deferred:
                return
            pending = self._pending_abandons.get(space_id)
            if (
                pending is None
                or pending.owner is not owner
                or pending.stopped
                or pending.scheduled
                or any(
                    item.operation_id == pending.operation_id
                    for item in self._abandon_deferred
                )
            ):
                return
            pending.deadline = max(pending.deadline, time.monotonic() + 5.0)
        self._submit_abandon_request(pending, operation_id=uuid.uuid4().hex)


    def _record_completed_abandon_locked(self, abandon: _AbandonedJoin) -> None:
        self._completed_abandons[(abandon.space_id, abandon.generation)] = abandon
        while len(self._completed_abandons) > _FACADE_EFFECT_CAPACITY:
            oldest = next(iter(self._completed_abandons))
            self._completed_abandons.pop(oldest, None)


    def _retire_pending_abandon_locked(self, abandon: _AbandonedJoin) -> None:
        self._record_completed_abandon_locked(abandon)
        if self._pending_abandons.get(abandon.space_id) is abandon:
            self._pending_abandons.pop(abandon.space_id, None)
        abandon.retired.set()


    def _execute_abandon_cleanup(
        self, abandon: _AbandonedJoin, *, deadline_override: float | None = None
    ) -> bool:
        with abandon.lock:
            deadline = abandon.deadline if deadline_override is None else deadline_override
            owner = abandon.owner
            if owner is None:
                stopped = True
            elif not abandon.stopped:
                effects_stopped = owner.effects.close(max(0.0, deadline - time.monotonic()))
                drained = False
                runtime_stopped = False
                if effects_stopped:
                    while True:
                        with self._lock:
                            has_deferred = bool(owner.deferred)
                        snapshot = owner.runtime.snapshot()
                        if (
                            snapshot.queued == 0
                            and snapshot.in_flight == 0
                            and not has_deferred
                        ):
                            drained = True
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        time.sleep(min(0.005, remaining))
                    if drained:
                        runtime_stopped = owner.runtime.stop(
                            timeout=max(0.0, deadline - time.monotonic())
                        )
                stopped = effects_stopped and runtime_stopped
            else:
                stopped = True
            if not stopped:
                with self._lock:
                    if deadline_override is None:
                        abandon.scheduled = False
                    abandon.done.set()
                return False
            with self._lock:
                abandon.stopped = True
            registry = abandon.registry
            if registry is not None:
                abandon.registry = None
                try:
                    self._close_unloaded_store(registry.store)
                except Exception:
                    pass
            with self._lock:
                can_discard = (
                    not abandon.discarded
                    and not abandon.superseded
                    and self._pending_abandons.get(abandon.space_id) is abandon
                    and self._space_generations.get(abandon.space_id, 0) == abandon.generation
                    and abandon.space_id not in self._spaces
                    and abandon.space_id not in self._beginning_joins
                )
            if can_discard:
                if not abandon.preserve_store and self._store_discard is not None:
                    try:
                        self._store_discard(abandon.space_id)
                        abandon.discarded = True
                    except Exception as exc:
                        abandon.error = exc
                        try:
                            self._logger(
                                "warn",
                                "orgfs.join.discard-failed",
                                spaceId=abandon.space_id,
                                step="store-discard",
                                detail=str(exc),
                            )
                        except Exception:
                            pass
                else:
                    abandon.discarded = True
                with self._lock:
                    self._retire_pending_abandon_locked(abandon)
            with self._lock:
                abandon.scheduled = False
                abandon.done.set()
            return True


    def _has_pending_abandon(self, space_id: str) -> bool:
        with self._lock:
            return space_id in self._pending_abandons


    def _has_active_abandon_owner(self, space_id: str) -> bool:
        with self._lock:
            pending = self._pending_abandons.get(space_id)
            return pending is not None and pending.owner is not None and not pending.stopped


    def _await_abandon_join(
        self, space_id: str, *, generation: int | None = None, timeout: float = 5.0
    ) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        self._nudge_pending_abandon(space_id)
        with self._lock:
            pending = self._pending_abandons.get(space_id)
            if pending is None and generation is not None:
                pending = self._completed_abandons.get((space_id, generation))
        if pending is None:
            return True
        if not pending.done.wait(max(0.0, deadline - time.monotonic())):
            return False
        if not pending.stopped:
            self._execute_abandon_cleanup(pending, deadline_override=deadline)
        if not pending.retired.wait(max(0.0, deadline - time.monotonic())):
            return False
        if pending.error is not None:
            raise pending.error
        return pending.stopped


    def close_effects(self, timeout: float = 5.0) -> bool:
        with self._lock:
            self._space_state_closing = True
            state_owners = tuple(self._space_state_owners.items())
            lane = self._effect_lane
            network_lane = self._network_effect_lane
            cell = self._effect_cell
            abandon_lane = self._abandon_lane
            self._abandon_deferred.clear()
        deadline = time.monotonic() + timeout
        for _space_id, owner in state_owners:
            while time.monotonic() < deadline:
                snapshot = owner.runtime.snapshot()
                if (
                    snapshot.queued == 0
                    and snapshot.in_flight == 0
                    and not owner.deferred
                ):
                    break
                time.sleep(0.005)
            else:
                return False
            if not owner.effects.close(max(0.0, deadline - time.monotonic())):
                return False
            if not owner.runtime.stop(
                timeout=max(0.0, deadline - time.monotonic())
            ):
                return False
        if abandon_lane is not None:
            if not abandon_lane.close(max(0.0, deadline - time.monotonic())):
                return False
        with self._lock:
            retiring_abandons = tuple(self._retiring_abandons)
        for abandon in retiring_abandons:
            needs_cleanup = (
                not abandon.stopped
                or (
                    not abandon.discarded
                    and abandon.error is None
                    and self._pending_abandons.get(abandon.space_id) is abandon
                )
            )
            if needs_cleanup and not self._execute_abandon_cleanup(
                abandon, deadline_override=deadline
            ):
                return False
        with self._lock:
            self._abandon_lane = None
            self._abandon_operations.clear()
            self._retiring_abandons = [
                item
                for item in self._retiring_abandons
                if not item.stopped
            ]
            self._completed_abandons.clear()
            self._effect_closed = True
        self._network_effect_stop.set()
        if lane is not None:
            if not lane.close(max(0.0, deadline - time.monotonic())):
                return False
        if network_lane is not None:
            if not network_lane.close(max(0.0, deadline - time.monotonic())):
                return False
        with self._lock:
            self._effect_generation += 1
        if cell is not None:
            if not cell.stop(timeout=max(0.0, deadline - time.monotonic())):
                return False
        with self._lock:
            self._effect_lane = None
            self._network_effect_lane = None
            self._effect_cell = None
            self._space_state_owners.clear()
        return self._actor_hosts.shutdown(max(0.0, deadline - time.monotonic()))


    def __del__(self) -> None:
        try:
            release_off_turn(functools.partial(self.close_effects, 1.0))
        except Exception:
            pass


    @contextmanager
    def _post_commit_scope(self, space_id: str | None = None):
        """Reserve bounded observer custody around document writes."""

        outermost = not hasattr(self._effect_context, "pending")
        wait_for_callbacks = False
        operation_id: str | None = None
        generation = self._effect_generation
        reserved = False
        effects: tuple[object, ...] = ()
        authority_lock = self._lock if space_id is None else self._space_lock(space_id)
        try:
            with authority_lock:
                with self._lock:
                    generation = self._effect_generation
                    if outermost and space_id in self._detached_spaces:
                        raise OrgFsError("unknown-space", {"spaceId": space_id})
                    if outermost and self._needs_post_commit_effects():
                        self._ensure_effect_lane_locked()
                        operation_id = uuid.uuid4().hex
                        admission = self._effect_lane.reserve(operation_id, generation)
                        if admission is not AdmissionResult.ACCEPTED:
                            raise OrgFsError(
                                "resource-exhausted",
                                {
                                    "message": "orgfs post-commit effect lane is "
                                    + admission.value
                                },
                            )
                        reserved = True
                        self._effect_waiters[operation_id] = _FacadeEffectWaiter(space_id)
                if outermost:
                    self._effect_context.pending = []
                try:
                    yield
                finally:
                    if outermost:
                        effects = self._write_history(self._effect_context.pending)
                        del self._effect_context.pending
        finally:
            if operation_id is not None and reserved:
                wait_for_callbacks = self._submit_post_commit_effects(
                    operation_id, generation, effects
                )
            if wait_for_callbacks and not getattr(
                self._effect_context, "in_effect_worker", False
            ):
                self._wait_for_effect(operation_id)


    def _space_lock(self, space_id: str) -> threading.RLock:
        with self._lock:
            lock = self._space_locks.get(space_id)
            if lock is None:
                lock = threading.RLock()
                self._space_locks[space_id] = lock
            return lock
