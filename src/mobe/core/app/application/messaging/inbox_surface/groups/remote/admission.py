"""One-use policy for an authority-confirmed group request.

The authority must supply a current authenticated peer receipt (never a text
claim), root read and caller identities. Approval and revocation belong to
the manager. Execution is a pure reduction for a serialized authority commit:
the deterministic group entry witnesses consumption after interruption.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256

from mobe.core.domain.messaging.interface import (
    DeliveryLifecycle, EVENT_MEMBER_ADDED, GroupEntry, GroupRead, InboxMessage, MEMBER_AGENT, MEMBER_USER, SystemEvent,
)
from mobe.kernel import (
    canonical_user_uri, is_agent_id_segment, is_group_id_segment, is_user_id_segment, parse_agent_uri,
)

from .. import requests
from ..members import Candidate
from . import seats


@dataclass(frozen=True, slots=True)
class Receipt:
    """Facts asserted by the requesting device over a verified seat, matched to the local inbox."""

    request: str
    conversation: str
    applicant: str
    device: str
    recipient: str
    root: str
    title: str
    digest: str
    pin: str


@dataclass(frozen=True, slots=True)
class Decision:
    receipt: Receipt
    manager: str
    receptionist: str
    join: str
    target: str
    scope: str
    seat: str
    head: str
    phase: str = "pending"
    approved_entry: GroupEntry | None = None

    def review(self, caller: str, *, revoke: bool, at: int) -> "Decision":
        allowed = ("pending", "approved") if revoke else ("pending",)
        if caller != self.manager or self.phase not in allowed:
            raise PermissionError("only the manager can review a live application")
        if revoke:
            return replace(self, phase="revoked", approved_entry=None)
        key = requests._entry_id("group-admission", self.receipt.root, self.receipt.request)
        candidate = Candidate(self.target, MEMBER_USER, self.target.removeprefix("user:"))
        member = requests._member(candidate, at=at, added_by=self.receptionist)
        change = SystemEvent(EVENT_MEMBER_ADDED, self.target, member, scope=self.scope, seat=self.seat)
        writer = parse_agent_uri(self.receipt.recipient)[1]
        entry = requests._system(writer, self.receipt.root, key, caller, at, change)
        return replace(self, phase="approved", approved_entry=entry)

    def _execute(self, caller: str, current: "Decision", *, now: int) -> tuple["Decision", GroupEntry]:
        """Compare against a freshly verified application inside the authority transaction."""
        if self.phase != "approved" or caller != self.receptionist or not self.approved_entry:
            raise PermissionError("no current grant for this caller")
        entry = self.approved_entry
        if current.review(self.manager, revoke=False, at=entry.created_at_ms) != self:
            raise PermissionError("no matching one-use approval")
        if not entry.created_at_ms <= now < entry.created_at_ms + 60_000:
            raise PermissionError("expired approval")
        return replace(self, phase="consumed"), entry


def peer_receipt(route: seats.Route, root: str, fields: dict[str, str]) -> Receipt:
    """Accept only intent fields from an authenticated group query. Both identities come from its route."""
    keys = {"request", "conversation", "recipient", "title", "digest"}
    if (not isinstance(fields, dict) or set(fields) != keys
            or not all(isinstance(value, str) and value.strip() for value in fields.values())
            or len(fields["digest"]) != 64):
        raise PermissionError("missing or unexpected request fields")
    return Receipt(
        fields["request"], fields["conversation"], canonical_user_uri(route.peer["uid"]),
        route.peer["deviceId"], fields["recipient"], root, fields["title"], fields["digest"], route.pin,
    )


def inspect_request(
    app, receipt: Receipt, original: InboxMessage, read: GroupRead, *, matches: tuple[str, ...],
) -> Decision:
    """A name only disambiguates an already bound root. Never infer identity from a message body."""
    agent = parse_agent_uri(receipt.recipient)
    if (read.pending or read.group_id or not read.entries or not is_group_id_segment(receipt.root)
            or not receipt.title.strip() or matches != (receipt.root,) or receipt.title != read.state.title
            or any(row.conversation_id != receipt.root for row in read.entries)
            or agent is None or agent[:2] != (app.owner, app.node_id) or not is_agent_id_segment(agent[2])
            or not receipt.request or not receipt.conversation or is_group_id_segment(receipt.conversation)
            or original.lifecycle != DeliveryLifecycle.DURABLE_SERVICE or not original.payload
            or original.intent != "request" or original.message_id != receipt.request
            or original.conversation_id != receipt.conversation or original.sender != receipt.applicant
            or original.origin_node != receipt.device or original.recipient != receipt.recipient
            or sha256(original.payload).hexdigest() != receipt.digest):
        raise PermissionError("application does not match the exact direct request and root")
    key = requests._entry_id("group-admission", receipt.root, receipt.request)
    if any(row.entry_id == key for row in read.entries):
        raise PermissionError("request was already consumed")
    manager = canonical_user_uri(app.owner)
    owner = read.state.member(manager)
    actor = read.state.member(agent[2])
    join = dict(read.state.join_ids).get(agent[2])
    if (read.state.created_by != manager or not owner or not owner.manager
            or not actor or actor.kind != MEMBER_AGENT or actor.address != receipt.recipient or not join):
        raise PermissionError("no current local receptionist in this root")
    routes = [r for r in seats.routes_for(app, form="either")
              if r.local.get("owner") == app.owner and r.local["deviceId"] == app.node_id
              and seats.authority_matches(read, r) and seats.owns(app, r, app.owner)
              and r.peer["deviceId"] == receipt.device and is_user_id_segment(r.peer["uid"])
              and canonical_user_uri(r.peer["uid"]) == receipt.applicant and r.pin == receipt.pin]
    if len(routes) != 1:
        raise PermissionError("requesting seat is absent or ambiguous")
    route, = routes
    scope = seats.scope(route)
    target = canonical_user_uri(route.peer["owner"])
    if (read.state.member(target) or route.local["uid"] == route.peer["uid"]
            or any(e.system and e.system.scope not in (None, scope) for e in read.entries)):
        raise PermissionError("member already present or root scoped elsewhere")
    head = sha256("\n".join(row.to_line() for row in read.entries).encode()).hexdigest()
    return Decision(receipt, manager, agent[2], join, target, scope, seats.binding(route), head)


def execute(
    app, decisions: Mapping[str, Decision], caller: str, receipt: Receipt, original: InboxMessage,
    read: GroupRead, *, matches: tuple[str, ...], now: int,
) -> tuple[Decision, GroupEntry]:
    """Reduce a fresh authority snapshot. The caller supplies no grant or member event."""
    grant = decisions.get(receipt.request)
    if not grant or grant.receipt != receipt or not grant.approved_entry:
        raise PermissionError("no active approval for this request")
    current = inspect_request(app, receipt, original, read, matches=matches)
    if any(row.created_at_ms >= grant.approved_entry.created_at_ms for row in read.entries):
        raise PermissionError("root advanced after approval")
    return grant._execute(caller, current, now=now)
