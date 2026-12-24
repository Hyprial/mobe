"""Direct user messages over authenticated device queries. The inbox owns durable acceptance."""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
import hashlib
import json
import time
from typing import Any

from mobe.core.domain.messaging.interface import (
    DEFAULT_HOLD_TTL_MS, DeliveryLifecycle, InboxMessage, check_summary,
    decode_delivery_frame, encode_delivery_frame, posted_block,
)
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.identity import org_from_space_name
from mobe.kernel import (
    MEMBERSHIP_BUDGETS, DaemonRequestError, canonical_user_uri, ipc_errors, is_agent_id_segment, is_group_id_segment,
    member_actor_parts, parse_agent_uri,
)

from . import _trace_route, verified_roster


@dataclass(frozen=True)
class Route:
    org: str
    view: dict[str, Any]
    local: dict[str, Any]
    peer: dict[str, Any]

    @property
    def pin(self) -> str:
        """Bind one exchange to the original space, revision and both admitted seats."""
        return self._digest(
            ("spaceId", "tailnetId", "tailnetRevision", "revision"),
            ("uid", "deviceId", "masterPublic", "serverPublic"),
        )

    @property
    def seat_pin(self) -> str:
        """Bind a queued message to the original space, network and both admitted seats.

        It names no roster revision, because any other device's change moves
        that. Every use still verifies the current roster. A removed device
        cannot return under its device ID and a removed seat returns with a
        later ``addedAt``, so neither inherits a queued message.
        """
        return self._digest(
            ("spaceId", "tailnetId"),
            ("uid", "deviceId", "masterPublic", "serverPublic", "addedAt", "aclAddedAt"),
        )

    @property
    def message_pins(self) -> tuple[str, str]:
        """What a stored message may carry: earlier builds stored ``pin``."""
        return self.seat_pin, self.pin

    def _digest(self, scope: tuple[str, ...], seat: tuple[str, ...]) -> str:
        devices = sorted([row[key] for key in seat] for row in (self.local, self.peer))
        data = json.dumps([[self.view[key] for key in scope], devices], separators=(",", ":")).encode()
        return hashlib.sha256(data).hexdigest()

    def params(self, purpose: str) -> dict[str, Any]:
        return {
            "purpose": purpose, "peerDeviceId": self.peer["deviceId"],
            **{key: self.view[key] for key in ("spaceId", "tailnetId", "revision", "tailnetRevision")},
            "peerMasterPublic": self.peer["masterPublic"], "peerServerPublic": self.peer["serverPublic"],
            "selfMasterPublic": self.local["masterPublic"], "selfServerPublic": self.local["serverPublic"],
        }


def routes_for(
    app: Any, *, required_org: str | None = None, owner_devices: bool = False,
    space_id: str | None = None, errors: set[str] | None = None,
):
    for org, view, local, members in local_rosters(
        app, required_org=required_org, owner_devices=owner_devices, space_id=space_id, errors=errors,
    ):
        for row in members:
            if (row["uid"] == local["uid"]) == owner_devices and row["deviceId"] != app.node_id:
                yield Route(org, view, local, row)


def local_rosters(
    app: Any, *, required_org: str | None = None, owner_devices: bool = False,
    space_id: str | None = None, errors: set[str] | None = None,
):
    """Include verified local seats even when there are no remaining peers."""
    uid = app._bound_inbox_uid()
    if not uid or not callable(getattr(app, "_dm_roster", None)):
        if required_org is not None:
            _trace_route(app, "no_bound_user" if not uid else "no_roster_reader")
        return
    try:
        fs = app._require_orgfs_runtime().facade
        spaces = sorted(fs.spaces(), key=lambda item: item.space_id)
    except (DaemonRequestError, OrgFsError, OSError, RuntimeError, ValueError):
        if required_org is not None:
            _trace_route(app, "directory_read_failed")
        elif owner_devices:
            _trace_route(app, "directory_read_failed", key=("owner-directory",), deduplicate=True)
        return
    if owner_devices:
        _trace_route(app, "clear", key=("owner-directory",), deduplicate=True)
    matched = False
    for space in spaces:
        if space_id is not None and space.space_id != space_id:
            continue
        org = org_from_space_name(space.name, space_id=space.space_id)
        if org is None or (required_org is not None and org != required_org):
            continue
        matched = True
        if required_org is not None:
            view = verified_roster(
                app, fs, space.space_id, report_outage=True, raise_outage=True,
            )
        elif owner_devices:
            view = verified_roster(
                app,
                fs,
                space.space_id,
                report_outage=True,
                trace_key=("owner-space", space.space_id),
                deduplicate=True,
            )
        else:
            view = verified_roster(app, fs, space.space_id, report_outage=False, errors=errors)
        if view is None:
            if required_org is not None:
                _trace_route(app, "unverified_roster")
            continue
        members = sorted(view["members"], key=lambda row: row["deviceId"])
        local = next((row for row in members if row["deviceId"] == app.node_id and row["uid"] == uid), None)
        if local is None:
            if required_org is not None:
                _trace_route(app, "no_matching_local_seat")
            elif owner_devices:
                _trace_route(
                    app,
                    "no_matching_local_seat",
                    key=("owner-space", space.space_id),
                    deduplicate=True,
                )
            continue
        if owner_devices:
            _trace_route(
                app,
                "clear",
                key=("owner-space", space.space_id),
                deduplicate=True,
            )
        yield org, view, local, members
    if required_org is not None and not matched:
        _trace_route(app, "no_matching_org")


_AGENT_FRAME = b"mobe-agent-dm/v1\n"


def _registered(app, author):
    address = parse_agent_uri(author)
    if not address or address[:2] != (app.owner, app.node_id) or not is_agent_id_segment(address[2]):
        return False
    agent = app.agents.get(author)
    return agent is not None and agent.uri == author and (agent.owner, agent.machine, agent.agent_id) == address


def _entry_agent(app, author):
    """The Agent a named member writes for: only the current entry member of its cell has one."""
    cell = app._terminal_member_cell(author)
    if cell is not None:
        return cell[0].uri if cell[1] == cell[2] else None
    scope = app._entry_reply_scope(author)
    return scope[0] if scope is not None else None


def agent_author(app, caller):
    author = caller.sender
    address = parse_agent_uri(author)
    if caller.via not in ("session", "daemon") or caller.on_behalf_of is not None or address is None:
        raise app._sender_not_authenticated(author)
    if member_actor_parts(address[2]) is not None:
        author = _entry_agent(app, author) if caller.via == "session" else None
        if author is None:
            raise app._sender_not_authenticated(caller.sender)
    if not _registered(app, author):
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "a registered Agent ID is required")
    return author


def _published(app, route, author, *, incoming, targets=None):
    device = route.peer if incoming else route.local
    address = parse_agent_uri(author)
    if (
        not address or not is_agent_id_segment(address[2])
        or address[:2] != (device.get("owner"), device["deviceId"])
        or (not incoming and not _registered(app, author))
    ):
        return False
    if targets is None:
        targets = app._published_chat_directory()["targets"]
    rows = [
        row for row in targets
        if route.org in row["orgs"] and row["agentId"] == address[2]
    ]
    return (
        len(rows) == 1 and rows[0]["targetKind"] == "agent" and rows[0]["deliverable"] is True
        and rows[0]["targetUri"] == rows[0]["actor"] == author
    )


def _validate_request(message):
    check_summary(message.summary, required=True)
    key = message.idempotency_key
    payload = json.loads(message.payload)
    if (
        message.intent != "request" or message.expires_at_ms is not None
        or not isinstance(key, str) or not key.rpartition(":")[0].endswith(f":{message.recipient}")
        or not key.rpartition(":")[2].isdecimal()
        or message.message_id != InboxMessage.direct_request_id(message.sender, key)
        or not isinstance(payload, dict) or not isinstance(payload.get("message"), str)
        or not payload["message"] or payload.get("origin") not in ({"via": "session"}, {"via": "daemon"})
        or set(payload) != {"message", "topic", "origin", *posted_block(payload)}
    ):
        raise ValueError("invalid Agent request")


def _binding(app, message: InboxMessage, route: Route, digest: str, *, incoming: bool) -> dict[str, str]:
    sender, recipient = (route.peer, route.local) if incoming else (route.local, route.peer)
    if message.agent_direct:
        _validate_request(message)
        if not _published(app, route, message.sender, incoming=incoming):
            raise ValueError("unverified Agent")
    else:
        if message.sender != canonical_user_uri(sender["uid"]):
            raise ValueError("direct user sender changed")
        if incoming:
            check_summary(message.summary, required=False)
    if message.recipient != canonical_user_uri(recipient["uid"]):
        raise ValueError("direct user participants changed")
    return {
        "senderUid": sender["uid"], "recipientUid": recipient["uid"],
        "senderDeviceId": sender["deviceId"], "recipientDeviceId": recipient["deviceId"],
        "messageId": message.message_id, "conversationId": message.conversation_id, "digest": digest,
    }


def _payload(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _wire(route: Route, ciphertext: str) -> bytes:
    return json.dumps({
        "spaceId": route.view["spaceId"], "deviceId": route.local["deviceId"],
        "revision": route.view["revision"], "ciphertext": ciphertext,
    }, separators=(",", ":")).encode()


def _frame(data: bytes) -> dict[str, str]:
    if not data or len(data) > 1048576:
        raise ValueError("invalid direct frame size")
    frame = json.loads(data)
    if (
        not isinstance(frame, dict) or set(frame) != {"spaceId", "deviceId", "revision", "ciphertext"}
        or not all(isinstance(v, str) and v for v in frame.values())
    ):
        raise ValueError("invalid direct frame")
    return frame


def body_bytes(message: InboxMessage) -> bytes:
    body = (_AGENT_FRAME if message.agent_direct else b"") + encode_delivery_frame(message)
    if len(body) > 737280 or len(message.conversation_id.encode()) > 1024:
        raise ValueError("direct message too large")
    return body


class DirectMessages:
    def __init__(self, app, session, keys, *, access=None):
        self.access = access
        self.app = app
        self.session = session
        self.keys = keys
        self.registration = None
        self._receive = None
        self.groups = None
        self.owner_exchange = None

    def bind_receiver(self, receive):
        """Bind the same committed receive operation as local delivery."""
        if self._receive is not None:
            raise RuntimeError("direct receiver already bound")
        self._receive = receive

    def _key(self, device):
        return f"{self.keys.prefix}/dm/{self.keys.encode_identity(device)}"

    def start(self):
        if self._receive is None:
            raise RuntimeError("direct receiver not bound")
        self.registration = self.session.declare_query_handler(self._key(self.app.node_id), self._answer)

        if callable(getattr(self.app, "_dm_roster", None)):
            from ..inbox_surface.groups.remote.exchange import GroupExchange
            from ..inbox_surface.groups.requests import group_log

            self.groups = GroupExchange(self, lambda: group_log(self.app, local_only=True))
            self.groups.worker.start()
            from .owner import OwnerExchange

            if self.access is not None:
                self.owner_exchange = OwnerExchange(self)
                self.owner_exchange.start()

    def close(self):
        if self.owner_exchange is not None:
            self.owner_exchange.close()
            self.owner_exchange = None
        if self.groups is not None:
            self.groups.close()
            self.groups = None
        if self.registration is not None:
            self.registration.close()
            self.registration = None

    def _current(self, route):
        return any(item == route for item in routes_for(self.app, space_id=route.view["spaceId"]))

    def _open(self, route, purpose, frame):
        if (
            frame["spaceId"] != route.view["spaceId"] or frame["deviceId"] != route.peer["deviceId"]
            or frame["revision"] != route.view["revision"]
        ):
            raise ValueError("direct route changed")
        return self.app._device_keys.dm_open(
            {**route.params(purpose), "ciphertext": frame["ciphertext"]}, deadline=10.0,
        )

    def _seal(self, route, purpose, binding, body):
        sealed = self.app._device_keys.dm_seal(
            {**route.params(purpose), "binding": binding, "payload": _payload(body)}, deadline=10.0,
        )
        return _wire(route, sealed["ciphertext"])

    def deliver(self, message):
        try:
            prefix = "agent-dm:" if message.agent_direct else ""
            route = next((item for item in routes_for(self.app)
                          if message.reply_device in [prefix + pin for pin in item.message_pins]
                          and canonical_user_uri(item.peer["uid"]) == message.recipient), None)
            if route is None:
                return False
            body = body_bytes(replace(message, origin_node=self.app.node_id))
            binding = _binding(self.app, message, route, hashlib.sha256(body).hexdigest(), incoming=False)
            wire = self._seal(route, "body", binding, body)
            samples = self.session.query(
                self._key(route.peer["deviceId"]), wire,
                timeout=MEMBERSHIP_BUDGETS["dm-roster"].seconds, all_replies=True,
            )
            for sample in samples:
                try:
                    result = self._open(route, "receipt", _frame(sample.payload))
                except (ValueError, TypeError, KeyError, RuntimeError):
                    continue
                if (
                    result == {"binding": binding, "payload": ""} and self._current(route)
                    and (not message.agent_direct or _published(self.app, route, message.sender, incoming=False))
                ):
                    return True
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, DaemonRequestError):
            return False
        return False

    def _answer(self, selector, payload):
        try:
            frame = _frame(payload)
            route = next((item for item in routes_for(self.app, space_id=frame["spaceId"])
                          if item.view["spaceId"] == frame["spaceId"]
                          and item.peer["deviceId"] == frame["deviceId"]), None)
            if route is None:
                return
            opened = self._open(route, "body", frame)
            body = base64.b64decode(opened["payload"] + "==", altchars=b"-_")
            digest = hashlib.sha256(body).hexdigest()
            encoded = body.removeprefix(_AGENT_FRAME)
            if not isinstance(json.loads(encoded), dict):
                return
            message = decode_delivery_frame(encoded)
            if encoded != body:
                message = replace(message, reply_device=f"agent-dm:{route.seat_pin}")
            if message.agent_direct != (encoded != body):
                return
            binding = _binding(self.app, message, route, digest, incoming=True)
            now = time.time_ns() // 1_000_000
            if (
                binding != opened["binding"] or body_bytes(message) != body
                or message.origin_node != route.peer["deviceId"]
                or not message.message_id or not message.conversation_id
                or is_group_id_segment(message.conversation_id)
                or message.lifecycle != DeliveryLifecycle.DURABLE_SERVICE
                or message.intent not in ("request", "reply")
                or not -60000 <= now - message.created_at_ms <= DEFAULT_HOLD_TTL_MS
                or not self._current(route)
            ):
                return
            prefix = "agent-dm" if message.agent_direct else "dm"
            result = self._receive(replace(message, idempotency_key=f"{prefix}:{route.seat_pin}:{digest}"))
            if result.code == "DELIVERY_REJECTED" and self.app._inbox.has_received(message.message_id):
                result = self._receive(replace(message, idempotency_key=f"{prefix}:{route.pin}:{digest}"))
            if result.acknowledged and self._current(route):
                yield self._key(self.app.node_id), self._seal(route, "receipt", binding, b"")
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, DaemonRequestError):
            return


def _online_devices(app) -> frozenset[str]:
    """Devices whose daemon announces itself now; empty when presence cannot answer."""
    try:
        return frozenset(app._presence.raw_online_actors())
    except (AttributeError, OSError, RuntimeError):
        return frozenset()


def recipient_pin(app, recipient: str, *, agent: str | None = None, origin: tuple[str, str] | None = None) -> str:
    """Prefer the online device that wrote last, then any online one, then the same order ignoring presence."""
    online = _online_devices(app) if agent is None else frozenset()
    ranked: dict[int, str] = {}
    found_recipient = False
    errors: set[str] = set()
    if getattr(app, "_direct_messages", None) is not None:
        for route in routes_for(app, errors=errors):
            if canonical_user_uri(route.peer["uid"]) == recipient:
                if agent is None:
                    device = route.peer["deviceId"]
                    wrote_last = origin is None or origin in [(device, pin) for pin in route.message_pins]
                    rank = (0 if device in online else 2) + (0 if wrote_last else 1)
                    if rank == 0:
                        return route.seat_pin
                    ranked.setdefault(rank, route.seat_pin)
                    continue
                found_recipient = True
                if _published(app, route, agent, incoming=False):
                    return f"agent-dm:{route.seat_pin}"
    if ranked:
        return ranked[min(ranked)]
    message = "no verified direct recipient"
    if found_recipient:
        message = "Agent publication is missing or ambiguous in the shared organization"
    data = {"target": recipient}
    if not found_recipient and "ROSTER_ROLLBACK" in errors:
        message = "the organization roster is being updated; retry shortly"
        data["reason"] = "roster-updating"
    raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, message, data)


def reply_pin(app, original: InboxMessage) -> str:
    for route in routes_for(app):
        if (
            route.peer["deviceId"] == original.origin_node
            and canonical_user_uri(route.peer["uid"]) == original.sender
            and (original.idempotency_key or "").startswith(tuple(f"dm:{pin}:" for pin in route.message_pins))
        ):
            return route.seat_pin
    raise DaemonRequestError(ipc_errors.MESSAGE_REPLY_UNAVAILABLE, "original delivery no longer verified")


def verify_size(message: InboxMessage, device: str) -> None:
    try:
        body_bytes(replace(message, origin_node=device))
    except ValueError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "direct message too large") from error


def user_targets(app):
    rows = {}
    for route in routes_for(app):
        address = canonical_user_uri(route.peer["uid"])
        row = rows.setdefault(address, {
            "targetKind": "user", "targetUri": address, "actor": address, "status": "unknown",
            "deliverable": True, "displayName": route.peer["owner"], "orgs": [],
        })
        if route.org not in row["orgs"]:
            row["orgs"].append(route.org)
    return rows
