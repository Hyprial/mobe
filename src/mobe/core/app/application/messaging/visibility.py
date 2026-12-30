"""Caller identity, sender authentication and send/org enforcement.

Decision notes (I4b, owner items Q0-a and Q0-d, 2026-11-23): the
``route:<adapter>:<route>`` target is gone, so ``message.send`` has no
channel entry point left and ``_enforce_channel`` is deleted; the send-to
ledger no longer skips route targets because there are none.

Entry member in a terminal (#2467): mail for the Agent is kept at the Agent's
address, and a named member has an address of its own.  The named member that is
the entry now reads both.  Nothing is remembered from the launch: every read,
ack and reply asks for the published entry again, so a former entry stops at once
and its unanswered messages stay pending for the new one.

Decision note (#2992): nothing is written in another's name.  The local
operator may name an Agent with ``onBehalfOf`` only on the three methods that
look at that Agent's record; the method registry refuses it on every other one.  ``message.read_body`` and
``message.pending.list`` are not views: both can stamp the row as fetched and
send its sender a receipt.  ``message.query`` shows the same rows and changes
nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from mobe.core.edge.adapters.platform.lark.contracts.reply_bridge import (
    lark_reply_adapter,
)
from mobe.core.runtime.ports import (
    ORIGIN_CHAT_KINDS,
    ORIGIN_FIELD_MAX_CHARS,
    origin_sender,
    visible_message_origin,
)
from mobe.kernel import ipc_errors
from mobe.kernel import DaemonRequestError
from mobe.core.app.configuration.identity import (
    classify_target_identity,
    normalize_agent_recipient,
)
from mobe.identity import (
    InvalidAgentNameError,
)
from mobe.kernel import (
    ADAPTER_URI_PREFIX,
    AGENT_URI_PREFIX,
    RESERVED_AGENT_ACTOR_NAMES,
    TARGET_KIND_AGENT,
    agent_uri_actor,
    is_agent_id_segment,
    is_user_id_segment,
    parse_user_uri,
    member_actor_parts,
    canonical_user_uri,
    is_own_user_uri,
    parse_agent_uri,
)
if TYPE_CHECKING:
    pass

from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _actor,
)
from mobe.kernel.interface import (
    IPC_MESSAGE_READ_BODY,
    IPC_MESSAGE_SETTLE_HINT,
)

#: Consumer-plane methods: resolved as a read key (never as a send sender), so
#: a bare name reads its own durable rows instead of failing sender
#: authentication.  ``message.read_body`` and ``message.settle_hint`` join
#: ``message.ack`` here (WP3): same identity rule, same read keys.
_CONSUMER_METHODS = frozenset(
    {
        "conversations.history",
        "conversations.list",
        "message.ack",
        "message.pending.batch",
        "message.pending.list",
        "message.pending.wait",
        "message.status",
        "progress.list",
        IPC_MESSAGE_READ_BODY,
        IPC_MESSAGE_SETTLE_HINT,
    }
)


_SENDER_AUTH_MODE_ENV = "MOBE_SENDER_AUTH_MODE"

_SENDER_AUTH_ENFORCE = "enforce"

_SENDER_AUTH_OBSERVE = "observe"

_AUTH_LOG_IDENTITY_MAX_CHARS = 256

_LOCAL_ADAPTER_IDENTITIES = frozenset({"lark-adapter"})



def _visible_message_origin(body: object, sender: str) -> JsonObject:
    return visible_message_origin(body, sender)


def _message_origin(
    metadata: object, *, on_unparsable: Callable[[object], None] | None = None
) -> JsonObject | None:
    """Carry a message's reported origin through to its reader.

    ``None`` means the adapter said nothing, which a reader must keep distinct
    from any particular answer: "unknown" and "a direct message" are different
    facts.  Only the generic facts every adapter kind can state are carried:
    the chat kind, the sender's platform account, the platform message id and
    time.  Adapter-private metadata stays with the adapter.  The sender block
    names the platform account and its observed display name, nothing more:
    an IM sender is whoever owns that account, and no field judges who that is.
    """

    if not isinstance(metadata, dict):
        return None
    origin: JsonObject = {}
    chat_kind = metadata.get("chatKind")
    if isinstance(chat_kind, str) and chat_kind in ORIGIN_CHAT_KINDS:
        origin["chatKind"] = chat_kind
    sender = origin_sender(metadata.get("sender"))
    if sender is not None:
        origin["sender"] = sender
    if not origin:
        return None
    reported_by = metadata.get("provider")
    if isinstance(reported_by, str) and reported_by:
        origin["provider"] = reported_by
    platform_message_id = metadata.get("messageId")
    if isinstance(platform_message_id, str) and platform_message_id:
        origin["platformMessageId"] = platform_message_id[:ORIGIN_FIELD_MAX_CHARS]
    created_at, state = _platform_created_at(metadata.get("createTime"))
    if created_at is not None:
        origin["platformCreatedAt"] = created_at
    elif state == "unparsable" and on_unparsable is not None:
        # "The platform said something we could not read" is an anomaly in the
        # reporting adapter, not a property of this message: it stays out of the
        # envelope (a reader must not see a fabricated timestamp) but it is
        # reported once, so operators can see the third state at all.
        on_unparsable(metadata.get("createTime"))
    return origin


# An unreadable platform time is an anomaly in the reporting adapter, not a
# property of one message: during a format change every message carries it. The
# counter is monotonic (so the third state can be *quantified*, not merely seen in
# a log), and the log line is throttled (so the anomaly cannot drown the log it
# is reported in). Both are process-local and are not persisted on purpose: a
# restart is the moment someone is looking anyway.
UNPARSABLE_REPORT_WINDOW_MS = 300_000

# The counter is per process, not per install: it resets on restart on purpose.
# The name says so, and the log line carries the epoch it started counting from,
# so a reader never has to guess which total they are looking at.
# Not "process start" in the OS sense: this is the moment the module was imported.
# The daemon imports it once per process, so in practice the two coincide; under a
# reload (or a second import in one process) this value moves while the process
# does not, which is why the log field is paired with the total rather than trusted
# alone. A reader compares (since_ms, total) pairs, never totals across processes.
_PROCESS_STARTED_MS = int(time.time() * 1000)

_unparsable_totals: dict[str, int] = {"total": 0}
_unparsable_last_report_ms: dict[str, int | None] = {"at": None}


def platform_created_at_unparsable_total_per_process() -> int:
    """How many platform times **this process** could not read.

    Per process, not per install: it restarts at zero. "Monotonic" would be the
    wrong word — a restart is a legitimate discontinuity, and a reader comparing
    two numbers from different processes would be comparing different spans.
    """

    return _unparsable_totals["total"]


def _reset_unparsable_report_state() -> None:
    """Test hook: the counter and the throttle are process state."""

    _unparsable_totals["total"] = 0
    _unparsable_last_report_ms["at"] = None


def _unparsable_preview(raw: object) -> str:
    """A bounded diagnostic preview of an unreadable value that never raises.

    Python 3.12 raises ``ValueError`` once an ``int``→``str`` conversion
    exceeds the digit limit (default 4300), so a hostile epoch such as
    ``10**5000`` must never reach ``str()``: ints are described by bit
    length instead, and any other ``repr`` failure falls back to the bare
    type name.  The anomaly log *is* the containment path, so it must not
    be the thing that raises.
    """

    if isinstance(raw, int) and not isinstance(raw, bool):
        return f"<int {raw.bit_length()} bits>"
    try:
        return repr(raw)[:32]
    except Exception:
        return type(raw).__name__


def report_unparsable_platform_created_at(
    raw: object, *, log: Callable[..., None], now_ms: int
) -> bool:
    """Count one unreadable platform time; log at most once per window.

    Returns whether this call emitted a line. The first observation in a window
    always emits (so a single anomaly is never silent); later ones inside the
    window are counted and summarised by the next emission's ``total``.
    """

    _unparsable_totals["total"] += 1
    total = _unparsable_totals["total"]
    last = _unparsable_last_report_ms["at"]
    if last is not None and now_ms - last < UNPARSABLE_REPORT_WINDOW_MS:
        return False
    _unparsable_last_report_ms["at"] = now_ms
    log(
        "warn",
        "daemon",
        "origin.platform_created_at.unparsable",
        raw=_unparsable_preview(raw),
        total=total,
        since_ms=_PROCESS_STARTED_MS,
    )
    return True


def _platform_created_at(value: object) -> tuple[str | None, str]:
    """The platform's own creation time, as ISO-8601 in UTC.

    Adapters hand over whatever the platform reported; Lark reports a millisecond
    epoch as a decimal string.  Decisions pinned here:

    * the value is **normalised**, never passed through raw: a bare ``"1793…"``
      reads as a local millisecond count to a consumer that has not been told
      otherwise, while ``…Z`` cannot be misread;
    * a decimal string must be pure ASCII digits (``[0-9]{1,16}``), not
      ``str.isdigit``: that accepts characters such as ``"²"`` that ``int()``
      cannot read, and unbounded digits reach the int↔str conversion limit —
      the 16-digit bound keeps ``int()`` exact and the division in float range;
    * an absent or unparseable value yields ``None`` so the key is **omitted**
      and the caller never sees an exception.  "The platform said nothing" and
      "the platform said 1970" are different facts, and only one of them is
      safe to act on (the same rule the sender block follows above).
    """

    if value is None:
        return None, "absent"
    if isinstance(value, bool):
        return None, "unparsable"
    if isinstance(value, int):
        milliseconds = value
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[0-9]{1,16}", text):
            return None, "unparsable"
        milliseconds = int(text)
    else:
        return None, "unparsable"
    if milliseconds <= 0:
        return None, "unparsable"
    try:
        moment = datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None, "unparsable"
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"), "ok"

@dataclass(frozen=True, slots=True)
class _MessageCaller:
    sender: str
    subject: str
    via: str
    on_behalf_of: str | None = None


class _VisibilityMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _resolve_send_sender(self, actor: str) -> str:
        """Resolve an unfenced (CLI) sender to a registered identity — or refuse.

        Allen (b): resolve-or-reject.  Every identity on the wire carries a
        registry row; the daemon never mints one from nothing.  Runs the one
        targeting pipeline (``normalize_agent_recipient`` +
        ``_resolve_agent_alias``, local-only: a sender can only be an
        identity of THIS node).  That local-only property used to need an
        opt-out here (``include_presence=False``) because resolution scanned
        network presence; it is now structural — the resolver reads two local
        tables and nothing else, so no caller can readmit a remote candidate
        by forgetting a keyword.  Scheme-carrying senders — canonical agent
        URIs, ``adapter:lark:<adapter>`` inbound forwards, ``user:`` — pass
        through untouched; ambiguity propagates as AMBIGUOUS_TARGET.  The
        error states facts only, no remediation instructions.

        Integrator decision D8 (ruling U1): with id-form minting on, a sender
        URI of this node and owner that names a live registered agent by name
        is refused as the send boundary refuses such a target:
        ``AGENT_ADDRESS_RETIRED`` with the id address, never mapped to it.
        """

        normalized = normalize_agent_recipient(actor)
        if ":" not in normalized:
            resolved = self._resolve_agent_alias(normalized)
            if resolved == normalized:
                raise DaemonRequestError(
                    ipc_errors.SENDER_UNRESOLVED,
                    (f"sender {actor!r} is not a registered agent on this "
                    "node; an unregistered identity cannot receive replies"),
                    {"sender": actor},
                )
            return resolved
        if normalized.startswith(AGENT_URI_PREFIX):
            if classify_target_identity(normalized) != TARGET_KIND_AGENT:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    f"sender {actor!r} is not a canonical "
                    "agent:<owner>:<machine>:<actor> URI",
                    {"sender": actor},
                )
            # A canonical-shaped sender is not automatically backed: the URI
            # must name THIS node and resolve to a registered identity here.
            # Anything else is a foreign or unbacked identity — sending with
            # it would put an impersonating sender on the wire.
            parsed_sender = parse_agent_uri(normalized)
            assert parsed_sender is not None  # classify proved four segments
            _owner, _machine, short = parsed_sender
            if parsed_sender[0] == self.owner and parsed_sender[1] == self.node_id:
                if self._resolve_agent_alias(short) == normalized:
                    return normalized
                if member_actor_parts(short) is not None:
                    agent = self.agents.get(normalized)
                    if agent is not None:
                        return agent.uri
                self._refuse_retired_local_address(normalized)
            raise DaemonRequestError(
                ipc_errors.SENDER_UNRESOLVED,
                (f"sender {actor!r} is not a registered agent on this "
                    "node; an unregistered identity cannot receive replies"),
                {"sender": actor},
            )
        return normalized

    def _authenticated_message_caller(
        self,
        params: JsonObject,
        *,
        method: str,
        trusted_origin: str | None = None,
    ) -> _MessageCaller:
        """Bind a message principal to its daemon-owned session.

        The private local socket admits the exact operator identity or the UID
        currently bound to this home.
        Agent names are claims until the existing
        session fence proves that the same actor owns the presented opaque
        reference.  Adapter/channel identities retain their existing local
        gateway path.  The socket dispatcher supplies the Python-only ``ipc``
        marker; direct in-process calls are daemon-owned and no IPC parameter
        can manufacture either trusted origin.
        """

        raw = _actor(params)
        on_behalf_raw = params.get("onBehalfOf")
        if on_behalf_raw is not None and (
            not isinstance(on_behalf_raw, str) or not on_behalf_raw
        ):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "onBehalfOf must be a non-empty actor identity",
            )

        if "sessionRef" in params:
            actor = self._mcp_actor(params)
            self._refuse_reserved_interactive_actor(actor)
            try:
                actor = self._fence_live_principal_session(actor, params)
            except DaemonRequestError:
                # The fence's own code is the answer: SESSION_SUPERSEDED and
                # STALE_SESSION tell a Channel child whether to go quiet or
                # re-register, and the request is refused either way.
                self._record_unauthenticated_sender(method, actor)
                raise
            if on_behalf_raw is not None:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "onBehalfOf is available only to the local operator identity",
                )
            return _MessageCaller(actor, actor, "session")

        normalized = normalize_agent_recipient(raw)
        subject = parse_user_uri(normalized)
        operator = subject is not None and subject == self.owner
        if is_user_id_segment(subject or ""):
            operator = subject == self._bound_inbox_uid()
            if not operator and method == "message.ack":
                raise self._sender_not_authenticated(normalized)
        elif operator and method not in _CONSUMER_METHODS:
            bound_uid = self._bound_inbox_uid()
            if bound_uid is not None:
                normalized = canonical_user_uri(bound_uid)
        if operator:
            on_behalf = (
                self._resolve_on_behalf_actor(on_behalf_raw)
                if isinstance(on_behalf_raw, str)
                else None
            )
            return _MessageCaller(
                normalized,
                on_behalf or normalized,
                "operator",
                on_behalf,
            )
        if normalized.startswith(
            ADAPTER_URI_PREFIX
        ) or normalized in _LOCAL_ADAPTER_IDENTITIES:
            if on_behalf_raw is not None:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "onBehalfOf is available only to the local operator identity",
                )
            return _MessageCaller(normalized, normalized, "adapter")

        if trusted_origin not in (None, "daemon", "ipc"):
            raise ValueError("unknown trusted message origin")
        if trusted_origin in (None, "daemon"):
            if method in _CONSUMER_METHODS:
                sender = self._message_consumer_actor(params)
            else:
                sender = (
                    raw
                    if raw == self._dispatch_service_actor
                    else self._resolve_send_sender(raw)
                )
            on_behalf = (
                self._resolve_on_behalf_actor(on_behalf_raw)
                if isinstance(on_behalf_raw, str)
                else None
            )
            return _MessageCaller(
                sender=sender,
                subject=on_behalf or sender,
                via="daemon",
                on_behalf_of=on_behalf,
            )

        claimed = (
            self._message_consumer_actor(params)
            if method in _CONSUMER_METHODS
            else self._resolve_send_sender(raw)
        )
        self._record_unauthenticated_sender(method, claimed)
        if self._sender_auth_enforced:
            raise self._sender_not_authenticated(claimed)
        return _MessageCaller(claimed, claimed, "daemon")

    def _resolve_on_behalf_actor(self, actor: str) -> str:
        """The agent an operator acts for, at its official address.

        A canonical agent URI keeps its spelling.  With id-form minting on, a
        local name URI of a live registered agent is refused with
        ``AGENT_ADDRESS_RETIRED`` and the id address (integrator decision D8,
        ruling U1), as the send boundary refuses it; it is never rewritten
        to the id address.  A bare name resolves like an unfenced sender.
        """

        normalized = normalize_agent_recipient(actor)
        if normalized.startswith(AGENT_URI_PREFIX):
            if classify_target_identity(normalized) != TARGET_KIND_AGENT:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "onBehalfOf must be an agent identity",
                )
            self._refuse_retired_local_address(normalized)
            return normalized
        return self._resolve_send_sender(actor)

    @staticmethod
    def _sender_not_authenticated(actor: str) -> DaemonRequestError:
        return DaemonRequestError(
            ipc_errors.SENDER_NOT_AUTHENTICATED,
            f"identity {actor!r} was claimed, but no matching session was "
            "presented; an Agent writes from its own session, and the local "
            "operator as --from user:<owner>",
            {"claimedIdentity": actor},
        )

    def _record_unauthenticated_sender(self, method: str, actor: str) -> None:
        peer_pid = getattr(self._ipc_peer, "pid", None)
        self._log(
            "warn",
            "daemon",
            "send.sender_unauthenticated",
            method=method[:64],
            claimedActor=actor[:_AUTH_LOG_IDENTITY_MAX_CHARS],
            count=1,
            **({"callerPid": peer_pid} if isinstance(peer_pid, int) else {}),
        )

    def _resolve_consumer_identity(self, actor: str) -> str:
        """Read-side identity: resolve a bare name when registered, else verbatim.

        Reads never reject: a registered alias reads its canonical key, an
        unregistered bare name reads the verbatim key its durable rows
        carry.  ``_message_consumer_keys`` adds the union spellings.
        """

        normalized = normalize_agent_recipient(actor)
        if ":" in normalized:
            return normalized
        return self._resolve_agent_alias(normalized)

    def _consumer_read_keys(self, address: str) -> tuple[str, ...]:
        """Read the operator's bound and historical rows at their original addresses.

        The one helper behind every consumer read of an actor's rows: the
        session fetch, the headless runtime pull and the dormant wake.  No
        name-form alias is read (owner decision 2026-11-19): rows at a name
        URI are never an id-minted agent's, so a new agent that reuses a name
        never drains mail addressed to an earlier one.
        """

        if address.startswith("user:") and address == canonical_user_uri(self.owner):
            uid = self._bound_inbox_uid()
            if uid is not None and canonical_user_uri(uid) != address:
                return (address, canonical_user_uri(uid))
        cell = self._terminal_member_cell(address)
        if cell is not None and cell[1] == cell[2] != cell[0].uri:
            return (address, cell[0].uri)
        return (address,)

    def _address_member(self, address: str) -> tuple[Any, str] | None:
        """The registered Agent an address belongs to, and the member it names."""

        parsed = parse_agent_uri(address)
        if parsed is None:
            return None
        member = member_actor_parts(parsed[2])
        agent = self.agents.get(member[0] if member else address)
        if agent is None or (agent.owner, agent.machine) != parsed[:2]:
            return None
        if member is None:
            return (agent, agent.uri) if agent.uri == address else None
        return (agent, member[1]) if agent.actor == member[0] else None

    def _terminal_member_cell(self, address: str) -> tuple[Any, str, str] | None:
        """Agent, member and current entry of a member that runs in a terminal."""

        found = self._address_member(address)
        entry = self._harness_entry_member(found[0]) if found is not None else None
        if entry is None or address not in self._interactive_member_actors():
            return None
        return (*found, entry)

    def _harness_inbox_address(self, name: str) -> str:
        """Keep the supervised Agent inbox stable when its set of running members changes."""

        canonical = self._canonical_harness_uri(name)
        parsed = parse_agent_uri(canonical)
        if parsed is None or member_actor_parts(parsed[2]) is None:
            return canonical
        agent = self.agents.get(name)
        if agent is not None and (agent.owner, agent.machine, agent.actor) == (*parsed[:2], name):
            return agent.uri
        return canonical

    def _entry_member_agent(self, address: str) -> str | None:
        """The Agent a named member writes for: only the current entry member of its cell has one."""

        cell = self._terminal_member_cell(address)
        if cell is not None:
            return str(cell[0].uri) if cell[1] == cell[2] else None
        scope = self._entry_reply_scope(address)
        return scope[0] if scope is not None else None

    def _harness_entry_member(self, agent) -> str | None:
        from mobe.core.app.composition.cell_delivery.headless import admitted_entry_member

        registry = getattr(self, "_cell_actor_registry", None)
        if registry is None or agent.cell_id is None:
            return None
        return admitted_entry_member(agent.cell_id, registry.snapshot(agent.cell_id))

    def _harness_consumer_read_keys(self, name: str) -> tuple[str, ...]:
        """Dispatch only the registered Agent and its active, explicitly addressed entry."""

        from mobe.core.runtime.harness import is_streaming_spec

        address = self._harness_inbox_address(name)
        agent = self.agents.get(name)
        if agent is None or agent.uri != address:
            return (address,)
        entry = self._harness_entry_member(agent)
        if entry is None or entry == address:
            return (address,)
        worker = self._current_worker_snapshot()
        desired = worker.desired if worker is not None else None
        for spec in (desired or self.desired_state.load()).harnesses:
            if (
                spec.name == agent.actor
                and spec.member == entry
                and spec.member != spec.name
                and (spec.pinned_owner or self.owner) == agent.owner
                and spec.status == "running"
                and is_streaming_spec(spec)
            ):
                return (address, self._canonical_harness_uri(name, spec))
        return (address,)

    def _reply_path_unavailable(self, sender: str) -> bool:
        """Best-effort verdict: is a reply to this sender certain to fail?

        Only the two provably-broken shapes return True (#60: 宁可漏报,
        不误报): this node's ``user:<owner>`` when no composed agent cell
        names a chat (R2, I3, I7a: nothing pushes a reply to the owner's IM;
        it stays in GUI and CLI; which agent will reply is not known here, so
        any bound agent cell counts, the user agent cell included), and an
        ``adapter:lark:<adapter>`` sender whose adapter is not
        configured here (replies fail MESSAGE_REPLY_UNAVAILABLE).  Everything
        else, another owner included, returns False — unsure means silent.
        """

        if is_own_user_uri(sender, self.owner):
            from mobe.core.app.application.messaging.inbox_surface.send_targets.user import (
                agent_cell_names_a_chat,
            )

            return not agent_cell_names_a_chat(self)
        adapter = lark_reply_adapter(sender)
        if adapter is not None:
            return (
                self._adapters is None
                or adapter not in self._lark_gateway_names()
            )
        return False

    def _refuse_reserved_interactive_actor(self, actor: str) -> None:
        """Refuse a daemon mechanism name as a session identity (ruling 63).

        Reserved actor names belong to daemon-owned delivery identities, so a
        session claiming one must be rejected even when it has no registry
        row.  This boundary and the session-register entry point both call
        this check.  The comparison is exact equality on the actor segment of
        the canonical URI, never a prefix, so ``turn-hooks`` and
        ``dispatch-coordinator2`` stay ordinary agents.
        """

        parsed = parse_agent_uri(actor)
        name = actor if parsed is None else parsed[2]
        if name in RESERVED_AGENT_ACTOR_NAMES:
            raise DaemonRequestError(
                InvalidAgentNameError.code,
                f"actor {actor!r} is reserved for a daemon internal actor and "
                "cannot own an interactive session",
            )

    def _canonical_interactive_actor(self, actor: str) -> str:
        """Normalize one local MCP/Channel actor at the daemon boundary.

        CLI normalization is convenience only: the daemon is the authority
        that prevents a caller from creating a second, bare network
        registration beside the managed-harness four-segment form.  An already-canonical URI remains byte-for-byte unchanged for
        compatibility with callers that supply the complete identity, except
        that a name-form URI of a registered local agent whose record is
        minted under its ``a.`` id resolves to that official id address, so
        the session never registers a route the agent is not reached at.
        """

        if ":" not in actor:
            try:
                return self._agent_address(actor)
            except ValueError as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
        short = agent_uri_actor(actor)
        if short is None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"actor {actor!r} is neither a bare actor name nor a canonical "
                "agent:<owner>:<machine>:<actor> URI",
            )
        parsed = parse_agent_uri(actor)
        if (
            parsed is not None
            and parsed[:2] == (self.owner, self.node_id)
            and not is_agent_id_segment(short)
        ):
            official = self._agent_address(short, parsed[0])
            if is_agent_id_segment(agent_uri_actor(official) or ""):
                return official
        return actor

    def _mcp_actor(self, params: JsonObject) -> str:
        """Canonicalize only actors carried by fenced MCP/session requests.

        The same message methods also back unfenced CLI operations such as
        ``mobe message ack --from <node>``.  Those actors address durable inbox rows
        verbatim and must not be rewritten as interactive-agent URIs.  This
        is the one canonicalization every session-fenced call goes through:
        the boundary name-to-address mapping.
        """

        actor = _actor(params)
        if "sessionRef" not in params:
            return actor
        return self._canonical_interactive_actor(actor)
