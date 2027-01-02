"""Authenticated, group-specific queries using the current organization device keys."""

import base64
import hashlib
import json
import time
from uuid import uuid4

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown, RecordUnavailable
from mobe.kernel import DaemonRequestError, is_group_id_segment

from . import leave

FAILURES = (RecordUnavailable, DaemonRequestError, KeyError, TypeError, ValueError, OSError, RuntimeError)
PROTOCOL = "mobe.group.v1"
MAX_BYTES = 700000


class PostTooLarge(Exception):
    """A group post exceeded the channel limit before submission."""


def _binding(route, cid, mid, body, *, incoming):
    sender, recipient = (route.peer, route.local) if incoming else (route.local, route.peer)
    return {
        "senderUid": sender["uid"], "recipientUid": recipient["uid"],
        "senderDeviceId": sender["deviceId"], "recipientDeviceId": recipient["deviceId"],
        "conversationId": cid, "messageId": mid, "digest": hashlib.sha256(body).hexdigest(),
    }


def _body_bytes(frame):
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _unique_fields(fields):
    result = dict(fields)
    if len(fields) != len(result):
        raise ValueError("duplicate group field")
    return result


class GroupChannel:
    def __init__(self, direct, receive):
        self.direct = direct
        self.app = direct.app
        self.receive = receive
        self.registration = direct.session.declare_query_handler(self.key(self.app.node_id), self.answer)

    def key(self, device):
        return self.direct.keys.group_channel(device)

    def close(self):
        self.registration.close()

    def _body_result(self, route, signed, action, data, payload):
        opened = self.direct._open(route, "body", peer._frame(payload))
        body = base64.b64decode(opened["payload"] + "==", altchars=b"-_")
        if len(body) > MAX_BYTES:
            return None
        proto, stamp, cid, kind, reply_action, digest, result = json.loads(body, object_pairs_hook=_unique_fields)
        expected = "snapshot-v2-result" if action == "snapshot-v2" else "leave-result"
        if (proto != PROTOCOL or type(stamp) is not int or abs(time.time_ns() // 1000000 - stamp) > 30000
                or kind != expected or cid != signed["conversationId"]
                or reply_action != action or digest != signed["digest"]
                or opened["binding"] != _binding(route, cid, signed["messageId"], body, incoming=True)
                or not self.direct._current(route)):
            return None
        if action == "snapshot-v2":
            return result if isinstance(result, dict) else None
        if not leave.valid_result(data, result):
            return None
        return result

    def send(self, route, cid, action, data, *, unknown_on_missing=False, timeout=5.0):
        """Verify the requested result type against the exact request and live route."""

        body = _body_bytes([PROTOCOL, time.time_ns() // 1000000, cid, action, data])
        if len(body) > MAX_BYTES:
            if action == "post":
                raise PostTooLarge
            return False
        signed = _binding(route, cid, str(uuid4()), body, incoming=False)
        sealed = self.direct._seal(route, "body", signed, body)
        key = self.key(route.peer["deviceId"])
        timeout = min(5.0, timeout)
        deadline = time.monotonic() + timeout
        try:
            for sample in self.direct.session.query(key, sealed, timeout=timeout, all_replies=True):
                try:
                    if action in leave.ACTIONS or action == "snapshot-v2":
                        result = self._body_result(route, signed, action, data, sample.payload)
                        if result and (action != "snapshot-v2" or time.monotonic() < deadline):
                            return result
                        continue
                    opened = self.direct._open(route, "receipt", peer._frame(sample.payload))
                    if opened == {"binding": signed, "payload": ""} and self.direct._current(route):
                        return True
                except FAILURES:
                    continue
        except Exception as error:
            if unknown_on_missing:
                raise RecordOutcomeUnknown("unknown") from error
            if isinstance(error, TimeoutError):
                return False
            raise
        if unknown_on_missing:
            raise RecordOutcomeUnknown("unknown")
        return False

    def answer(self, selector, payload):
        try:
            frame = peer._frame(payload)
            route = next((item for item in peer.routes_for(self.app, space_id=frame["spaceId"], form="either")
                          if item.view["spaceId"] == frame["spaceId"] and item.view["revision"] == frame["revision"]
                          and item.peer["deviceId"] == frame["deviceId"]), None)
            if route is None:
                return
            opened = self.direct._open(route, "body", frame)
            body = base64.b64decode(opened["payload"] + "==", altchars=b"-_")
            signed = opened["binding"]
            if len(body) > MAX_BYTES:
                return
            decoded = json.loads(body, object_pairs_hook=_unique_fields)
            proto, stamp, cid, action, data = decoded
            if (
                proto != PROTOCOL or type(stamp) is not int
                or abs(time.time_ns() // 1000000 - stamp) > 30000
                or not isinstance(cid, str) or not is_group_id_segment(cid)
                or signed != _binding(route, cid, signed["messageId"], body, incoming=True)
                or not self.direct._current(route)
            ):
                return
            _body_bytes(decoded)
            result = self.receive(route, cid, action, data)
            if not result or not self.direct._current(route):
                return
            if action in leave.ACTIONS or action == "snapshot-v2":
                if action in leave.ACTIONS and not leave.valid_result(data, result):
                    return
                kind = "snapshot-v2-result" if action == "snapshot-v2" else "leave-result"
                reply = _body_bytes([PROTOCOL, time.time_ns() // 1000000, cid, kind, action, signed["digest"], result])
                if len(reply) > MAX_BYTES:
                    return
                bound = _binding(route, cid, signed["messageId"], reply, incoming=False)
                yield self.key(self.app.node_id), self.direct._seal(route, "body", bound, reply)
            else:
                yield self.key(self.app.node_id), self.direct._seal(route, "receipt", signed, b"")
        except FAILURES:
            return
