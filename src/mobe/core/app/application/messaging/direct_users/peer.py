"""Direct user messages over authenticated device queries. The inbox owns durable acceptance.

A route names its two seats in one of two forms. The pair form comes from the signed
device list on this device; its revision covers the two devices alone and both compute
it, so nobody else is asked. The fetched form is the roster of the managing device.
A sender uses the pair form only for a device that takes part in the list. A receiver
takes the form that the frame names. A stored message carries no form, only the seats,
and is sealed again for every attempt, so it survives a change of form.

A fetched route always holds the whole roster, also when the list already covers some of
its devices: those are only left out as peers. So reading a route again compares equal
exactly as long as the roster is the same.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from functools import partial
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

from . import _trace_route, listed_roster, verified_roster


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
    def form(self) -> str:
        return "pair" if self.view.get("pair") else "fetched"

    def same_exchange(self, other: Route) -> bool:
        """The same pin, or the same two seats when only one of the routes is in the pair form."""
        return self.pin == other.pin or self.form != other.form and self.seat_pin == other.seat_pin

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


def _route(org: str, view: dict[str, Any], local: dict[str, Any], row: dict[str, Any]) -> Route:
    if "pair" not in row:
        return Route(org, view, local, row)
    revision, number = row["pair"]
    scope = {key: view[key] for key in ("spaceId", "tailnetId", "authorityDeviceId")}
    peer = {key: value for key, value in row.items() if key not in ("pair", "listed")}
    return Route(org, scope | {"pair": True, "revision": revision, "tailnetRevision": number}, local, peer)


def routes_for(
    app: Any, *, required_org: str | None = None, owner_devices: bool = False,
    space_id: str | None = None, errors: set[str] | None = None, form: str = "send",
):
    """Yield the routes in one form of ``local_rosters``."""
    for org, view, local, members in local_rosters(
        app, required_org=required_org, owner_devices=owner_devices, space_id=space_id, errors=errors, form=form,
    ):
        for row in members:
            if (row["uid"] == local["uid"]) == owner_devices and row["deviceId"] != app.node_id:
                yield _route(org, view, local, row)


def _views(app: Any, fs: Any, space: str, form: str, fetch):
    """Yield the local view and then, only if needed, the fetched one, each with the devices to leave out."""
    listed = listed_roster(app, fs, space, receiving=form != "send") if form != "fetched" else None
    known: set[str] = set()
    if listed is not None and form == "send":
        members = [row for row in listed["members"] if row.get("listed", True)]
        listed = listed | {"members": members}
        known = {row["deviceId"] for row in members} - {app.node_id}
    if listed is not None:
        yield listed, set()
    if form == "pair" or form == "send" and listed is not None and listed["complete"]:
        return
    yield fetch(), known


def local_rosters(
    app: Any, *, required_org: str | None = None, owner_devices: bool = False,
    space_id: str | None = None, errors: set[str] | None = None, form: str = "send",
):
    """Include verified local seats even when there are no remaining peers.

    ``form`` is "send" for each device once, in the form to use towards it, "either" for a
    received frame or pin, which is tried in the pair form first, or the one form to read
    again. The managing device is asked only when the caller goes on past the local rows.
    """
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
            options: dict[str, Any] = {"report_outage": True, "raise_outage": True}
        elif owner_devices:
            options = {"report_outage": True, "trace_key": ("owner-space", space.space_id), "deduplicate": True}
        else:
            options = {"report_outage": False, "errors": errors}
        fetch = partial(verified_roster, app, fs, space.space_id, **options)
        for view, known in _views(app, fs, space.space_id, form, fetch):
            if view is None:
                if required_org is not None:
                    _trace_route(app, "unverified_roster")
                continue
            members = sorted(
                (row for row in view["members"] if row["deviceId"] not in known), key=lambda row: row["deviceId"],
            )
            local = next((row for row in members if row["deviceId"] == app.node_id and row["uid"] == uid), None)
            if local is None:
                if required_org is not None:
                    _trace_route(app, "no_matching_local_seat")
                elif owner_devices:
                    _trace_route(
                        app, "no_matching_local_seat", key=("owner-space", space.space_id), deduplicate=True,
                    )
                continue
            if owner_devices and view.get("complete", True):
                _trace_route(app, "clear", key=("owner-space", space.space_id), deduplicate=True)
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


def agent_author(app, caller):
    author = caller.sender
    address = parse_agent_uri(author)
    if caller.via not in ("session", "daemon") or caller.on_behalf_of is not None or address is None:
        raise app._sender_not_authenticated(author)
    if member_actor_parts(address[2]) is not None:
        scope = app._entry_reply_scope(author) if caller.via == "session" else None
        if scope is None:
            raise app._sender_not_authenticated(author)
        author = scope[0]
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
        return any(item == route for item in routes_for(
            self.app, space_id=route.view["spaceId"], form=route.form,
        ))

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
            route = next((item for item in routes_for(self.app, space_id=frame["spaceId"], form="either")
                          if item.view["spaceId"] == frame["spaceId"] and item.view["revision"] == frame["revision"]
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
