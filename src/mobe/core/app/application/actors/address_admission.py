# Decision record (UUID addressing §2.3, docs/design/uuid-addressing-implementation-2026-11-03.md):
# - Ruling U1 (no compatibility window): once id-form minting is on, a local
#   agent URI whose actor segment is a name of a live registered agent (its
#   actor or display name) is refused with AGENT_ADDRESS_RETIRED carrying
#   that agent's id address.  A name no live agent holds -- a destroyed
#   agent's name or a previous display name included -- is an ordinary
#   unregistered name (owner decision 2026-11-19: no name tombstone), so it
#   follows the unclaimed-name rule below; once a new agent takes the name,
#   the name URI is refused with the new agent's id address and never
#   delivered to it.
# - An a.<id> segment with no live agent is TARGET_UNRESOLVED (fatal).
# - HQ question Q2 is still open: refusing a name that nothing on this node
#   claims changes the shipped message.send behaviour (it used to queue with
#   a TARGET_UNRESOLVED code).  That refusal lives alone in
#   _refuse_unclaimed_local_name so it can be dropped if HQ rules otherwise.
# - Daemon service actors (RESERVED_AGENT_ACTOR_NAMES, pac-expansion) have
#   no registry record and keep their name addresses; unregistered
#   streaming harnesses and interactive sessions stay claimed through the
#   same predicate the queue telemetry already used.  squire is not a
#   service actor (Allen 2026-11-06): it is an ordinary registered agent,
#   so its name address is retired like any other agent's.
# - The delivery side shares the claim: _local_recipient_claimed is injected
#   into the inbox and the local-first transport by wiring, so an unclaimed
#   self-node recipient ends in a terminal failure instead of ACK_RECEIVED
#   and a row nobody drains.  Every check is a no-op with the switch off.
# - A registry record claims only its stored (id) URI on the delivery side:
#   no agent reads rows at a name URI (the pre-flip read alias D4 is gone),
#   so a row in flight to a name URI -- a destroyed agent's included --
#   is unclaimed and fails terminally instead of reaching a new agent that
#   took the name.  Unregistered claimants keep their claim.
# - message.reply checks the stored sender the same way.  With the switch
#   off a reply to a self-node name nothing claims still queues: the
#   local-first transport commits it into the durable inbox and the read
#   side canonicalizes the same way.
# - A session-fenced call at a local a.<id> with no live agent is refused
#   with SESSION_SUPERSEDED, the code a destroyed agent's retired session
#   already gets: a carrier goes quiet on it.  TARGET_UNRESOLVED stays the
#   send-boundary code; carriers treat it as transient and would retry.
#   (The session.register flip that keyed registrations by the official
#   address left with the legacy session methods, S9.)
# - A new message.send to a local member that is not its cell's entry is
#   refused with UNSUPPORTED_TARGET (#2484): the daemon reads the agent's inbox
#   and the entry member's only, so such a message was accepted and never
#   handled.  An unknown entry refuses nothing.  Replies and plugin answers
#   keep their path, because the member they answer wrote first.
# - Members of one cell write to each other (#2467).  The sender is the identity
#   the session fence proved, never a name in the request, and both ends must be
#   the same registry record: a member with the same name in another cell is an
#   outsider.  Both must still be in the cell, because the program of a removed
#   member can run a moment longer and nobody would read the message after that.
# - A member that is not running claims nothing.  Its refusal keeps the code
#   TARGET_UNRESOLVED and says how to start it.
"""Send-boundary and delivery-side admission of local agent addresses."""

from __future__ import annotations


from mobe.kernel import (
    RESERVED_AGENT_ACTOR_NAMES,
    DaemonRequestError,
    canonical_agent_uri,
    ipc_errors,
    is_agent_id_segment,
    member_actor_parts,
    parse_agent_uri,
)

SERVICE_ACTOR_NAMES = RESERVED_AGENT_ACTOR_NAMES | frozenset({"pac-expansion"})


def _switch_on() -> bool:
    from mobe.identity import id_form_minting

    return id_form_minting()


class _AgentAddressAdmissionMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _local_address(self, target: str) -> tuple[str, str] | None:
        """``(owner, segment)`` when this node is the authority for ``target``."""

        parsed = parse_agent_uri(target)
        if parsed is None or parsed[1] != self.node_id:
            return None
        owner, _node, segment = parsed
        if owner != self.owner:
            return None
        return owner, segment

    def _registered_at(self, target: str) -> bool:
        """With the switch on, a live record stored at exactly ``target``."""

        if not _switch_on():
            return False
        try:
            agent = self.agents.get(target)
        except Exception:  # noqa: BLE001
            return False
        return agent is not None and agent.uri == target

    def _refuse_retired_local_address(self, target: str) -> None:
        """Refuse a local name address of a live registered agent."""

        if not _switch_on():
            return
        local = self._local_address(target)
        if local is None or is_agent_id_segment(local[1]):
            return
        agent = self.agents.get(target)
        if agent is not None and agent.owner == self.owner:
            if agent.uri == target:
                return
            raise DaemonRequestError(
                ipc_errors.AGENT_ADDRESS_RETIRED,
                f"agent address {target!r} is retired: agents are addressed "
                f"by id now; use {agent.uri!r}",
                {"target": target, "address": agent.uri, "agentId": agent.agent_id},
            )

    def _dead_local_agent_id(self, target: str) -> bool:
        """With the switch on, a local ``a.`` id address no live agent has."""

        if not _switch_on():
            return False
        local = self._local_address(target)
        return (
            local is not None
            and is_agent_id_segment(local[1])
            and self.agents.get(target) is None
        )

    def _refuse_unresolved_local_target(self, target: str) -> None:
        """Refuse a local id with no live agent, then an unclaimed name."""

        if not _switch_on():
            return
        local = self._local_address(target)
        if local is None:
            return
        if is_agent_id_segment(local[1]):
            if self._dead_local_agent_id(target):
                raise DaemonRequestError(
                    ipc_errors.TARGET_UNRESOLVED,
                    f"no live agent has the id address {target!r} on this node",
                    {"target": target},
                )
            return
        self._refuse_unclaimed_local_name(target)

    def _refuse_dead_session_address(self, actor: str) -> None:
        """Refuse a session at a local ``a.`` id no live agent has.

        The answer is SESSION_SUPERSEDED, as for a destroyed agent's retired
        session, so no session is ever kept at a dead incarnation's id.  It
        carries no data: every spec declares SESSION_SUPERSEDED without a
        data schema (the release contract), and the actor is in the message.
        """

        if self._dead_local_agent_id(actor):
            raise DaemonRequestError(
                ipc_errors.SESSION_SUPERSEDED,
                f"no live agent has the id address {actor!r} on this node "
                "(destroyed or unknown); this session is permanently retired",
            )

    def _refuse_unclaimed_local_name(self, target: str) -> None:
        """HQ Q2: refuse a local name address nothing on this node claims."""

        if not self._local_recipient_claimed(target):
            found = self._address_member(target)
            if found is not None and found[1] != found[0].uri:
                agent, member = found
                raise DaemonRequestError(
                    ipc_errors.TARGET_UNRESOLVED,
                    f"member {member!r} of agent {agent.actor!r} is not running, so nobody would read the "
                    f"message and it was not sent; see `mobe agent cell show {agent.actor}`, start it with "
                    f"`mobe agent start HARNESS --name {agent.actor} --member {member}` and send again, "
                    f"or send to the agent at {agent.uri!r}",
                    {"target": target},
                )
            raise DaemonRequestError(
                ipc_errors.TARGET_UNRESOLVED,
                f"nothing on this node claims {target!r}; the message would "
                "never be delivered",
                {"target": target},
            )

    def _refuse_non_entry_member(self, target: str, *, session_sender: str | None = None) -> None:
        """Refuse a member that is not its cell's entry, unless its own cell writes to it.

        The Agent's own member shares the Agent's address, where the entry reads
        the answers, so beside another entry it cannot write to its own cell.
        """

        from mobe.core.app.composition.cell_delivery.headless import admitted_entry_member

        local = self._local_address(target)
        if local is None:
            return
        member = member_actor_parts(local[1])
        agent = self.agents.get(member[0] if member is not None else target)
        registry = getattr(self, "_cell_actor_registry", None)
        if agent is None or agent.owner != self.owner or agent.cell_id is None or registry is None:
            return
        snapshot = registry.snapshot(agent.cell_id)
        entry = admitted_entry_member(agent.cell_id, snapshot)
        if entry is None:
            return
        source = self._address_member(session_sender) if session_sender is not None else None
        colleague = source is not None and source[0].entity_token == agent.entity_token
        if colleague and source[1] == agent.uri != entry:
            raise DaemonRequestError(
                ipc_errors.UNSUPPORTED_TARGET,
                f"you share the address of agent {agent.actor!r}, and its entry member {entry!r} reads the "
                "answers sent there, so an answer would not reach you and the message was not sent; "
                "make this member the entry of its cell, or let a named member send it",
                {"target": target},
            )
        if member is None or entry == member[1]:
            return
        if colleague and {source[1], member[1]} <= {item.name for item in snapshot.members}:
            return
        raise DaemonRequestError(
            ipc_errors.UNSUPPORTED_TARGET,
            f"{member[1]!r} is not the entry member of agent {agent.actor!r}, so "
            "nothing would handle a message sent to it; send to the agent at "
            f"{agent.uri!r}, or make {member[1]!r} the entry member of its cell",
            {"target": target},
        )

    def _refuse_undeliverable_local_target(self, target: str) -> None:
        """Every send-boundary refusal of a local agent address, in order."""

        self._refuse_retired_local_address(target)
        self._refuse_unresolved_local_target(target)

    def _claimed_without_record(self, target: str) -> bool:
        """Whether a claimant without a registry record drains ``target``.

        An online actor, a saved launch whose canonical URI is ``target``
        (a named member has no registry record of its own), a managed worker
        session, or a terminal member a restore could not bring back: the next
        message to it is what tries again (#2853).
        """

        if self._presence is not None and self._presence.actor_online(target):
            return True
        from mobe.core.app.terminals.members import waits_for_a_message

        if waits_for_a_message(self, target):
            return True
        for spec in self.desired_state.load().harnesses:
            if self._canonical_harness_uri(spec.name, spec) == target:
                return True
        return self._worker_session_ref(target) is not None

    def _deleting_agent_target(self, target: str) -> str | None:
        local = self._local_address(target)
        if local is None and ":" in target:
            return None
        segment = local[1] if local else target
        member = member_actor_parts(segment)
        find_plan = getattr(self.agents, "find_destroy_plan", None)
        match = find_plan(member[0] if member else segment) if find_plan is not None else None
        if match is None:
            return None
        if local is not None:
            return target
        return canonical_agent_uri(self.owner, self.node_id, segment) if member else match[1].uri

    def _refuse_deleting_agent(self, target: str) -> None:
        if self._deleting_agent_target(target) is not None:
            raise DaemonRequestError(
                ipc_errors.TARGET_UNRESOLVED, f"agent at {target!r} is being destroyed",
                {"target": target},
            )

    def _local_recipient_claimed(self, recipient: str) -> bool | None:
        """Whether this node can ever drain ``recipient`` (delivery claim).

        True for anything this node is not the authority for (see
        ``_local_address``), for daemon service actors, and while the
        id-form switch is off; an unreadable claim source also answers True
        so delivery never breaks on a lookup failure.  A registered agent
        claims only its stored URI, under its own owner. None means a deletion
        plan prohibits admission of new messages.
        """

        if self._deleting_agent_target(recipient) is not None:
            return None
        if not _switch_on():
            return True
        try:
            local = self._local_address(recipient)
            if local is None:
                return True
            owner, segment = local
            if segment in SERVICE_ACTOR_NAMES:
                return True
            agent = self.agents.get(recipient)
            if agent is not None and agent.owner == owner and agent.machine == self.node_id and agent.uri == recipient:
                return True
            return not self._is_unresolved_local_identity(recipient)
        except Exception:  # noqa: BLE001
            return True


__all__ = ["SERVICE_ACTOR_NAMES", "_AgentAddressAdmissionMixin"]
