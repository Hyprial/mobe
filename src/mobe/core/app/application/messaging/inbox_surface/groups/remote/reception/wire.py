"""Point-to-point, versioned receptionist traffic on the direct device transport.

Requests and answers are both sealed bodies. A receipt for a group action is
never a reply to a question, and neither kind of traffic enters the worker inbox.
"""

import base64
import json
import sqlite3
import time
from uuid import uuid4

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown, default_conversation_id, endpoint_key
from mobe.kernel import canonical_user_uri, parse_agent_uri

from ..channel import FAILURES, _binding

_PROTOCOL = "mobe.dm.reception.v1"
_LIMIT = 16_384
_REFUSED = (*FAILURES, sqlite3.Error, RecursionError)


def conversation(user, agent):
    return default_conversation_id(endpoint_key(user), endpoint_key(agent))


def _require(condition):
    if not condition:
        raise PermissionError


def _stamp():
    return time.time_ns() // 1_000_000


def _seal(direct, route, cid, request, packet):
    body = json.dumps([_PROTOCOL, _stamp(), route.org, request, packet],
                      separators=(",", ":"), ensure_ascii=False).encode()
    _require(len(body) <= _LIMIT)
    signed = _binding(route, cid, uuid4().hex, body, incoming=False)
    return signed, direct._seal(route, "body", signed, body)


def _open(direct, route, frame, request):
    opened = direct._open(route, "body", frame)
    signed = opened["binding"]
    body = base64.b64decode(opened["payload"] + "==", altchars=b"-_")
    _require(len(body) <= _LIMIT)
    proto, stamp, org, original, packet = json.loads(body)
    _require(proto == _PROTOCOL and org == route.org and original == request and type(stamp) is int
             and abs(_stamp() - stamp) <= 30_000 and isinstance(packet, dict)
             and signed == _binding(route, signed["conversationId"], signed["messageId"], body, incoming=True)
             and direct._current(route))
    return signed, packet


class ReceptionChannel:
    def __init__(self, direct, local):
        self.direct = direct
        self.local = local
        self.registration = direct.session.declare_query_handler(self.key(direct.app.node_id), self.answer)

    def key(self, device):
        keys = self.direct.keys
        return f"{keys.prefix}/dm/reception/v1/{keys.encode_identity(device)}"

    def close(self):
        self.registration.close()

    def query_peer(self, route, agent, action, data):
        cid = conversation(canonical_user_uri(route.local["uid"]), agent)
        request = {"recipient": agent, "action": action, "data": data}
        signed, sealed = _seal(self.direct, route, cid, None, request)
        try:
            key = self.key(route.peer["deviceId"])
            for sample in self.direct.session.query(key, sealed, timeout=8.0, all_replies=True):
                try:
                    echoed, result = _open(self.direct, route, peer._frame(sample.payload), signed)
                    if echoed["conversationId"] == cid:
                        return result
                except _REFUSED:
                    continue
        except _REFUSED as error:
            raise RecordOutcomeUnknown("unknown") from error
        raise RecordOutcomeUnknown("unknown")

    def answer(self, selector, payload):
        from .dialog import receive

        app = self.direct.app
        try:
            _require(selector == self.key(app.node_id))
            frame = peer._frame(payload)
            route, = [item for item in peer.routes_for(app, space_id=frame["spaceId"])
                      if item.view["spaceId"] == frame["spaceId"] and item.peer["deviceId"] == frame["deviceId"]]
            signed, packet = _open(self.direct, route, frame, None)
            _require(set(packet) == {"recipient", "action", "data"} and isinstance(packet["recipient"], str))
            agent = packet["recipient"]
            cid = conversation(canonical_user_uri(route.peer["uid"]), agent)
            parsed = parse_agent_uri(agent)
            _require(parsed and parsed[:2] == (app.owner, app.node_id) and signed["conversationId"] == cid)
            result = receive(app, self.local(), route, agent, packet["action"], packet["data"])
            if self.direct._current(route):
                yield self.key(app.node_id), _seal(self.direct, route, cid, signed, result)[1]
        except _REFUSED:
            return
