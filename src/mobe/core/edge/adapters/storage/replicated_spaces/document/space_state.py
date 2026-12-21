# Decision record (phase D, package D4b, 2026-11-25): ``restore`` and its
# frozen ``_Restore`` command carry no ``version`` (design §1.1).
# Decision record (package F6, real-node finding R3-8, 2026-11-25): a failed
# command freezes the error's own ``message`` (``OrgFsError`` / ``StoreError``)
# rather than ``str(error)``, which already starts with ``code: ``; the waiter
# re-raises with that message, so each hop through the command loop no longer
# adds another code prefix.
# Decision record (2026-12-13, off-turn abandon_join):
# - Each space-state actor closure binds its own ``_SpaceStateOwner`` instance
#   via a local box instead of looking up ``_space_state_owners[space_id]`` on
#   every turn, so a detached/abandoned owner never crashes with ``KeyError``
#   or touches a replacement owner for the same ``space_id``.
# - ``EffectCompleted`` acknowledges ``owner.effects`` before setting the
#   caller's ``waiter.done`` so callers returning from ``apply_remote`` do not
#   race ahead of custody settlement; an abandoned owner fails queued/deferred
#   commands immediately without submitting new effect work.
# Decision record (#1547 G5, design gui-polls-and-write-locks §B.5 item 2):
# - ``_space_command_scope`` wraps one command inside the worker's single
#   space-lock hold, so per-command bookkeeping (the registry's pin scope and
#   snapshot publication) never takes the space lock a second time.
# Decision record (#1550 G1 + G3, design gui-polls-and-write-locks §B.5 items
# 5-6):
# - When the lane worker starts a local ``write_text`` it drains every other
#   ``write_text`` already submitted to this space's lane into one batch, at most BATCH_MAX_COMMANDS commands and BATCH_MAX_BYTES of
#   payload (the first command always runs).  Concurrent commands have no
#   order between them, so taking later queued writes ahead of a queued
#   non-write keeps every caller's view linearizable; one caller never has two
#   commands in flight.  Commands that have already started (tracked per space
#   until their completion leaves ``owner.commands``) are never drained twice.
#   The owner is looked up by space and used only when the starting command is
#   its own (same object, not abandoned), so the ``_execute_space_state(space,
#   command)`` seam keeps its shape and a replacement owner is never drained.
# - Remote updates (``apply_remote``) are not batched: a failed remote commit
#   becomes a pending dependency and a broken store reopens on that command's
#   own path, which a buffered commit cannot reproduce.  They keep their own
#   turn between batches.
# - Each drained command runs exactly as alone, inside the same single
#   space-lock hold, against a ``BatchStore``; the merged batch is then
#   committed once (one ``batch.pending``).  Snapshot publication of every
#   command waits until the batch is durable or recovered, and no reply,
#   publication or post-commit effect leaves before that.
# - The lane keeps one request and one completion per command: a drained
#   command's outcome and effects are parked by operation id and handed back
#   when the lane reaches its own request, before the abandoned check (the
#   write is durable by then, so "closing" would be untrue).  KP-213: no new
#   wait; everything runs on the existing worker turn.
# - Failures: a command failing before it touches a Doc (guards, stale-write,
#   validation) is answered alone.  A failed merged commit is settled against the
#   disk (commit.py): found there it is a success for every command, absent it
#   is a failure for every command, undecidable it is
#   ``SUBMIT_OUTCOME_UNKNOWN``.  A command that fails unexpectedly after its
#   own commit is durable gets that code too, never a plain failure.  A command failing
#   inside its Doc operation poisons the batch: the touched documents are
#   reloaded from disk and the drained commands rerun once, one at a time and
#   unbatched, so only commands that fail on their own get an error (lead
#   ruling 2026-12-21).  A command failing after it has buffered a commit
#   poisons the batch too, since its write would otherwise be flushed although
#   its caller was told it failed.  A ``BaseException`` there (a native panic) reopens
#   the store instead, since the changed documents are not known.
# - After the durable commit nothing changes an answer: every command of the
#   batch is answered exactly once, promptly, and never runs again.  A later
#   failure (vectors, publication, snapshots, effect submission) is logged.
#   Failed vectors are rebuilt from the durable store; if that fails too the
#   space is marked broken, and the published snapshots are dropped so no
#   lock-free reader keeps the old text.  ``BaseException`` is caught there
#   because a panic in the native CRDT library (``PanicException``) is one;
#   any other one (``KeyboardInterrupt``, ``SystemExit``) is only remembered
#   by ``_absorb`` and raised again by ``_raise_interrupt`` once the turn's
#   callers have their answers (their effects are settled first, because an
#   answered caller goes on to wait for its effect).  A command that leaves
#   ``_execute_space_state`` by exception releases its effect reservation,
#   so its caller never sits out the effect wait.
# - G3: ``write_text_stored`` implements the port capability
#   ``StoredWrites`` (core/runtime/ports/storage.py); ``LocalOrgFs`` decides
#   when it is advertised.  Its reply is ``StoredWrite(version, text)``.  After the durable commit the
#   worker rebuilds the document from the store alone and answers its text
#   only when it equals the live document; otherwise ``text`` is None and the
#   caller falls back to a real durable read.  ``NodeInfo`` and every wire
#   shape stay unchanged.
# - The batch's one publication (produced by ``_flush_batch``) rides on the
#   first drained command that holds a post-commit effect reservation; with
#   none, it is dropped exactly as a lone command without a reservation drops
#   its effects.  Bounds: BATCH_MAX_COMMANDS = 32, BATCH_MAX_BYTES = 4 MiB of
#   text or update payload.
from __future__ import annotations


import inspect

from dataclasses import dataclass, fields


from pathlib import Path

import threading


import uuid

import weakref

from contextlib import AbstractContextManager, ExitStack, nullcontext
from typing import Any, Callable, Mapping


from mobe.kernel import (
    ActorEvent,
    ActorEventKind,
    ActorSpec,
    AdmissionResult)

from mobe.kernel import EffectCompleted, EffectRequest


from mobe.core.edge.adapters.storage.replicated_spaces.api  import (
    OrgFsError)


from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.core.runtime.ports import StoredWrite, StoredWrites
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN


from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _CreateSpace, _InviteMember, _LoadSpace, _Mkdir, _Move, _RemoveMember, _RemoveNode, _Restore, _SPACE_STATE_CAPACITY, _SpaceStateCommand, _SpaceStateFailure, _SpaceStateOperation, _SpaceStateOutcome, _SpaceStateOwner, _SpaceStateWaiter, _WriteBytes, _WriteText

BATCH_MAX_COMMANDS = 32
BATCH_MAX_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _StoredWriteText(_WriteText):
    """A ``write_text`` whose reply carries the durable text (G3)."""


type _BatchResults = dict[str, tuple[_SpaceStateOutcome, tuple[object, ...]]]


@dataclass(slots=True)
class _Parked:
    space_id: str
    outcome: _SpaceStateOutcome
    effects: tuple[object, ...] | None


def _batchable(operation: object) -> bool:
    return isinstance(operation, _WriteText)


def _payload_bytes(operation: _WriteText) -> int:
    return len(operation.content.encode("utf-8"))


class FacadeSpaceState(StoredWrites):
    """Responsibility methods on the sole LocalOrgFs state host.

    This class never constructs, copies, or persists an independent host.
    """

    def _make_space_operation(
        self, method: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> _SpaceStateOperation:
        bound = inspect.signature(method).bind(self, *args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        name = method.__name__
        if name == "create_space":
            return _CreateSpace(values["name"], values["space_id"])
        if name == "load_space":
            return _LoadSpace(values["space_id"])
        if name == "invite":
            return _InviteMember(values["space_id"], values["user"], values["mode"])
        if name == "remove_member":
            return _RemoveMember(values["space_id"], values["user"], values["expected"])
        if name == "write_text":
            return _WriteText(
                values["space_id"], values["node"], values["content"],
                values["base_version"], values["expect_version"],
                bool(values["create_only"]), bool(values["blocks"]),
                bool(values["atomic_json"]), _frozen_guards(values["guards"]),
            )
        if name == "write_bytes":
            return _WriteBytes(
                values["space_id"], values["node"], bytes(values["content"]),
                values["expect_version"],
            )
        if name == "mkdir":
            return _Mkdir(values["space_id"], values["path"])
        if name == "move":
            return _Move(values["space_id"], values["source"], values["destination"])
        if name == "remove":
            return _RemoveNode(values["space_id"], values["node"])
        if name == "restore":
            return _Restore(values["space_id"], values["node"], bool(values["recursive"]))
        raise ValueError(f"no frozen OrgSpace command for {name}")


    @staticmethod
    def _freeze_space_value(value: object) -> object:
        if isinstance(value, Mapping):
            return tuple(
                sorted(
                    (str(key), FacadeSpaceState._freeze_space_value(item))
                    for key, item in value.items()
                )
            )
        if isinstance(value, (tuple, list)):
            return tuple(FacadeSpaceState._freeze_space_value(item) for item in value)
        if value is None or isinstance(value, (str, bytes, int, float, bool, Path)):
            return value
        return str(value)


    def _ensure_space_state_owner(self, space_id: str) -> _SpaceStateOwner:
        with self._lock:
            if self._space_state_closing:
                raise OrgFsError("unavailable", {"message": "orgfs is closing"})
            if space_id in self._detached_spaces:
                raise OrgFsError("unknown-space", {"spaceId": space_id})
            existing = self._space_state_owners.get(space_id)
            if existing is not None:
                return existing
            owner_ref = weakref.ref(self)
            state_owner_box: list[_SpaceStateOwner] = []

            def actor_event(event: ActorEvent) -> None:
                owner = owner_ref()
                if owner is not None and state_owner_box:
                    owner._on_space_state_event(space_id, event, owner=state_owner_box[0])

            def handle(command: object) -> None:
                owner = owner_ref()
                if owner is not None and state_owner_box:
                    owner._on_space_state_command(space_id, command, owner=state_owner_box[0])

            def execute(command: _SpaceStateCommand) -> _SpaceStateOutcome:
                owner = owner_ref()
                if owner is None:
                    return _SpaceStateOutcome(
                        error=_SpaceStateFailure(
                            "OrgFsError", "unavailable", "orgfs is closed", ()
                        )
                    )
                parked = owner._take_parked(command)
                if parked is not None:
                    return parked
                if state_owner_box and state_owner_box[0].abandoned:
                    owner._cancel_command_effect(command)
                    return _SpaceStateOutcome(
                        error=_SpaceStateFailure(
                            "OrgFsError", "unavailable", "orgspace is closing", ()
                        )
                    )
                return owner._execute_space_state(space_id, command)

            host = self._actor_hosts.host
            cell = host.spawn(
                ActorSpec(
                    f"orgfs-space-{space_id[:12]}-state",
                    lambda: handle,
                    mailbox_capacity=_SPACE_STATE_CAPACITY,
                    supervision_profile="state_authority",
                    event_sink=actor_event,
                )
            )

            def complete(
                completion: EffectCompleted[_SpaceStateOutcome],
            ) -> AdmissionResult:
                owner = owner_ref()
                if owner is None:
                    return AdmissionResult.CLOSED
                return cell.tell(completion)

            effects = host.effect_lane(
                name=f"orgfs-space-{space_id[:12]}-state-work",
                execute=execute,
                complete=complete,
                capacity=_SPACE_STATE_CAPACITY,
                workers=1,
            )
            created = _SpaceStateOwner(cell, effects)
            state_owner_box.append(created)
            self._space_state_owners[space_id] = created
            return created


    def _execute_space_operation(self, operation: _SpaceStateOperation) -> object:
        if isinstance(operation, _CreateSpace):
            return type(self).create_space.__wrapped__(self, operation.name, space_id=operation.space_id)
        if isinstance(operation, _LoadSpace):
            return type(self).load_space.__wrapped__(self, operation.space_id)
        if isinstance(operation, _InviteMember):
            return type(self).invite.__wrapped__(self, operation.space_id, operation.user, operation.mode)
        if isinstance(operation, _RemoveMember):
            return type(self).remove_member.__wrapped__(
                self, operation.space_id, operation.user, expected=operation.expected
            )
        if isinstance(operation, _WriteText):
            return type(self).write_text.__wrapped__(
                self, operation.space_id, operation.node, operation.content,
                base_version=operation.base_version, expect_version=operation.expect_version,
                create_only=operation.create_only, blocks=operation.blocks,
                atomic_json=operation.atomic_json, guards=operation.guards,
            )
        if isinstance(operation, _WriteBytes):
            return type(self).write_bytes.__wrapped__(
                self, operation.space_id, operation.node, operation.content,
                expect_version=operation.expect_version,
            )
        if isinstance(operation, _Mkdir):
            return type(self).mkdir.__wrapped__(self, operation.space_id, operation.path)
        if isinstance(operation, _Move):
            return type(self).move.__wrapped__(
                self, operation.space_id, operation.source, operation.destination
            )
        if isinstance(operation, _RemoveNode):
            return type(self).remove.__wrapped__(self, operation.space_id, operation.node)
        if isinstance(operation, _Restore):
            return type(self).restore.__wrapped__(
                self, operation.space_id, operation.node, recursive=operation.recursive,
            )
        raise TypeError(f"unsupported OrgSpace operation: {type(operation).__name__}")


    def _space_command_scope(self, space_id: str, operation: object) -> AbstractContextManager[None]:
        """Hook: bracket one command inside its space-lock hold."""

        return nullcontext()


    def _execute_space_state(
        self, space_id: str, command: _SpaceStateCommand
    ) -> _SpaceStateOutcome:
        self._space_state_context.running = True
        try:
            owner = self._batch_owner(space_id, command)
            if owner is not None:
                return self._execute_batch(space_id, command, owner)
            authority_lock = self._lock if space_id == "__directory__" else self._space_lock(space_id)
            with authority_lock, self._space_command_scope(space_id, command.operation):
                outcome, effects = self._run_command(command)
            self._submit_command_effects(command, effects)
            self._raise_interrupt(space_id, {command.operation_id: outcome})
            return outcome
        except BaseException:
            self._cancel_command_effect(command)
            raise
        finally:
            self._space_state_context.running = False

    def _absorb(self, error: BaseException) -> None:
        """Remember an interrupt until this turn's callers are answered."""

        if not isinstance(error, Exception) and type(error).__name__ != "PanicException":
            self._space_state_context.interrupt = error

    def _interrupted(self) -> bool:
        return getattr(self._space_state_context, "interrupt", None) is not None

    def _raise_interrupt(
        self, space_id: str, answers: Mapping[str, _SpaceStateOutcome]
    ) -> None:
        interrupt = getattr(self._space_state_context, "interrupt", None)
        if interrupt is None:
            return
        self._space_state_context.interrupt = None
        with self._lock:
            owner = self._space_state_owners.get(space_id)
            waiters = {
                key: owner.waiters.pop(key, None) for key in answers
            } if owner is not None else {}
        for key, waiter in waiters.items():
            if waiter is not None:
                waiter.value, waiter.error = answers[key].value, answers[key].error
                waiter.done.set()
        raise interrupt

    def _batch_owner(
        self, space_id: str, command: _SpaceStateCommand
    ) -> _SpaceStateOwner | None:
        if space_id == "__directory__" or not _batchable(command.operation):
            return None
        with self._lock:
            owner = self._space_state_owners.get(space_id)
            if owner is None or owner.abandoned or owner.commands.get(command.operation_id) is not command:
                return None
        return owner

    def _run_command(
        self, command: _SpaceStateCommand
    ) -> tuple[_SpaceStateOutcome, tuple[object, ...]]:
        self._effect_context.pending = []
        self._effect_context.committed = False
        try:
            value = self._execute_space_operation(command.operation)
            outcome = _SpaceStateOutcome(value=value)
        except BaseException as error:
            refused = isinstance(error, OrgFsError) and error.code != "unavailable"
            if self._effect_context.committed and not refused:
                self._absorb(error)
                outcome = _SpaceStateOutcome(error=self._frozen_failure(OrgFsError(
                    SUBMIT_OUTCOME_UNKNOWN,
                    {"commitState": "saved", "message": f"the write was saved, its reply failed: {error}"},
                )))
            elif isinstance(error, Exception):
                outcome = _SpaceStateOutcome(error=self._frozen_failure(error))
            else:
                raise
        finally:
            effects = tuple(self._effect_context.pending)
            del self._effect_context.pending
        return outcome, effects

    def _frozen_failure(self, error: BaseException) -> _SpaceStateFailure:
        details = getattr(error, "details", {})
        return _SpaceStateFailure(
            type(error).__name__,
            str(getattr(error, "code", "internal")),
            str(error.message if isinstance(error, (OrgFsError, StoreError)) else error),
            tuple(
                sorted(
                    (str(key), self._freeze_space_value(item))
                    for key, item in dict(details).items()
                )
            )
            if isinstance(details, Mapping)
            else (),
        )

    def _submit_command_effects(
        self, command: _SpaceStateCommand, effects: tuple[object, ...]
    ) -> None:
        if command.effect_operation_id is None:
            return
        try:
            self._submit_post_commit_effects(
                command.effect_operation_id,
                command.effect_generation,
                effects,
            )
        except BaseException as error:
            self._absorb(error)
            self._cancel_command_effect(command)
            self._logger(
                "error", "orgfs.effects.submit-failed", error=str(error) or type(error).__name__
            )

    def _batch_tables(self) -> tuple[dict[str, set[str]], dict[str, _Parked]]:
        tables = self.__dict__.get("_space_batch_tables")
        if tables is None:
            tables = self.__dict__.setdefault("_space_batch_tables", ({}, {}))
        return tables

    def _take_parked(self, command: _SpaceStateCommand) -> _SpaceStateOutcome | None:
        _started, parked = self._batch_tables()
        with self._lock:
            entry = parked.pop(command.operation_id, None)
        if entry is None:
            return None
        if entry.effects is not None:
            self._submit_command_effects(command, entry.effects)
        self._raise_interrupt(entry.space_id, {command.operation_id: entry.outcome})
        return entry.outcome

    def _drain_batch(
        self, space_id: str, leader: _SpaceStateCommand, owner: _SpaceStateOwner
    ) -> list[_SpaceStateCommand]:
        started_by_space, parked = self._batch_tables()
        members = [leader]
        with self._lock:
            live = owner.commands
            started = started_by_space.setdefault(space_id, set())
            started.intersection_update(live)
            for operation_id in [key for key, item in parked.items() if item.space_id == space_id]:
                if operation_id not in live:
                    parked.pop(operation_id, None)
            started.add(leader.operation_id)
            size = _payload_bytes(leader.operation)
            for operation_id, command in live.items():
                if len(members) >= BATCH_MAX_COMMANDS:
                    break
                if (
                    operation_id in started
                    or operation_id not in owner.submitted
                    or command.generation != leader.generation
                    or not _batchable(command.operation)
                ):
                    continue
                payload = _payload_bytes(command.operation)
                if size + payload > BATCH_MAX_BYTES:
                    continue
                members.append(command)
                started.add(operation_id)
                size += payload
        return members

    def _execute_batch(
        self, space_id: str, leader: _SpaceStateCommand, owner: _SpaceStateOwner
    ) -> _SpaceStateOutcome:
        members = self._drain_batch(space_id, leader, owner)
        results: _BatchResults = {}
        failure: BaseException | None = None
        try:
            with self._space_lock(space_id):
                self._run_batch(space_id, members, results)
        except BaseException as error:
            self._absorb(error)
            failure = error
        if len(results) < len(members):
            failure = failure or self._space_state_context.interrupt
            frozen = _SpaceStateOutcome(error=self._frozen_failure(failure))
            for command in members:
                results.setdefault(command.operation_id, (frozen, ()))
        _started, parked = self._batch_tables()
        with self._lock:
            for command in members[1:]:
                outcome, effects = results[command.operation_id]
                parked[command.operation_id] = _Parked(space_id, outcome, effects)
        outcome, effects = results[leader.operation_id]
        self._submit_command_effects(leader, effects)
        if self._interrupted():
            for command in members[1:]:
                self._submit_command_effects(command, results[command.operation_id][1])
                parked[command.operation_id].effects = None
            self._raise_interrupt(space_id, {key: answer for key, (answer, _effects) in results.items()})
        return outcome

    def _run_batch(
        self, space_id: str, members: list[_SpaceStateCommand], answers: _BatchResults
    ) -> None:
        opened = self._open_batch_store(space_id)
        if opened is None:
            self._run_unbatched(space_id, members, answers)
            return
        registry, buffer = opened
        results: _BatchResults = {}
        panicked = False
        with ExitStack() as scopes:
            try:
                for command in members:
                    scopes.enter_context(self._space_command_scope(space_id, command.operation))
                    buffered = buffer.commits
                    outcome = self._run_command(command)
                    results[command.operation_id] = outcome
                    if outcome[0].error is not None and buffer.commits > buffered:
                        buffer.poison(())
                    if buffer.poisoned:
                        break
            except BaseException as error:
                self._absorb(error)
                panicked = True
            finally:
                self._close_batch_store(registry, buffer)
            space = self._space(space_id)
            if panicked:
                self._reopen_after_broken(space)
                if self._interrupted():
                    return
            elif buffer.poisoned:
                self._recover_after_failure(space, registry, buffer.touched)
            else:
                self._effect_context.pending = []
                try:
                    failure = self._flush_batch(space, registry, buffer)
                finally:
                    batch_effects = tuple(self._effect_context.pending)
                    del self._effect_context.pending
                if failure is not None:
                    frozen = self._frozen_failure(failure)
                    for command in members:
                        own = results[command.operation_id][0]
                        answers[command.operation_id] = (
                            own if own.error is not None else _SpaceStateOutcome(error=frozen), ()
                        )
                    return
                carrier = next(
                    (command for command in members if command.effect_operation_id is not None), None
                )
                if carrier is not None and batch_effects:
                    outcome, effects = results[carrier.operation_id]
                    results[carrier.operation_id] = (outcome, effects + batch_effects)
                for command in members:
                    answers[command.operation_id] = self._stored_reply(
                        registry, command, *results[command.operation_id]
                    )
                return
        self._run_unbatched(space_id, members, answers)

    def _run_unbatched(
        self, space_id: str, members: list[_SpaceStateCommand], answers: _BatchResults
    ) -> None:
        with self._lock:
            registry = self._registries.get(space_id)
        for command in members:
            with self._space_command_scope(space_id, command.operation):
                try:
                    outcome, effects = self._run_command(command)
                except BaseException as error:
                    self._absorb(error)
                    outcome, effects = _SpaceStateOutcome(error=self._frozen_failure(error)), ()
                    self._reopen_after_broken(self._space(space_id))
                answers[command.operation_id] = (
                    self._stored_reply(registry, command, outcome, effects)
                    if registry is not None
                    else (outcome, effects)
                )
            if self._interrupted():
                return

    def _stored_reply(
        self, registry: Any, command: _SpaceStateCommand,
        outcome: _SpaceStateOutcome, effects: tuple[object, ...],
    ) -> tuple[_SpaceStateOutcome, tuple[object, ...]]:
        if not isinstance(command.operation, _StoredWriteText) or outcome.error is not None:
            return outcome, effects
        info = outcome.value
        text = self._stored_text(registry, info.doc_id) if info.doc_id else None
        return _SpaceStateOutcome(value=StoredWrite(info.version, text)), effects


    def _cancel_command_effect(self, command: _SpaceStateCommand) -> None:
        effect_id = command.effect_operation_id
        if effect_id is None:
            return
        with self._lock:
            lane = self._effect_lane
            waiter = self._effect_waiters.pop(effect_id, None)
        if lane is not None:
            lane.cancel_reservation(effect_id, command.effect_generation)
        if waiter is not None:
            waiter.set()


    def _on_space_state_command(
        self, space_id: str, command: object, *, owner: _SpaceStateOwner | None = None
    ) -> None:
        target_owner = owner if owner is not None else self._space_state_owners.get(space_id)
        if target_owner is None:
            return
        if isinstance(command, EffectCompleted):
            deferred_items: list[tuple[_SpaceStateCommand, _SpaceStateWaiter | None]] = []
            with self._lock:
                state_command = target_owner.commands.get(command.operation_id)
                if state_command is None or state_command.generation != command.generation:
                    waiter = None
                else:
                    target_owner.commands.pop(command.operation_id, None)
                    target_owner.submitted.discard(command.operation_id)
                    waiter = target_owner.waiters.pop(command.operation_id, None)
                if target_owner.abandoned and target_owner.deferred:
                    for item in target_owner.deferred:
                        target_owner.commands.pop(item.operation_id, None)
                        pending_waiter = target_owner.waiters.pop(item.operation_id, None)
                        deferred_items.append((item, pending_waiter))
                    target_owner.deferred.clear()
            target_owner.effects.acknowledge(command.operation_id, command.generation)
            if not target_owner.abandoned:
                self._pump_space_state(target_owner)
            for item, pending_waiter in deferred_items:
                self._cancel_command_effect(item)
                if pending_waiter is not None:
                    pending_waiter.error = _SpaceStateFailure(
                        "OrgFsError", "unavailable", "orgspace is closing", ()
                    )
                    pending_waiter.done.set()
            if waiter is not None:
                outcome = command.result
                if isinstance(outcome, _SpaceStateOutcome):
                    waiter.value = outcome.value
                    waiter.error = outcome.error
                else:
                    waiter.error = _SpaceStateFailure(
                        "RuntimeError", "internal", "invalid orgspace completion", ()
                    )
                waiter.done.set()
            if target_owner.abandoned:
                self._maybe_reschedule_settled_abandon(space_id, target_owner)
            return
        if not isinstance(command, _SpaceStateCommand):
            raise TypeError("orgspace actor received an invalid command")
        with self._lock:
            if target_owner.abandoned:
                waiter = target_owner.waiters.pop(command.operation_id, None)
                target_owner.commands.pop(command.operation_id, None)
            elif command.generation != target_owner.generation:
                return
            else:
                admission = target_owner.effects.submit(
                    EffectRequest(command.operation_id, command.generation, command)
                )
                if admission is AdmissionResult.ACCEPTED:
                    target_owner.deferred = [
                        item
                        for item in target_owner.deferred
                        if item.operation_id != command.operation_id
                    ]
                    target_owner.submitted.add(command.operation_id)
                    return
                if admission is AdmissionResult.OVERLOADED:
                    if all(
                        item.operation_id != command.operation_id
                        for item in target_owner.deferred
                    ):
                        target_owner.deferred.append(command)
                    return
                waiter = target_owner.waiters.pop(command.operation_id, None)
                target_owner.commands.pop(command.operation_id, None)
        self._cancel_command_effect(command)
        if waiter is not None:
            waiter.error = _SpaceStateFailure(
                "OrgFsError", "unavailable", "orgspace is closing", ()
            )
            waiter.done.set()
        if target_owner.abandoned:
            self._maybe_reschedule_settled_abandon(space_id, target_owner)


    def _pump_space_state(self, owner: _SpaceStateOwner) -> None:
        with self._lock:
            if owner.abandoned or not owner.deferred:
                return
            command = owner.deferred[0]
            admission = owner.effects.submit(
                EffectRequest(command.operation_id, command.generation, command)
            )
            if admission is AdmissionResult.ACCEPTED:
                owner.deferred.pop(0)
                owner.submitted.add(command.operation_id)


    def _on_space_state_event(
        self, space_id: str, event: ActorEvent, *, owner: _SpaceStateOwner | None = None
    ) -> None:
        if event.kind is not ActorEventKind.CHILD_RESTARTED:
            return
        with self._lock:
            target_owner = owner if owner is not None else self._space_state_owners.get(space_id)
            if target_owner is None or target_owner.abandoned or event.generation <= target_owner.generation:
                return
            target_owner.generation = event.generation
            deferred_ids = {command.operation_id for command in target_owner.deferred}
            replay = tuple(
                _SpaceStateCommand(
                    command.operation_id, event.generation, command.operation,
                    command.effect_operation_id, command.effect_generation,
                )
                for operation_id, command in target_owner.commands.items()
                if operation_id not in target_owner.submitted
            )
            for command in replay:
                target_owner.commands[command.operation_id] = command
            replacements = {command.operation_id: command for command in replay}
            target_owner.deferred = [
                replacements[command.operation_id]
                for command in target_owner.deferred
                if command.operation_id in replacements
            ]
        self._pump_space_state(target_owner)
        for command in replay:
            if command.operation_id in deferred_ids:
                continue
            admission = target_owner.runtime.tell(command)
            if admission is not AdmissionResult.ACCEPTED:
                with self._lock:
                    if target_owner.abandoned:
                        return
                    if all(
                        item.operation_id != command.operation_id
                        for item in target_owner.deferred
                    ):
                        target_owner.deferred.append(command)
                self._pump_space_state(target_owner)


    def write_text_stored(
        self, space_id: str, node: Any, content: str, **options: Any
    ) -> StoredWrite:
        """``write_text`` whose reply carries the durably stored text (``StoredWrites``)."""

        if getattr(self._space_state_context, "running", False):
            return StoredWrite(self.write_text(space_id, node, content, **options).version, None)
        plain = self._make_space_operation(
            type(self).write_text, (space_id, node, content), options
        )
        stored = _StoredWriteText(
            **{field.name: getattr(plain, field.name) for field in fields(plain)}
        )
        return self._submit_space_state(
            type(self).write_text, (space_id, node, content), options, operation=stored
        )

    def _submit_space_state(
        self, method: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any],
        *, operation: Any = None,
    ) -> Any:
        if operation is None:
            operation = self._make_space_operation(method, args, kwargs)
        space_id = (
            "__directory__" if isinstance(operation, _CreateSpace) else operation.space_id
        )
        with self._lock:
            if space_id in self._detached_spaces:
                raise OrgFsError("unknown-space", {"spaceId": space_id})
        owner = self._ensure_space_state_owner(space_id)
        operation_id = uuid.uuid4().hex
        effect_id: str | None = None
        effect_generation = self._effect_generation
        waiter = _SpaceStateWaiter(threading.Event())
        with self._lock:
            if self._space_state_closing:
                raise OrgFsError("unavailable", {"message": "orgfs is closing"})
            if space_id in self._detached_spaces:
                raise OrgFsError("unknown-space", {"spaceId": space_id})
            if len(owner.commands) >= _SPACE_STATE_CAPACITY:
                raise OrgFsError(
                    "resource-exhausted",
                    {"message": "orgspace total custody is full"},
                )
            if self._needs_post_commit_effects():
                self._ensure_effect_lane()
                effect_id = uuid.uuid4().hex
                admission = self._effect_lane.reserve(effect_id, effect_generation)
                if admission is not AdmissionResult.ACCEPTED:
                    raise OrgFsError(
                        "resource-exhausted",
                        {
                            "message": "orgfs post-commit effect lane is "
                            + admission.value
                        },
                    )
                self._effect_waiters[effect_id] = threading.Event()
            command = _SpaceStateCommand(
                operation_id, owner.generation, operation, effect_id, effect_generation
            )
            owner.commands[operation_id] = command
            owner.waiters[operation_id] = waiter
        while True:
            admission = owner.runtime.tell(command)
            if admission is AdmissionResult.ACCEPTED:
                break
            with self._lock:
                current = owner.commands.get(operation_id)
                if (
                    admission is AdmissionResult.CLOSED
                    and current is not None
                    and current.generation != command.generation
                ):
                    command = current
                    continue
                owner.commands.pop(operation_id, None)
                owner.waiters.pop(operation_id, None)
                if effect_id is not None:
                    self._effect_lane.cancel_reservation(effect_id, effect_generation)
                    self._effect_waiters.pop(effect_id, None)
            raise OrgFsError(
                "resource-exhausted" if admission is AdmissionResult.OVERLOADED else "unavailable",
                {"message": "orgspace actor admission was " + admission.value},
            )
        waiter.done.wait()
        if effect_id is not None and not getattr(
            self._effect_context, "in_effect_worker", False
        ):
            self._wait_for_effect(effect_id)
        if waiter.error is not None:
            error = waiter.error
            details = dict(error.details)
            if error.kind == "OrgFsError":
                raise OrgFsError(error.code, {**details, "message": error.message})
            if error.kind == "StoreError":
                raise StoreError(error.code, error.message, **details)
            if error.kind == "ValueError":
                raise ValueError(error.message)
            if error.kind == "TypeError":
                raise TypeError(error.message)
            if error.kind in {"FileNotFoundError", "PermissionError", "OSError"}:
                error_type = {
                    "FileNotFoundError": FileNotFoundError,
                    "PermissionError": PermissionError,
                    "OSError": OSError,
                }[error.kind]
                raise error_type(error.message)
            raise RuntimeError(error.message)
        return waiter.value


def _frozen_guards(guards: object) -> tuple[tuple[str, str | None], ...]:
    """Freeze ``write_text``'s ``(path, expected_version)`` guards; ``None`` means absent."""

    if guards is None:
        return ()
    try:
        pairs = tuple(tuple(pair) for pair in guards)  # type: ignore[union-attr]
    except TypeError:
        raise OrgFsError("invalid-argument", {"message": "guards must be (path, version) pairs"}) from None
    if any(
        len(pair) != 2 or type(pair[0]) is not str or (pair[1] is not None and type(pair[1]) is not str)
        for pair in pairs
    ):
        raise OrgFsError("invalid-argument", {"message": "guards must be (path, version) pairs"})
    return tuple((pair[0], pair[1]) for pair in pairs)
