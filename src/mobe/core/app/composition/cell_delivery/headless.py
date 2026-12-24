"""The one production builder of headless cell dispatch envelopes (M′ M3/M4).

Decision notes (cell model I5-2 parts B/C):

- ``build_headless_envelope`` is the single production construction point of
  a turn ``CellDispatchEnvelope``.  It accepts only the snapshot that was
  just read, the entry member that snapshot published and the already
  captured immutable delivery; it never accepts a caller- or member-supplied
  member.  The stamp's epoch/revision are the snapshot's diagnostics — they
  never authorise and never revoke.
- ``build_steer_envelope`` re-stamps an in-flight turn's stamp for the one
  steered delivery id.  It reads no snapshot: a steer keeps the original
  member even after the entry moved to another member (M′ M6).
- ``HeadlessCellDelivery`` implements ``CellDeliveryPort`` over two
  injected read callables: the worker's cell id (from the agent registry)
  and the cell actor registry's published snapshot.  Both are memory reads
  behind short locks; neither waits on a cell handler, the inbox or a
  harness.  When the cell world is not composed yet the port answers None
  on every call and the bridge leaves its rows pending.
- ``explicit_handoff`` is the same routing rule for a member that names its
  label itself.  It answers the next member only and builds no envelope.  The
  first hop belongs to the published entry; a later hop to a current member.
  An address can stand for more than one name, so the caller offers every name
  and exactly one must be a member.  Only a harness member can be the next one.
- ``handed_work`` is optional and answers nobody by default.  An actor that is
  not the entry is admitted to read only while it holds a row handed to it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from mobe.core.runtime.ports import HarnessDelivery
from mobe.kernel import member_actor_parts, parse_agent_uri
from mobe.core.domain.cells.actor.contracts import (
    CellDispatchEnvelope,
    CellDispatchStamp,
    DISPATCH_STEER,
    DISPATCH_TURN,
)
from mobe.core.domain.cells.actor.routing import (
    CellTerminalAction,
    OUTCOME_DONE,
    OUTCOME_REFUSED,
    resolve_terminal_routing,
)
from mobe.core.domain.cells.actor.snapshot import (
    CellActorSnapshot,
    headless_admission,
)
from mobe.core.app.composition.cell_delivery.port import (
    CellTerminalRoute,
    InteractiveAdmission,
)


def admitted_entry_member(cell_id: str, snapshot: CellActorSnapshot | None) -> str | None:
    """Resolve one committed entry for this cell only, for reading and dispatch."""
    if snapshot is None or snapshot.cell_id != cell_id:
        return None
    decision = headless_admission(snapshot)
    return decision.member if decision.admitted else None


def build_headless_envelope(
    snapshot: CellActorSnapshot,
    member: str,
    delivery: HarnessDelivery,
) -> CellDispatchEnvelope:
    """Mint the turn envelope of one admitted snapshot read.

    ``member`` must be exactly the entry member the snapshot published; the
    stamp pairs it with the effective revision of the structure that carries
    the entry.  The envelope's origin ids are the input's own settlement
    ids, so the stamp can never describe a different work item.
    """

    if member != snapshot.entry_member:
        raise ValueError("the stamped member must be the snapshot's entry member")
    members = tuple(delivery.message_ids) if delivery.message_ids else ()
    origin = members if members else (delivery.delivery_id,)
    stamp = CellDispatchStamp(
        cell_id=snapshot.cell_id,
        member=member,
        epoch=snapshot.epoch,
        revision=snapshot.effective_revision,
        origin_message_ids=origin,
    )
    return CellDispatchEnvelope(
        stamp=stamp, input=delivery, hop_index=0, dispatch_kind=DISPATCH_TURN
    )


def build_steer_envelope(
    stamp: CellDispatchStamp, delivery_id: str
) -> CellDispatchEnvelope:
    """Mint the steer envelope of one in-flight delivery (M′ M6)."""

    steered = replace(stamp, origin_message_ids=(delivery_id,))
    return CellDispatchEnvelope(
        stamp=steered, input=None, hop_index=0, dispatch_kind=DISPATCH_STEER
    )


def build_next_hop_envelope(
    snapshot: CellActorSnapshot,
    member: str,
    delivery: HarnessDelivery,
    *,
    hop_index: int,
) -> CellDispatchEnvelope:
    """Mint the turn envelope for the next hop inside an admitted cell."""

    routed_delivery = (
        delivery if delivery.recipient == member else replace(delivery, recipient=member)
    )
    members = tuple(routed_delivery.message_ids) if routed_delivery.message_ids else ()
    origin = members if members else (routed_delivery.delivery_id,)
    stamp = CellDispatchStamp(
        cell_id=snapshot.cell_id,
        member=member,
        epoch=snapshot.epoch,
        revision=snapshot.effective_revision,
        origin_message_ids=origin,
    )
    return CellDispatchEnvelope(
        stamp=stamp,
        input=routed_delivery,
        hop_index=hop_index,
        dispatch_kind=DISPATCH_TURN,
    )


@dataclass(frozen=True, slots=True)
class MemberHandoffRoute:
    """The next member of an explicit handoff, or why there is none."""

    action: str
    member: str | None = None
    hop_index: int = 0


NOT_HOLDER = "not_holder"
HARNESS_ROLE = "harness"


def _nobody_holds_handed_work(_actor: str) -> tuple[str, tuple[str, ...]] | None:
    return None


def _one_member(snapshot: CellActorSnapshot, names: tuple[str, ...]) -> str | None:
    found = {item.name for item in snapshot.members if item.name in names}
    return found.pop() if len(found) == 1 else None


class HeadlessCellDelivery:
    """The bridge-side port over the app's published cell snapshots."""

    def __init__(
        self,
        cell_of_worker: Callable[[str], str | None],
        snapshot_of_cell: Callable[[str], CellActorSnapshot | None],
        handed_work: Callable[
            [str], tuple[str, tuple[str, ...]] | None
        ] = _nobody_holds_handed_work,
    ) -> None:
        self._handed_work = handed_work
        self._cell_of_worker = cell_of_worker
        self._snapshot_of_cell = snapshot_of_cell

    def headless_envelope(
        self, worker: str, delivery: HarnessDelivery
    ) -> CellDispatchEnvelope | None:
        cell_id = self._cell_of_worker(worker)
        if cell_id is None:
            return None
        try:
            snapshot = self._snapshot_of_cell(cell_id)
        except Exception:  # noqa: BLE001 - a failed read defers this delivery
            return None
        entry = admitted_entry_member(cell_id, snapshot)
        if snapshot is None or entry is None:
            return None
        address = parse_agent_uri(delivery.recipient)
        member = member_actor_parts(address[2]) if address is not None else None
        if member is not None and member != (worker, entry):
            return None
        return build_headless_envelope(snapshot, entry, delivery)

    def steer_envelope(
        self, stamp: CellDispatchStamp | None, delivery_id: str
    ) -> CellDispatchEnvelope | None:
        if stamp is None:
            return None
        return build_steer_envelope(stamp, delivery_id)

    def interactive_admission(self, actor: str) -> InteractiveAdmission | None:
        """Admit the published entry, or a member that holds handed work."""

        return self._entry_admission(actor) or self._handed_admission(actor)

    def _handed_admission(self, actor: str) -> InteractiveAdmission | None:
        try:
            held = self._handed_work(actor)
            if held is None:
                return None
            worker, names = held
            cell_id = self._cell_of_worker(worker)
            snapshot = self._snapshot_of_cell(cell_id) if cell_id is not None else None
        except Exception:  # noqa: BLE001 - a failed read admits nobody
            return None
        if snapshot is None or not headless_admission(snapshot).admitted:
            return None
        member = _one_member(snapshot, names)
        if member is None:
            return None
        return InteractiveAdmission(
            cell_id=snapshot.cell_id,
            member=member,
            epoch=snapshot.epoch,
            revision=snapshot.effective_revision,
        )

    def explicit_handoff(
        self, worker: str, *, members: tuple[str, ...], label: str, hop_index: int
    ) -> MemberHandoffRoute:
        """Route work that one of ``members`` of ``worker``'s cell hands on."""

        cell_id = self._cell_of_worker(worker)
        snapshot: CellActorSnapshot | None = None
        if cell_id is not None:
            try:
                snapshot = self._snapshot_of_cell(cell_id)
            except Exception:  # noqa: BLE001 - a failed snapshot read routes nothing
                snapshot = None
        member = _one_member(snapshot, members) if snapshot is not None else None
        decision = resolve_terminal_routing(
            snapshot,
            from_member=member or members[0],
            outcome="next",
            label=label,
            hop_index=hop_index,
        )
        if decision.action in {CellTerminalAction.PENDING, CellTerminalAction.RETIRED}:
            return MemberHandoffRoute(decision.action.value)
        assert snapshot is not None and cell_id is not None
        entry = admitted_entry_member(cell_id, snapshot)
        if entry is None:
            return MemberHandoffRoute(CellTerminalAction.PENDING.value)
        if member is None or (hop_index == 0 and member != entry):
            return MemberHandoffRoute(NOT_HOLDER)
        if all(
            item.name != decision.member or item.role != HARNESS_ROLE
            for item in snapshot.members
        ):
            return MemberHandoffRoute(CellTerminalAction.DONE.value)
        return MemberHandoffRoute(
            decision.action.value, decision.member, decision.hop_index
        )

    def _entry_admission(self, actor: str) -> InteractiveAdmission | None:
        cell_id = self._cell_of_worker(actor)
        if cell_id is None:
            return None
        try:
            snapshot = self._snapshot_of_cell(cell_id)
        except Exception:  # noqa: BLE001
            return None
        decision = headless_admission(snapshot)
        if not decision.admitted or decision.member != actor:
            return None
        assert snapshot is not None
        return InteractiveAdmission(
            cell_id=snapshot.cell_id,
            member=decision.member,
            epoch=snapshot.epoch,
            revision=snapshot.effective_revision,
        )

    def next_hop_route(
        self,
        worker: str,
        *,
        delivery: HarnessDelivery,
        outcome: str,
        label: str | None = None,
        stamp: CellDispatchStamp | None = None,
        hop_index: int = 0,
    ) -> CellTerminalRoute:
        """Resolve one completed turn into a bridge-consumable cell action."""

        from_member = stamp.member if stamp is not None else worker
        if outcome in {OUTCOME_REFUSED, OUTCOME_DONE}:
            decision = resolve_terminal_routing(
                None,
                from_member=from_member,
                outcome=outcome,
                label=label,
                hop_index=hop_index,
            )
            return CellTerminalRoute(
                action=decision.action.value,
                reason=decision.reason,
            )
        cell_id = stamp.cell_id if stamp is not None else self._cell_of_worker(worker)
        snapshot: CellActorSnapshot | None = None
        if cell_id is not None:
            try:
                snapshot = self._snapshot_of_cell(cell_id)
            except Exception:  # noqa: BLE001 - a failed snapshot read keeps work pending
                return CellTerminalRoute(action=CellTerminalAction.PENDING.value)
        resolved_from = (
            stamp.member
            if stamp is not None
            else (
                snapshot.entry_member
                if snapshot is not None and snapshot.entry_member is not None
                else worker
            )
        )
        decision = resolve_terminal_routing(
            snapshot,
            from_member=resolved_from,
            outcome=outcome,
            label=label,
            hop_index=hop_index,
        )
        if decision.action is not CellTerminalAction.HOP:
            return CellTerminalRoute(
                action=decision.action.value,
                reason=decision.reason,
            )
        assert snapshot is not None and decision.member is not None
        envelope = build_next_hop_envelope(
            snapshot,
            decision.member,
            delivery,
            hop_index=decision.hop_index,
        )
        return CellTerminalRoute(
            action=decision.action.value,
            envelope=envelope,
            used_fail_open=decision.used_fail_open,
        )


__all__ = [
    "HeadlessCellDelivery",
    "MemberHandoffRoute",
    "NOT_HOLDER",
    "build_headless_envelope",
    "build_next_hop_envelope",
    "build_steer_envelope",
]
