"""Authenticated conversation discovery, two-party placement and delivery receipts."""

from __future__ import annotations

import json
import os
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.core.domain.messaging.interface import DeliveryLifecycle, InboxMessage, check_summary
from mobe.kernel import is_device_id_segment, is_user_id_segment, parse_user_uri

from .channel import Channel, channels, encode
from .proofs import MemberProofs
from .rooms import Peer, conversation

MAX_TEXT_BYTES = 64 * 1024
MAX_FRAME = 512 * 1024


def message_id(sender: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"mobe:direct-user:v1:{sender}:{key}"))


def _peer(link: Channel, user: str) -> Peer:
    if not isinstance(user, str) or not is_user_id_segment(parse_user_uri(user) or "") or user == link.source:
        raise ValueError("invalid direct user")
    return Peer(link.source, user, link.local.owner, link.remote.owner, link)


def _incoming(peer: Peer, data: dict) -> InboxMessage:
    key, text, created = data["key"], data["text"], data["created"]
    if (not isinstance(key, str) or not key.endswith(f":{peer.source}:0") or len(key) > 512
            or not isinstance(text, str) or not text.strip() or len(text.encode()) > MAX_TEXT_BYTES
            or type(created) is not int or not 0 < created < 2**63):
        raise ValueError("invalid direct conversation message")
    return InboxMessage(
        message_id=message_id(peer.user, key),
        idempotency_key=key,
        conversation_id=conversation(peer.source, peer.user),
        sender=peer.user,
        recipient=peer.source,
        summary=check_summary(data["summary"], required=True),
        payload=json.dumps(
            {"message": text, "topic": None, "origin": {"via": "operator"}}, separators=(",", ":"),
        ).encode(),
        created_at_ms=created,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        intent="request",
        origin_node=peer.device,
    )


class DirectUsers:
    def __init__(self, app: Any, session: Any, keys: Any) -> None:
        self.app = app
        self.session = session
        self.keys = keys
        self.proofs = MemberProofs(app)
        self.closed = False
        self.listener = session.declare_query_handler(self.keys.direct_user(app.node_id), self._receive)

    @property
    def rooms(self):
        return self.app._conversation_placement.rooms

    def close(self) -> None:
        self.closed = True
        self.listener.close()

    def _error(self, action: str, error: Exception) -> None:
        self.app._log("warn", "daemon", "direct_user.unavailable", action=action, errorType=type(error).__name__)

    def _query(self, link: Channel, action: str, **params: Any) -> dict:
        evidence = self.proofs.public(link)
        challenge = os.urandom(16).hex()
        request = {"action": action, "source": link.source, "nonce": challenge,
                   "time": int(time.time()), **params, **evidence}
        header = encode([link.org, link.local.node])
        packet = header + b"\n" + link.seal(request, request=True)
        samples = self.session.query(
            self.keys.direct_user(link.remote.node), packet,
            timeout=5.0 if action == "open" else 2.0, all_replies=True,
        )
        if len(samples) != 1 or len(samples[0].payload) > MAX_FRAME or self.closed:
            raise ValueError("missing direct conversation receipt")
        response = link.open(samples[0].payload, request=False)
        if response.get("nonce") != challenge or response.get("action") != action:
            raise ValueError("mismatched direct conversation receipt")
        self.proofs.confirm(link, response["user"], response)
        return response

    def _receive(self, key: str, payload: bytes | None):
        if self.closed or not payload or len(payload) > MAX_FRAME:
            return ()
        try:
            header, cipher = payload.split(b"\n", 1)
            org, node = json.loads(header)
            if not isinstance(node, str) or not is_device_id_segment(node) or not isinstance(org, str):
                return ()
            link, = channels(self.app, org=org, node=node)
            request = link.open(cipher, request=True)
            if type(request["time"]) is not int or abs(time.time() - request["time"]) > 60:
                return ()
            self.proofs.confirm(link, request["source"], request)
            peer = _peer(link, request["source"])
            if self.closed or not self.rooms.compatible(peer):
                return ()
            action = request["action"]
            if action not in {"resolve", "open", "send"} or (action != "resolve" and request.get("target") != link.source):
                return ()
            result = {"nonce": request["nonce"], "action": action, "user": link.source,
                      **self.proofs.public(link)}
            if action == "resolve":
                return [(key, link.seal(result, request=False))]
            if action == "open":
                result["space"] = self.rooms.ensure(peer)
                result["document"] = self.rooms.document(peer, result["space"])
            elif action == "send":
                if not self.rooms.ready(peer):
                    return ()
                message = _incoming(peer, request)
                if not self.app._receive_member_message(message):
                    return ()
                result["messageId"] = message.message_id
            return [(key, link.seal(result, request=False))]
        except Exception as error:
            self._error("receive", error)
            return ()

    def _link(self, owner: str, device: str | None = None) -> Channel | None:
        options = channels(self.app, owner=owner, node=device)
        by_node = {link.remote.node: link for link in reversed(options)}
        return next(iter(by_node.values())) if not self.closed and len(by_node) == 1 else None

    def resolve(self, member: str) -> Peer | None:
        try:
            uid = is_user_id_segment(parse_user_uri(member) or "")
            owner = self.rooms.known_owner(member) if uid else member
            if not owner:
                return None
            link = self._link(owner)
            if not link:
                return None
            peer = _peer(link, self._query(link, "resolve")["user"])
            if (not uid or peer.user == member) and self.rooms.compatible(peer):
                return peer
        except Exception as error:
            self._error("resolve", error)
        return None

    def prepare(self, peer: Peer) -> bool:
        try:
            local_owner = peer.mine < peer.owner
            space = self.rooms.ensure(peer) if local_owner else peer.link.space_id()
            result = self._query(peer.link, "open", target=peer.user)
            if result.get("space") != space or result["user"] != peer.user:
                return False
            if not local_owner:
                self.rooms.ensure(peer)
            return self.rooms.ready(peer) and self.rooms.document(peer, space) == result.get("document")
        except Exception as error:
            self._error("open", error)
            return False

    def deliver(self, message: InboxMessage) -> bool:
        try:
            owner = self.rooms.known_owner(message.recipient)
            if not owner or not message.direct_device or not message.idempotency_key:
                return False
            link = self._link(owner, message.direct_device)
            if not link:
                return False
            peer = _peer(link, message.recipient)
            if (message.sender != link.source or not self.rooms.ready(peer)
                    or message.conversation_id != conversation(link.source, peer.user)
                    or message_id(link.source, message.idempotency_key) != message.message_id):
                return False
            result = self._query(
                link, "send", target=peer.user, text=json.loads(message.payload)["message"],
                key=message.idempotency_key, created=message.created_at_ms, summary=message.summary,
            )
            return result["user"] == peer.user and result.get("messageId") == message.message_id
        except Exception as error:
            self._error("deliver", error)
            return False
