"""Correlated v7 membership commands use operation-specific exchange budgets.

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
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from mobe.kernel import ipc_errors

from ..policy import FORWARD_PROTOCOL_VERSION, ForwardingSidecarError, membership_wait_seconds

OPERATIONS = frozenset({
    "membership-init", "roster-fetch", "member-announce", "member-revoke",
    "membership-status", "invite-create", "invite-redeem", "authority-repin", "org-admission-fetch",
    "tailnet-shutdown", "tailnet-forget",
})
CAPABILITIES = frozenset({"tailnet-membership-v1", "tailnet-control-v1", "unix-inbound-v1"})
DECISION_OPERATIONS = OPERATIONS | {"invite-decisions", "invite-withdraw"}
DECISION_CAPABILITIES = (CAPABILITIES - {"tailnet-control-v1"}) | {"tailnet-control-v2"}
CONTROL_FRAME_MAX_BYTES = 1 << 20
_ADMIT_DATA_KEYS = frozenset({"tailnetId", "spaceId", "inviteId", "owner", "deviceId", "peer"})
_ADMIT_REPLY_CODES = frozenset({
    "AUTHORITY_REQUIRED",
    "AUTHORITY_UNREACHABLE",
    "BAD_REQUEST",
    "INVITE_CONSUMED",
    "INVITE_EXPIRED",
    "INVITE_INVALID",
    "MEMBER_CONFLICT",
    "MEMBER_REVOKED",
    "MEMBERSHIP_LIMIT_EXCEEDED",
    "MEMBERSHIP_NOT_INITIALIZED",
    "NO_WRITE_AUTHORITY_REQUIRED",
    "NO_WRITE_INVITE_INVALID",
    "NO_WRITE_MEMBER_CONFLICT",
    "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED",
    "ORG_ACTION_NOT_AUTHORIZED",
})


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

    def set_admission_description_source(
        self, source: Callable[[str, str, str], dict[str, object] | None],
    ) -> None:
        self._admission_source = source

    def set_org_member_admitter(
        self, admitter: Callable[[str, str, str, str, str, str], str] | None,
    ) -> None:
        self._org_member_admitter = admitter

    def _send_org_member_admitted(self, request_id: str, code: str) -> None:
        response = {
            "v": FORWARD_PROTOCOL_VERSION,
            "op": "org-member-admitted",
            "requestId": request_id,
            "code": code,
        }
        try:
            with self._write_lock:
                self._send(response)
        except ForwardingSidecarError:
            pass

    def _reply_to_org_member_admit(self, raw: bytes) -> bool:
        if b'"org-member-admit"' not in raw or len(raw) > CONTROL_FRAME_MAX_BYTES:
            return False
        try:
            event = json.loads(raw, object_pairs_hook=unique_object)
        except (UnicodeDecodeError, ValueError):
            return False
        if not isinstance(event, dict) or event.get("event") != "org-member-admit":
            return False
        request_id, data = event.get("requestId"), event.get("data")
        if (
            type(event.get("v")) is not int
            or event["v"] != FORWARD_PROTOCOL_VERSION
            or not isinstance(request_id, str)
            or not request_id
            or len(request_id) > 128
        ):
            return True
        if (
            set(event) != {"v", "event", "requestId", "data"}
            or not isinstance(data, dict)
            or set(data) != _ADMIT_DATA_KEYS
            or any(
                not isinstance(value, str)
                or not value
                or value.strip() != value
                or len(value) > 1024
                for value in data.values()
            )
        ):
            self._send_org_member_admitted(request_id, "BAD_REQUEST")
            return True
        slots = getattr(self, "_member_admit_slots", None)
        if slots is None:
            slots = threading.BoundedSemaphore(16)
            self._member_admit_slots = slots
        if not slots.acquire(blocking=False):
            self._send_org_member_admitted(request_id, "MEMBERSHIP_LIMIT_EXCEEDED")
            return True

        admitter = getattr(self, "_org_member_admitter", None)

        def _run() -> None:
            code = "AUTHORITY_UNREACHABLE"
            try:
                if admitter is not None:
                    result = admitter(
                        data["tailnetId"],
                        data["spaceId"],
                        data["inviteId"],
                        data["owner"],
                        data["deviceId"],
                        data["peer"],
                    )
                    if result == "" or (isinstance(result, str) and result in _ADMIT_REPLY_CODES):
                        code = result
            except Exception:
                code = "AUTHORITY_UNREACHABLE"
            finally:
                try:
                    self._send_org_member_admitted(request_id, code)
                finally:
                    slots.release()

        worker = threading.Thread(
            target=_run,
            daemon=True,
            name="forward-sidecar-member-admit",
        )
        worker.start()
        return True

    def _reply_to_admission_read(self, raw: bytes) -> bool:
        if b'"org-admission-read"' not in raw or len(raw) > 1024 * 1024:
            return False
        try:
            event = json.loads(raw, object_pairs_hook=unique_object)
        except (UnicodeDecodeError, ValueError):
            return False
        if not isinstance(event, dict) or event.get("event") != "org-admission-read":
            return False
        request_id, data = event.get("requestId"), event.get("data")
        if (
            set(event) != {"v", "event", "requestId", "data"}
            or event["v"] != FORWARD_PROTOCOL_VERSION
            or not isinstance(request_id, str) or not request_id or len(request_id) > 128
            or not isinstance(data, dict) or set(data) != {"tailnetId", "spaceId", "requester"}
            or any(not isinstance(value, str) or not value or len(value) > 1024 for value in data.values())
        ):
            return True
        source = self._admission_source
        description = None
        if source is not None:
            try:
                description = source(data["tailnetId"], data["spaceId"], data["requester"])
            except Exception:
                description = None
        response = {"v": FORWARD_PROTOCOL_VERSION, "op": "org-admission-description",
                    "requestId": request_id, "description": description}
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
        if op not in OPERATIONS or not isinstance(params, Mapping):
            raise ForwardingSidecarError("Invalid membership command.", code="BAD_REQUEST")
        request_id = uuid.uuid4().hex
        request = {"v": FORWARD_PROTOCOL_VERSION, "op": op,
                   "requestId": request_id, "params": dict(params)}
        if len(json.dumps(request).encode()) > CONTROL_FRAME_MAX_BYTES:
            raise ForwardingSidecarError("Membership frame is too large.", code="MEMBERSHIP_LIMIT_EXCEEDED")
        wait = membership_wait_seconds(op, timeout)
        with self._write_lock:
            self._send(request)
        deadline = time.monotonic() + wait
        try:
            event = self._await_response(
                lambda candidate: candidate.get("requestId") == request_id,
                deadline=deadline,
            )
        except ForwardingSidecarError as error:
            if error.code == "FORWARD_PROTOCOL" and time.monotonic() >= deadline:
                raise ForwardingSidecarError(
                    f"Tailnet membership command {op} timed out after {wait:g}s.",
                    code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                    details={"operation": op, "leg": op, "budgetSeconds": wait},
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
            raise ForwardingSidecarError(message, code=code, details=details)
        if (event.get("event") != "membership-result"
                or not isinstance(event.get("data"), dict)
                or set(event) != {"v", "event", "requestId", "op", "data"}):
            raise ForwardingSidecarError("Invalid membership response.", code="BAD_REQUEST")
        return event["data"]
