"""Correlated v8 membership commands use operation-specific exchange budgets.

Redeem includes two Go control exchanges. Late replies remain correlated and
are aged out by the shared response demultiplexer, never misattributed.
Transport diagnostics follow contract/sidecar-tailcat: byte counts include at
most one overflow-detection byte beyond the control frame maximum, not content.

Decision (2026-12-10): ``tailnet-shutdown`` and ``tailnet-forget`` join the
operation table. Both were budgeted in ``MEMBERSHIP_BUDGETS``, documented in
``contract/tailcat-admission`` and implemented by the sidecar, but only the
test double answered them, so a confirmed ``org delete`` marked the org
deleted and then failed with ``BAD_REQUEST`` before the tailnet closed.
Composite totals (``join``, ``join-cli``, ``join-ipc``) name no sidecar
operation and stay out.
"""
from __future__ import annotations

import ipaddress
import json
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mobe.kernel import ipc_errors

from ..policy import (
    FORWARD_PROTOCOL_VERSION,
    ForwardingSidecarError,
    SidecarCapabilityMissing,
    membership_wait_seconds,
    remote_cause,
)
from ..replies import ReplyWaiter

PREVIEW_OPERATIONS = frozenset({
    "invite-preview-v1", "invite-confirm-v1", "invite-project-v1", "invite-invalidate-v1",
})
LOCAL_ROSTER_OPS = frozenset({'org-roster-evidence', 'org-roster-seal', 'org-roster-open'})
SIGNED_ROSTER_OPS = frozenset({"signed-roster-get", "signed-roster-put"})
OPERATIONS = PREVIEW_OPERATIONS | LOCAL_ROSTER_OPS | SIGNED_ROSTER_OPS | frozenset({
    "membership-init", "roster-fetch", "member-announce", "member-revoke",
    "membership-status", "invite-create", "invite-redeem", "authority-repin", "authority-set", "replica-allow", "replica-offer",
    "tailnet-shutdown", "tailnet-forget", "invite-decisions", "invite-withdraw",
    "dm-roster", "dm-seal", "dm-open", "signing-key-set",
})
CAPABILITIES = frozenset({"tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1"})
CONTROL_FRAME_MAX_BYTES = 1 << 20


def _local_roster_result(op: str, data: dict[str, Any]) -> bool:
    if op != 'org-roster-evidence':
        field = 'box' if op == 'org-roster-seal' else 'plaintext'
        return (set(data) == {field} and isinstance(data[field], str)
                and re.fullmatch('[A-Za-z0-9_-]+', data[field]) is not None)
    fields = {'tailnetId', 'spaceId', 'role', 'revision', 'leaseRemainingSeconds', 'authority', 'members'}
    device = {'deviceId', 'owner', 'masterPublic', 'serverPublic'}
    pin, members = data.get('authority'), data.get('members')
    if (not isinstance(pin, dict) or set(pin) != device or not isinstance(members, list) or not members
            or any(not isinstance(row, dict) or set(row) != device | {'state', 'revision'} for row in members)):
        return False
    lease = data.get('leaseRemainingSeconds')
    if data.get('role') == 'member':
        return set(data) == fields and type(lease) is int and 0 <= lease <= 300
    query = data.get('query')
    return (data.get('role') == 'authority' and set(data) == fields | {'query', 'signingKeys'}
            and lease is None and isinstance(data['signingKeys'], list) and isinstance(query, dict)
            and set(query) == {'authority', 'tailnetRevision', 'grants'} and query['authority'] == pin
            and query['tailnetRevision'] == data['revision'] and isinstance(query['grants'], list))


@dataclass(frozen=True, slots=True)
class RosterRead:
    wait: Callable[[float], dict[str, Any]]
    release: Callable[[], None]


def _diagnostic_node(value: object) -> bool:
    if not isinstance(value, str) or ':' not in value:
        return False
    host, port = value.rsplit(':', 1)
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 0 < int(port) <= 65535:
        return False
    if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', host):
        return True
    if host.startswith('[') and host.endswith(']'):
        try:
            ipaddress.IPv6Address(host[1:-1])
            return '%' not in host
        except ValueError:
            pass
    return False


def transport_diagnostic(value: object) -> dict[str, Any] | None:
    """Accept closed transport classifications and bounded counts, never payloads."""
    required = {'stage', 'cause', 'proxy'}
    if (not isinstance(value, dict) or not required <= value.keys()
            or not value.keys() <= required | {'attempts', 'bytesReceived'}):
        return None
    vocabulary = {
        'stage': ('control', 'derp', 'sidecar'),
        'cause': ('proxy-rejected', 'connection-refused', 'dns-failed', 'tls-failed',
                  'deadline-exceeded', 'transport-failed', 'response-timeout'),
        'proxy': ('configured', 'not-configured'),
    }
    if any(value[key] not in allowed for key, allowed in vocabulary.items()):
        return None
    if 'bytesReceived' in value:
        count = value['bytesReceived']
        if (type(count) is not int or not 0 <= count <= CONTROL_FRAME_MAX_BYTES + 1
                or value['stage'] != 'control'
                or value['cause'] not in ('deadline-exceeded', 'transport-failed')):
            return None
    if 'attempts' in value:
        attempts = value['attempts']
        if not isinstance(attempts, list):
            return None
        for attempt in attempts:
            if (not isinstance(attempt, dict)
                    or set(attempt) not in ({'node', 'cause'}, {'node', 'cause', 'source'})
                    or not _diagnostic_node(attempt['node'])
                    or attempt['cause'] not in vocabulary['cause']
                    or ('source' in attempt and attempt['source'] != 'diagnostic-probe')):
                return None
        return dict(value, attempts=[dict(attempt) for attempt in attempts])
    return dict(value)


def diagnostic_message(data: dict[str, Any]) -> str:
    message = f"{data['stage']} unreachable: {data['cause']} (proxy {data['proxy']})."
    return message + ''.join(
        f" {attempt['node']}: {attempt['cause']}"
        + (' (diagnostic probe).' if attempt.get('source') else '.')
        for attempt in data.get('attempts', [])
    )


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


class MembershipWireMixin:
    @property
    def invite_preview_capable(self) -> bool:
        return getattr(self, "_invite_preview_capable", False) is True

    @property
    def org_read_local_capable(self) -> bool:
        return getattr(self, '_org_read_local_capable', False) is True

    def _validate_running_membership(self, event):
        readiness = event.get('readiness')
        if (event.get('requestId') != self._up['requestId']
                or not isinstance(readiness, dict)
                or set(readiness) != {'sidecar', 'control', 'member'}
                or any(type(value) is not bool for value in readiness.values())
                or not readiness['sidecar'] or not readiness['control']):
            raise ForwardingSidecarError(
                f"Invalid v{FORWARD_PROTOCOL_VERSION} startup readiness/correlation.",
                code='SIDECAR_PROTOCOL_MISMATCH',
            )
        self.readiness = dict(readiness)

    def set_dm_roster_source(self, source: Callable[[str, str, str, dict], dict | None]) -> None:
        self._dm_roster_source = source

    def _reply_to_admission_read(self, raw: bytes) -> bool:
        """Consume private callbacks before queueing; old v8 policy reads get no reply."""
        if len(raw) > CONTROL_FRAME_MAX_BYTES or not (
            b'"dm-roster-read"' in raw or b'"org-admission-read"' in raw
        ):
            return False
        try:
            event = json.loads(raw, object_pairs_hook=unique_object)
        except (UnicodeDecodeError, ValueError):
            return False
        if not isinstance(event, dict):
            return False
        if event.get("event") == "org-admission-read":
            return event.get("v") == FORWARD_PROTOCOL_VERSION
        if event.get("event") != "dm-roster-read":
            return False
        request_id, data = event.get("requestId"), event.get("data")
        fields = {"tailnetId", "spaceId", "requesterDeviceId", "query"}
        if (
            set(event) != {"v", "event", "requestId", "data"}
            or event["v"] != FORWARD_PROTOCOL_VERSION
            or not isinstance(request_id, str) or not request_id or len(request_id) > 128
            or not isinstance(data, dict) or set(data) != fields
            or not isinstance(data["query"], dict)
            or any(not isinstance(data[k], str) or not data[k] or len(data[k]) > 1024 for k in fields - {"query"})
        ):
            return True
        description = None
        try:
            if self._dm_roster_source is not None:
                description = self._dm_roster_source(
                    data["tailnetId"], data["spaceId"], data["requesterDeviceId"], data["query"],
                )
        except Exception:
            description = None
        response = {
            "v": FORWARD_PROTOCOL_VERSION, "op": "dm-roster-description",
            "requestId": request_id, "description": description,
        }
        if len(json.dumps(response).encode()) > 1024 * 1024 - 1024:
            response["description"] = None
        try:
            with self._write_lock:
                self._send(response)
        except ForwardingSidecarError:
            pass
        return True

    def membership_request(
        self, op: str, params: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        request_id, wait, waiter = self._start_membership(op, params, timeout)
        try:
            return self._membership_response(
                op, request_id, wait, waiter, time.monotonic() + wait
            )
        finally:
            self._unregister_reply(waiter)

    def start_roster_read(
        self, params: Mapping[str, Any], *, deadline: float
    ) -> RosterRead:
        """Write on the wire owner and let the requesting thread await its own read."""
        request_id, wait, waiter = self._start_membership(
            "dm-roster", params, None, deadline=deadline
        )

        def release() -> None:
            self._unregister_reply(waiter)

        def receive(timeout: float) -> dict[str, Any]:
            now = time.monotonic()
            try:
                if timeout <= 0 or now >= deadline:
                    raise ForwardingSidecarError(
                        "Roster request timed out before reading its response.",
                        code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                        details={"operation": "dm-roster", "leg": "dm-roster", "budgetSeconds": wait},
                    )
                return self._membership_response(
                    "dm-roster", request_id, wait, waiter, min(deadline, now + timeout)
                )
            finally:
                release()

        return RosterRead(wait=receive, release=release)

    def _start_membership(
        self, op: str, params: Mapping[str, Any], timeout: float | None, *, deadline: float | None = None
    ) -> tuple[str, float, ReplyWaiter]:
        if op in PREVIEW_OPERATIONS and not self.invite_preview_capable:
            raise SidecarCapabilityMissing("Invitation check unavailable.", code=ipc_errors.SERVICE_UNAVAILABLE)
        if op == "signing-key-set" and getattr(self, "_signing_key_capable", False) is not True:
            raise SidecarCapabilityMissing("This sidecar has no signing keys.", code="PEER_UPGRADE_REQUIRED")
        if op in LOCAL_ROSTER_OPS and not self.org_read_local_capable:
            raise SidecarCapabilityMissing('Local roster operations unavailable.', code='PEER_UPGRADE_REQUIRED')
        if op in SIGNED_ROSTER_OPS and getattr(self, "_signed_roster_capable", False) is not True:
            raise SidecarCapabilityMissing("This sidecar has no signed device list.", code="PEER_UPGRADE_REQUIRED")
        if op not in OPERATIONS or not isinstance(params, Mapping):
            raise ForwardingSidecarError("Invalid membership command.", code="BAD_REQUEST")
        request_id = uuid.uuid4().hex
        request = {"v": FORWARD_PROTOCOL_VERSION, "op": op,
                   "requestId": request_id, "params": dict(params)}
        size = (len(json.dumps(request, separators=(',', ':')).encode()) + 1
                if op in LOCAL_ROSTER_OPS else len(json.dumps(request).encode()))
        if size > CONTROL_FRAME_MAX_BYTES:
            raise ForwardingSidecarError("Membership frame is too large.", code="MEMBERSHIP_LIMIT_EXCEEDED")
        wait = membership_wait_seconds(op, timeout)
        waiter = self._register_reply(request_id)
        try:
            with self._write_lock:
                if deadline is not None:
                    wait = min(wait, deadline - time.monotonic())
                    if wait <= 0:
                        raise ForwardingSidecarError(
                            "Roster request timed out before dispatch.",
                            code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                        )
                self._send(request)
        except BaseException:
            self._unregister_reply(waiter)
            raise
        return request_id, wait, waiter

    def _membership_response(
        self, op: str, request_id: str, wait: float, waiter: ReplyWaiter, deadline: float,
    ) -> dict[str, Any]:
        try:
            event = self._next(waiter, deadline=deadline)
        except ForwardingSidecarError as error:
            if error.code == "FORWARD_PROTOCOL" and time.monotonic() >= deadline:
                raise ForwardingSidecarError(
                    f"Tailnet membership command {op} timed out after {wait:g}s.",
                    code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                    details={"operation": op, "leg": op, "budgetSeconds": wait},
                    cause=error.cause,
                ) from error
            raise
        if event.get("op") != op:
            raise ForwardingSidecarError("Membership response operation mismatch.", code="BAD_REQUEST")
        if event.get("event") == "error":
            data = transport_diagnostic(event.get('data'))
            message = diagnostic_message(data) if data else "Tailnet membership command failed."
            code = str(event.get("code") or "BAD_REQUEST")
            details = data or {}
            if code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT:
                details = details | {"operation": op, "leg": op, "budgetSeconds": wait}
            raise ForwardingSidecarError(message, code=code, details=details, cause=remote_cause(code))
        if (event.get("event") != "membership-result"
                or event.get("v") != FORWARD_PROTOCOL_VERSION or event.get("requestId") != request_id
                or not isinstance(event.get("data"), dict)
                or (op in LOCAL_ROSTER_OPS and not _local_roster_result(op, event['data']))
                or set(event) != {"v", "event", "requestId", "op", "data"}):
            raise ForwardingSidecarError("Invalid membership response.", code="BAD_REQUEST")
        return event["data"]
