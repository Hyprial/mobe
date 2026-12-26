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

    def _leave_result(self, route, signed, action, data, payload):
        opened = self.direct._open(route, "body", peer._frame(payload))
        body = base64.b64decode(opened["payload"] + "==", altchars=b"-_")
        if len(body) > MAX_BYTES:
            return None
        proto, stamp, cid, kind, reply_action, digest, result = json.loads(body)
        if (proto != PROTOCOL or type(stamp) is not int or abs(time.time_ns() // 1000000 - stamp) > 30000
                or kind != "leave-result" or cid != signed["conversationId"]
                or reply_action != action or digest != signed["digest"]
                or opened["binding"] != _binding(route, cid, signed["messageId"], body, incoming=True)
                or not leave.valid_result(data, result) or not self.direct._current(route)):
            return None
        return result

    def send(self, route, cid, action, data, *, unknown_on_missing=False):
        """Return a verified leave result, or an empty-receipt acknowledgement for other actions."""

        body = _body_bytes([PROTOCOL, time.time_ns() // 1000000, cid, action, data])
        if len(body) > MAX_BYTES:
            if action == "post":
                raise PostTooLarge
            return False
        signed = _binding(route, cid, str(uuid4()), body, incoming=False)
        sealed = self.direct._seal(route, "body", signed, body)
        key = self.key(route.peer["deviceId"])
        try:
            for sample in self.direct.session.query(key, sealed, timeout=5.0, all_replies=True):
                try:
                    if action in leave.ACTIONS:
                        result = self._leave_result(route, signed, action, data, sample.payload)
                        if result:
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
            decoded = json.loads(body)
            proto, stamp, cid, action, data = decoded
            if (
                proto != PROTOCOL or type(stamp) is not int or len(body) > MAX_BYTES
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
            if action in leave.ACTIONS:
                if not leave.valid_result(data, result):
                    return
                reply = _body_bytes([PROTOCOL, time.time_ns() // 1000000, cid, "leave-result",
                                     action, signed["digest"], result])
                bound = _binding(route, cid, signed["messageId"], reply, incoming=False)
                yield self.key(self.app.node_id), self.direct._seal(route, "body", bound, reply)
            else:
                yield self.key(self.app.node_id), self.direct._seal(route, "receipt", signed, b"")
        except FAILURES:
            return
