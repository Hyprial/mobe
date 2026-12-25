"""Deliver an Agent's local answer to the device that owns its original request.

The other device reads the roster several times before each answer, so one answer
may take many seconds. Every device therefore has its own short-lived job, and
one that never answers cannot hold back the others or the history repair.

The owner may have written the answer for that Agent (#2979). Both ends are the
same user's devices, so it is accepted when ``onBehalfOf`` names the Agent that
answers. A device from before that refuses it, and it is offered again until the
hold window ends. History repair leaves such an answer out: there, a refusal by
an older device would stop every later entry as well.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from mobe.core.domain.cells.kinds.org.interface import owner_devices
from mobe.core.domain.messaging.interface import (
    DEFAULT_HOLD_TTL_MS, DeliveryLifecycle, InboxAuthorityUnavailable, RecordUnavailable,
    decode_delivery_frame, encode_delivery_frame,
)
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import EncryptionKey, UserKey
from mobe.kernel import (
    MEMBERSHIP_BUDGETS, DaemonRequestError, canonical_user_uri, check_summary, is_agent_id_segment, is_group_id_segment,
    machine_identity, parse_agent_uri, reply_message_id,
)

from . import _prune_owner_route_state, _trace_route, owner_history
from .owner_channel import Challenges, Link, canonical, digest, packet, require
from .peer import _published, _registered, routes_for

FAILURES = (
    OrgFsError, InboxAuthorityUnavailable, DaemonRequestError, UserKey.Error, OSError,
    ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, RecordUnavailable, OverflowError,
)
ANSWER_SECONDS = MEMBERSHIP_BUDGETS["dm-roster"].seconds
TURN_SECONDS = 2 * ANSWER_SECONDS
MAX_RETURN_JOBS = 4
_HISTORY = "history"


def _device(devices, seat):
    device, = [row for row in devices if row.device_id == seat["deviceId"]]
    require(
        device.owner == seat["owner"] and device.client_public == seat["masterPublic"]
        and device.server_public == seat["serverPublic"] and device.device_uid
        and device.encryption_key_id and device.encryption_public_key
        and type(device.key_generation) is int and device.key_generation > 0
    )
    return device


def _identity(device, seat):
    return [
        device.device_id, device.device_uid, device.key_generation, device.encryption_key_id,
        device.encryption_public_key, device.server_public, device.client_public, seat["addedAt"], seat["aclAddedAt"],
    ]


def _link(direct, route):
    app = direct.app
    local, remote = route.local, route.peer
    require(
        local["uid"] == remote["uid"] == app._bound_inbox_uid() == "u." + app.user_id
        and local["owner"] == remote["owner"] == app.owner
        and local["deviceId"] == app.node_id != remote["deviceId"] and app.user_issuer
    )
    devices = owner_devices(app, route.org)
    sender, target = _device(devices, local), _device(devices, remote)
    require(sender.device_uid != target.device_uid and sender.encryption_key_id != target.encryption_key_id)
    grant = digest(canonical([
        app.user_issuer, local["uid"], app.owner, route.view["spaceId"], route.view["tailnetId"],
        sorted((_identity(sender, local), _identity(target, remote))),
    ]))
    with direct.access.login() as generation:
        store = EncryptionKey.Store(
            state_dir=Path(app.state_dir), kind="user", subject=app.user_id,
            device_uid=sender.device_uid, identity=machine_identity(),
        )
        secret = store.exchange(target.encryption_public_key, key_id=sender.encryption_key_id)
    return Link(
        sender.device_id, target.device_id, digest(canonical([grant, route.pin])), grant, generation,
        "d." + sender.device_uid, "d." + target.device_uid, route, secret,
    )


def _scope(app, device, purpose, generation, organization):
    return digest(canonical([
        app.user_issuer, app.user_id, app.node_id, device, purpose, generation, organization,
    ]))


def _legacy_scope(app, device, purpose):
    return digest(canonical([
        app.user_issuer, app.user_id, app.node_id, device, purpose,
    ]))


def _previous_progress(rows, app, device, purpose, generation, organization):
    for previous in range(generation - 1, 0, -1):
        state = rows.get("owner_progress", _scope(app, device, purpose, previous, organization))
        if state is not None:
            return state
    return None


def _check_question(app, link, item):
    require(set(item) == {"agent", "conversation", "original", "question", "messageId"})
    require(all(isinstance(v, str) and v for v in item.values()))
    require(
        item["messageId"] == reply_message_id(item["original"]) and not is_group_id_segment(item["conversation"])
        and _published(app, link.route, item["agent"], incoming=True)
        and app._inbox.has_owner_question(
            original=item["original"], sender=canonical_user_uri(link.route.local["uid"]),
            recipient=item["agent"], conversation=item["conversation"], digest=item["question"],
        )
    )


def _check_reply(link, item, reply):
    check_summary(reply.summary, required=False)
    payload = json.loads(reply.payload)
    require(
        reply.message_id == item["messageId"] == reply_message_id(item["original"])
        and reply.conversation_id == item["conversation"] and not is_group_id_segment(reply.conversation_id)
        and reply.recipient == canonical_user_uri(link.route.local["uid"]) and reply.sender == item["agent"]
        and reply.intent == "reply" and reply.lifecycle == DeliveryLifecycle.DURABLE_SERVICE
        and reply.idempotency_key == "reply:" + item["original"] and reply.expires_at_ms is None
        and isinstance(payload, dict) and set(payload) == {"message", "origin", "replyTo"}
        and payload["replyTo"] == item["original"] and isinstance(payload["message"], str) and payload["message"]
        and payload["origin"] in (
            {"via": "session"}, {"via": "daemon"}, {"via": "operator", "onBehalfOf": item["agent"]},
        )
        and -60_000 <= time.time_ns() // 1_000_000 - reply.created_at_ms <= DEFAULT_HOLD_TTL_MS
    )


class ReturnRefused(ValueError):
    """Carries one closed category for the local log."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _refuse_unless(condition, reason):
    if not condition:
        raise ReturnRefused(reason)


@dataclass
class _Waiting:
    """Replies of one route that the peer has not confirmed, by arrival position.

    ``cursor`` is the stored progress and ``seen`` the last position read. Half
    of a turn is kept for the replies tried longest ago and the rest goes to new
    ones first, so neither can hold back the other. The query leaves out replies past
    the hold window, so a reply read earlier has to be retired here.
    """

    space: str
    remote: str
    cursor: int
    seen: int
    rows: dict = field(default_factory=dict)
    tried: dict = field(default_factory=dict)
    failed: dict = field(default_factory=dict)
    link_failure: str | None = None
    turn: int = 0

    def next_turn(self):
        new = sorted(position for position in self.rows if position not in self.tried)
        again = sorted(self.tried, key=lambda position: (self.tried[position], position))
        return (again[:8] + new + again[8:])[:16]

    def drop(self, position):
        for known in (self.rows, self.tried, self.failed):
            known.pop(position, None)


class OwnerExchange:
    """A background reader of committed rows. Peer progress contains no message text."""

    def __init__(self, direct):
        self.direct = direct
        self.app = direct.app
        self.stop = threading.Event()
        self.challenges = Challenges()
        self.scans = {}
        self.returns = {}
        self.delivered = {}
        self._returns_generation = 0
        self._turn_ends = {}
        self._failures = {}
        self._jobs = {}
        self._last_start = {}
        self._spaces = {}
        self._spaces_lock = threading.Lock()
        self._progress = None
        self.worker = threading.Thread(target=self._run, name="mobe-owner-return", daemon=True)
        self.endpoint = direct.session.declare_query_handler(self._key(self.app.node_id), self._answer)

    def start(self):
        self.worker.start()

    def close(self):
        self.stop.set()
        self.endpoint.close()
        self.challenges.close()
        deadline = time.monotonic() + 5
        if self.worker.is_alive():
            self.worker.join(timeout=max(0, deadline - time.monotonic()))
        for job in list(self._jobs.values()):
            if job.is_alive():
                job.join(timeout=max(0, deadline - time.monotonic()))

    def _key(self, device):
        keys = self.direct.keys
        return f"{keys.prefix}/owner-direct/v1/{keys.encode_identity(device)}"

    def _current(self, device, pin, *, space_id=None):
        require(not self.stop.is_set())
        for route in routes_for(self.app, owner_devices=True, space_id=space_id):
            if route.peer["deviceId"] == device:
                try:
                    link = _link(self.direct, route)
                except FAILURES:
                    continue
                if link.pin == pin:
                    require(not self.stop.is_set())
                    return link
        raise ValueError("owner delivery unavailable")

    def _recheck(self, link):
        require(self._current(link.remote, link.pin, space_id=link.route.view["spaceId"]) == link)
        require(not self.stop.is_set())

    def _answer(self, selector, payload):
        try:
            frame = packet(payload)
            key = (frame["source"], frame["pin"])
            with self._spaces_lock:
                space_id = self._spaces.get(key)
            link = self._current(*key, space_id=space_id)
            request = link.open(frame)
            with self._spaces_lock:
                if key not in self._spaces and len(self._spaces) >= 128:
                    self._spaces.pop(next(iter(self._spaces)))
                self._spaces[key] = link.route.view["spaceId"]
            answer = self._handle(link, request)
            self._recheck(link)
            yield self._key(link.local), link.seal(answer)
        except FAILURES:
            return

    def _handle(self, link, request):
        offer = request["offer"]
        require(isinstance(offer, dict))
        if offer.get("purpose") == owner_history.OFFER:
            return owner_history.handle(self, link, request)
        require(set(offer) == {"purpose", "nonce", "generation", "item", "digest"})
        require(offer["purpose"] == "return" and type(offer["generation"]) is int)
        require(all(isinstance(offer[f], str) and len(offer[f]) == 64 for f in ("digest", "nonce")))
        item = offer["item"]
        _check_question(self.app, link, item)
        if set(request) == {"offer"}:
            return {"offer": offer, "token": self.challenges.grant(link, offer)}
        require(set(request) == {"offer", "token", "body"})
        self.challenges.consume(link, offer, request["token"])
        encoded = canonical(request["body"])
        require(digest(encoded) == offer["digest"] and isinstance(request["body"], dict))
        reply = decode_delivery_frame(encoded)
        require(reply.origin_node == link.remote and encoded == encode_delivery_frame(reply))
        _check_reply(link, item, reply)
        self._recheck(link)
        with self.direct.access.login() as generation:
            require(generation == link.generation and not self.stop.is_set())
            result = self.direct._receive(reply, require_original=True)
            require(result.acknowledged and result.message_id == reply.message_id)
        return {"committed": digest(canonical(request))}

    def _ask(self, link, request):
        timeout = ANSWER_SECONDS
        if request["offer"]["purpose"] != owner_history.OFFER:
            timeout = max(4.0, min(timeout, self._turn_ends.get(link.remote, 0) - time.monotonic()))
        payload = link.seal(request)
        require(not self.stop.is_set())
        samples = self.direct.session.query(
            self._key(link.remote), payload, timeout=timeout, all_replies=True,
        )
        for sample in samples:
            try:
                answer = link.open(packet(sample.payload))
            except FAILURES:
                continue
            self._recheck(link)
            return answer
        raise ReturnRefused("no_answer_from_peer")

    def _send(self, link, purpose, item, body):
        offer = {
            "purpose": purpose, "nonce": secrets.token_hex(32), "generation": link.generation,
            "item": item, "digest": digest(body),
        }
        answer = self._ask(link, {"offer": offer})
        require(set(answer) == {"offer", "token"} and answer["offer"] == offer)
        require(isinstance(answer["token"], str) and len(answer["token"]) == 64)
        if purpose == "return":
            require(_published(self.app, link.route, item["agent"], incoming=False))
        request = {"offer": offer, "token": answer["token"], "body": json.loads(body)}
        require(self._ask(link, request) == {"committed": digest(canonical(request))})

    def _store(self):
        if self._progress is None:
            self._progress = self.direct.access.progress()
        return self._progress

    def _return_reason(self, error):
        if isinstance(error, ReturnRefused):
            return error.reason
        if isinstance(error, (OSError, OrgFsError, InboxAuthorityUnavailable, sqlite3.Error)):
            return "unavailable"
        if isinstance(error, (UserKey.Error, DaemonRequestError, HandoffError)):
            return "encryption_or_login"
        return "refused"

    def _advance_returns(self, scope, waiting, pending):
        """Store progress up to the first reply still waiting; its pending mark stays with it."""
        head = min(waiting.rows, default=None)
        cursor = waiting.seen if head is None else head - 1
        kept = pending if pending is not None and json.loads(pending)[0] == head else None
        if cursor != waiting.cursor:
            with self._store().transaction() as rows:
                rows.put("owner_progress", scope, cursor, kept)
            waiting.cursor = cursor
        return kept

    def _outgoing(self, link, mid, original, sender_digest):
        app, route = self.app, link.route
        reply, question = app._inbox.retained_body(mid), app._inbox.retained_body(original)
        _refuse_unless(question is not None and question.origin_node == link.remote, "original_question_missing")
        _refuse_unless(reply is not None and digest(reply.payload) == sender_digest, "body_changed_or_released")
        address = parse_agent_uri(reply.sender)
        _refuse_unless(address and is_agent_id_segment(address[2]), "agent_not_id_form")
        _refuse_unless(_registered(app, reply.sender), "agent_not_registered")
        _refuse_unless(
            reply.origin_node == app.node_id and _published(app, route, reply.sender, incoming=False),
            "agent_not_published",
        )
        item = {
            "agent": reply.sender, "conversation": reply.conversation_id, "messageId": mid,
            "original": original, "question": digest(question.payload),
        }
        try:
            _check_reply(link, item, reply)
        except FAILURES as error:
            raise ReturnRefused("reply_invalid") from error
        return item, encode_delivery_frame(reply)

    def _collect(self, route):
        """Read what still has to go to this device. Nothing here waits for the network."""
        app = self.app
        remote = route.peer["deviceId"]
        with self.direct.access.login() as generation:
            scope = _scope(app, remote, "return", generation, route.org)
        with self._store().transaction() as rows:
            state = rows.get("owner_progress", scope)
            if state is None:
                previous = _previous_progress(rows, app, remote, "return", generation, route.org)
                if previous is None:
                    previous = rows.get(
                        "owner_progress", _legacy_scope(app, remote, "return")
                    )
                if previous is not None:
                    cursor = previous[0]
                    if previous[1] is not None:
                        cursor = json.loads(previous[1])[0]
                    rows.put("owner_progress", scope, cursor, None)
                    state = (cursor, None)
            cursor, pending = state or (0, None)
        if generation > self._returns_generation:
            self.returns, self.delivered, self._returns_generation = {}, {}, generation
        waiting = self.returns.get(scope)
        if waiting is None or waiting.cursor != cursor:
            waiting = self.returns[scope] = _Waiting(route.view["spaceId"], remote, cursor, cursor)
        self._read_returns(route, waiting)
        waiting.link_failure = None
        return scope, waiting, self._advance_returns(scope, waiting, pending)

    def _returns(self, route):
        remote = route.peer["deviceId"]
        turn_ends = self._turn_ends[remote] = time.monotonic() + TURN_SECONDS
        scope, waiting, pending = self._collect(route)
        if not waiting.rows:
            return waiting
        try:
            link = _link(self.direct, route)
        except FAILURES as error:
            waiting.link_failure = self._return_reason(error)
            return waiting
        waiting.turn += 1
        for position in waiting.next_turn():
            if self.stop.is_set() or time.monotonic() >= turn_ends:
                break
            waiting.tried[position] = waiting.turn
            mid, original, sender_digest, created = waiting.rows[position]
            try:
                item, body = self._outgoing(link, mid, original, sender_digest)
                binding = digest(canonical([link.grant, item, digest(body)]))
                if pending is not None and json.loads(pending)[0] == position:
                    require(json.loads(pending)[1] == binding)
                if position == min(waiting.rows):
                    pending = canonical([position, binding]).decode()
                    with self._store().transaction() as rows:
                        rows.put("owner_progress", scope, waiting.cursor, pending)
                self._send(link, "return", item, body)
            except FAILURES as error:
                waiting.failed[position] = self._return_reason(error)
                continue
            self.delivered.setdefault(remote, {})[position] = created
            waiting.drop(position)
            pending = self._advance_returns(scope, waiting, pending)
        return waiting

    def _read_returns(self, route, waiting):
        """Take in new replies; leave out those past the hold window or already with the peer."""
        remote = route.peer["deviceId"]
        since = time.time_ns() // 1_000_000 - DEFAULT_HOLD_TTL_MS
        records = None
        while records is None or len(records) == 16:
            records = self.app._inbox.owner_returns(
                user=canonical_user_uri(route.local["uid"]), local=self.app.node_id, peer=remote,
                after=waiting.seen, since=since,
            )
            for position, *row in records:
                waiting.rows[position] = tuple(row)
                waiting.seen = position
        delivered = self.delivered.get(remote, {})
        for position in [position for position in waiting.rows if position in delivered]:
            waiting.drop(position)
        held = {
            position for known in list(self.returns.values()) if known.remote == remote for position in known.rows
        }
        self.delivered[remote] = {
            position: created for position, created in delivered.items() if created >= since or position in held
        }
        expired = [position for position, row in waiting.rows.items() if row[3] < since]
        for position in expired:
            waiting.drop(position)
        if expired:
            _trace_route(self.app, "reply_expired", peer_device=remote, count=len(expired))

    def _trace_returns(self, outcomes):
        """After all routes, so that a reply sent over one organization is no failure of another."""
        for space, remote, waiting, failure in outcomes:
            if waiting is not None:
                delivered = self.delivered.get(remote, {})
                reasons = {reason for position, reason in waiting.failed.items() if position not in delivered}
                failure = waiting.link_failure or ",".join(sorted(reasons))
            key = ("owner-route", space, remote)
            reason, count = self._failures.pop(key, (None, 0))
            if failure:
                count += 1
                self._failures[key] = (failure, count)
            _trace_route(
                self.app, failure or "clear", key=key, peer_device=remote, count=count or None,
                deduplicate=not failure or reason != failure or count & (count - 1) != 0,
            )

    def _forget_removed_spaces(self):
        try:
            spaces = {space.space_id for space in self.app._require_orgfs_runtime().facade.spaces()}
        except (DaemonRequestError, OrgFsError, OSError, RuntimeError, ValueError):
            return
        for scope, waiting in list(self.returns.items()):
            if waiting.space not in spaces:
                self.returns.pop(scope, None)
        for key in list(self._failures):
            if key[1] not in spaces:
                self._failures.pop(key, None)
        _prune_owner_route_state(self.app, spaces)

    def _outcomes(self, routes, read):
        for route in routes:
            if self.stop.is_set():
                return
            waiting = failure = None
            try:
                waiting = read(route)
            except FAILURES as error:
                failure = self._return_reason(error)
            yield route.view["spaceId"], route.peer["deviceId"], waiting, failure

    def _return_all(self, routes):
        outcomes = list(self._outcomes(routes, self._returns))
        if not self.stop.is_set():
            self._trace_returns(outcomes)

    def _repair_history(self, routes):
        for route in routes:
            if self.stop.is_set():
                return
            try:
                owner_history.sync(self, _link(self.direct, route))
            except FAILURES:
                continue

    def _start(self, name, work, routes):
        self._last_start[name] = time.monotonic()
        self._jobs[name] = threading.Thread(target=work, args=(routes,), name="mobe-owner-return-job", daemon=True)
        self._jobs[name].start()

    def _start_pass(self):
        """Give each device with waiting replies its own job; the device served longest ago goes first."""
        self._jobs = {name: job for name, job in self._jobs.items() if job.is_alive()}
        devices = {}
        for route in routes_for(self.app, owner_devices=True):
            devices.setdefault(route.peer["deviceId"], []).append(route)
        for device in sorted(devices, key=lambda name: self._last_start.get(name, 0)):
            if device in self._jobs or self.stop.is_set():
                continue
            outcomes = list(self._outcomes(devices[device], lambda route: self._collect(route)[1]))
            if not any(waiting is not None and waiting.rows for _, _, waiting, _ in outcomes):
                self._trace_returns(outcomes)
            elif len(self._jobs.keys() - {_HISTORY}) < MAX_RETURN_JOBS:
                self._start(device, self._return_all, devices[device])
        recorder = getattr(self.app, "_conversation_recorder", None)
        if devices and recorder is not None and _HISTORY not in self._jobs and not self.stop.is_set():
            self._start(_HISTORY, self._repair_history, [route for routes in devices.values() for route in routes])
        self._forget_removed_spaces()

    def sync(self):
        """Start one pass and wait for all of it."""
        self._start_pass()
        for job in list(self._jobs.values()):
            job.join(timeout=2 * TURN_SECONDS)

    def _run(self):
        while not self.stop.is_set():
            try:
                self._start_pass()
            except FAILURES as error:
                self.app._log("warn", "owner.delivery", "sync.delayed", errorType=type(error).__name__)
            self.stop.wait(5)
