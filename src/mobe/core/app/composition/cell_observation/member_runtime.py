"""Read fenced execution facts for an active cell's registered local harness."""

from dataclasses import replace
from functools import cached_property

from mobe.kernel import agent_uri_actor
from mobe.core.domain.cells.ports import CellActorState, CellMemberPhase
from mobe.core.runtime.ports.interface import RunFacts

from .cell_states import facts_for


def _cell_run_facts(current, snapshot, entity):
    return replace(current, source_epoch=f"{snapshot.epoch}:{current.source_epoch}",
                   provider_block=current.provider_block or entity.block is not None)


class MemberObservations:
    """One request cut. Shared owner reads are taken at most once for the fleet."""

    def __init__(self, harnesses, stops, identities):
        self.harnesses = harnesses
        self.stops = stops or {}
        self.identities = identities

    @cached_property
    def managed(self):
        return self.harnesses.read_run_facts() if self.harnesses is not None else {}

    def _binding_fence(self, entity):
        if not callable(getattr(self.identities, "read_binding_key", None)):
            return None
        current = self.identities.read_agent(entity.uri)
        if current is None or current.entity_token != entity.entity_token:
            return None
        return self.identities.read_binding_key(entity.uri)

    def terminal_for(self, entity, member, fence):
        if fence is None or member.role != "harness" or not member.kind:
            return None
        revision, harness, runtime, _session = fence
        names = {member.name}
        if member.name == entity.uri:
            if harness is not None and (harness != member.kind or runtime != "interactive"):
                return None
            names.add(entity.actor)
        keys = ((f"{member.kind}:{name}", entity.entity_token, revision) for name in names)
        matches = [self.managed[key] for key in keys if key in self.managed]
        if len(matches) == 1 and isinstance(matches[0], RunFacts) and matches[0].terminal_observed:
            return matches[0]
        return None

    def terminal_rows(self, snapshot, entity, reconcile):
        if snapshot.source_stale or snapshot.state is not CellActorState.ACTIVE:
            return {}
        waiting = set()
        if (reconcile is not None and reconcile.cell_id == snapshot.cell_id
                and reconcile.agent_id == entity.agent_id and reconcile.revision == snapshot.revision
                and reconcile.effective_revision == snapshot.effective_revision):
            waiting = {row.name for row in reconcile.members if row.waiting_for_restart_turn}
        fence = self._binding_fence(entity)
        if fence is None:
            return {}
        rows = {}
        for member in snapshot.members:
            if member.phase in {CellMemberPhase.STOPPED, CellMemberPhase.FAILED}:
                continue
            facts = self.terminal_for(entity, member, fence)
            if facts is None or facts.exit_verified:
                continue
            current = facts.contact_current and not facts.conflict and not facts.resync_required
            rows[member.name] = {
                "status": facts.terminal_status if current else None,
                "statusKind": facts.terminal_status_kind if current else None,
                "statusSinceMs": facts.terminal_status_since_ms if current else None,
                "waitingForTurnEnd": member.name in waiting,
            }
        return rows if self._binding_fence(entity) == fence else {}

    def read(self, snapshot, entity, binding):
        actor = entity.uri
        facts = facts_for(snapshot, actor)
        if snapshot is None:
            return facts
        if snapshot.source_stale:
            return replace(facts, contact_current=False)
        if snapshot.state is not CellActorState.ACTIVE:
            return facts
        selected = snapshot.entry_member or actor
        entry = next((m for m in snapshot.members if m.name == selected and m.role == "harness"), None)
        if entry is not None and entry.phase in {CellMemberPhase.MISSING, CellMemberPhase.READY, CellMemberPhase.IN_TURN}:
            fence = self._binding_fence(entity)
            terminal = self.terminal_for(entity, entry, fence)
            if terminal is not None:
                if self._binding_fence(entity) != fence:
                    return RunFacts(source_epoch=snapshot.epoch, conflict=True)
                active = snapshot.active_work
                if active is not None and active.member == entry.name and not terminal.open_count:
                    terminal = replace(terminal, open_count=1, since_ms=active.started_at_ms)
                return _cell_run_facts(terminal, snapshot, entity)
        member = next((m for m in snapshot.members if m.name == actor and m.role == "harness"), None)
        if member is None or member.phase is not CellMemberPhase.MISSING:
            return facts
        if binding is None:
            # A stop targets an immutable URI. A reused display name or an
            # unbound identity alone provides no evidence that a process exited.
            if entity.agent_id and agent_uri_actor(actor) == entity.agent_id:
                receipt = self.stops.get(actor)
                if receipt:
                    return RunFacts(source_epoch=f"{snapshot.epoch}:{receipt}",
                                    known=True, exit_verified=True, process_exit_supported=True)
            return facts
        if binding.runtime != "headless" or (member.kind and member.kind != binding.harness):
            return facts
        key = (f"{binding.harness}:{entity.actor}", entity.entity_token, binding.revision)
        current = self.managed.get(key)
        if current is None:
            return facts
        return _cell_run_facts(current, snapshot, entity)
