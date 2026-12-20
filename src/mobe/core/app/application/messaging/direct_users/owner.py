"""Deliver an Agent's local answer to the device that owns its original request."""

from __future__ import annotations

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
from mobe.identity import EncryptionKey, UserKey, machine_fingerprint
from mobe.kernel import (
    MEMBERSHIP_BUDGETS, DaemonRequestError, canonical_user_uri, is_group_id_segment, reply_message_id,
)

from . import owner_history
from .owner_channel import Challenges, Link, canonical, digest, packet, require
from .peer import _published, routes_for

FAILURES = (
    OrgFsError, InboxAuthorityUnavailable, DaemonRequestError, UserKey.Error, OSError,
    ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, RecordUnavailable, OverflowError,
)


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
            device_uid=sender.device_uid, fingerprint=machine_fingerprint(),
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
    payload = json.loads(reply.payload)
    require(
        reply.message_id == item["messageId"] == reply_message_id(item["original"])
        and reply.conversation_id == item["conversation"] and not is_group_id_segment(reply.conversation_id)
        and reply.recipient == canonical_user_uri(link.route.local["uid"]) and reply.sender == item["agent"]
        and reply.intent == "reply" and reply.lifecycle == DeliveryLifecycle.DURABLE_SERVICE
        and reply.idempotency_key == "reply:" + item["original"] and reply.expires_at_ms is None
        and isinstance(payload, dict) and set(payload) == {"message", "origin", "replyTo"}
        and payload["replyTo"] == item["original"] and isinstance(payload["message"], str) and payload["message"]
        and payload["origin"] in ({"via": "session"}, {"via": "daemon"})
        and -60_000 <= time.time_ns() // 1_000_000 - reply.created_at_ms <= DEFAULT_HOLD_TTL_MS
    )


class OwnerExchange:
    """A background reader of committed rows. Peer progress contains no message text."""

    def __init__(self, direct):
        self.direct = direct
        self.app = direct.app
        self.stop = threading.Event()
        self.challenges = Challenges()
        self.scans = {}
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
        if self.worker.is_alive():
            self.worker.join(timeout=5)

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
        timeout = MEMBERSHIP_BUDGETS["dm-roster"].seconds if request["offer"]["purpose"] == owner_history.OFFER else 4.0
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
        raise ValueError("missing authenticated answer")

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

    def _returns(self, route):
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
        records = app._inbox.owner_returns(
            user=canonical_user_uri(route.local["uid"]), local=app.node_id, peer=remote, after=cursor,
            since=time.time_ns() // 1_000_000 - DEFAULT_HOLD_TTL_MS,
        )
        if not records:
            return
        link = _link(self.direct, route)
        blocked = False
        for position, mid, original, sender_digest in records:
            try:
                require(not self.stop.is_set())
                reply, question = app._inbox.retained_body(mid), app._inbox.retained_body(original)
                require(reply is not None and question is not None and question.origin_node == remote)
                require(digest(reply.payload) == sender_digest)
                require(reply.origin_node == app.node_id and _published(app, route, reply.sender, incoming=False))
                item = {
                    "agent": reply.sender, "conversation": reply.conversation_id, "messageId": mid,
                    "original": original, "question": digest(question.payload),
                }
                _check_reply(link, item, reply)
                body = encode_delivery_frame(reply)
                binding = digest(canonical([link.grant, item, digest(body)]))
                if pending is not None and json.loads(pending)[0] == position:
                    require(json.loads(pending)[1] == binding)
                if not blocked:
                    with self._store().transaction() as rows:
                        rows.put("owner_progress", scope, cursor, canonical([position, binding]).decode())
                self._send(link, "return", item, body)
                if not blocked:
                    with self._store().transaction() as rows:
                        rows.put("owner_progress", scope, position, None)
                    cursor, pending = position, None
            except FAILURES:
                blocked = True

    def sync(self):
        for route in routes_for(self.app, owner_devices=True):
            if self.stop.is_set():
                return
            try:
                self._returns(route)
            except FAILURES:
                pass
            if getattr(self.app, "_conversation_recorder", None) is None or self.stop.is_set():
                continue
            try:
                owner_history.sync(self, _link(self.direct, route))
            except FAILURES:
                continue

    def _run(self):
        while not self.stop.is_set():
            try:
                self.sync()
            except FAILURES as error:
                self.app._log("warn", "owner.delivery", "sync.delayed", errorType=type(error).__name__)
            self.stop.wait(5)
