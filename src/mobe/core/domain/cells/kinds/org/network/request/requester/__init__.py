# Decision record (S4 joined record, 2026-12-10):
# - A join can finish after the caller's transport deadline has passed. The
#   outgoing resume record is then rewritten as a joined record, keeping only
#   nonce, requestId, the public join result and the reply validity; the sealed
#   reply and the invite payload are dropped.
# - A query for the same local request id while the reply is still valid
#   returns that joined result as it is: no new mailbox request, so no
#   MEMBER_CONFLICT. After the reply validity ends the record is removed and a
#   query starts a new request, as with every other ended resume record.
# - Background join with a "joining" phase and rebuilding the pooled transport
#   client after a peer restart are separate follow-ups for after 0.5.6.
"""Resume an authenticated mailbox request and redeem its device-bound reply locally."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import secrets
import time
from typing import Any

from mobe.identity import MailboxClosedError, MailboxNotFound, MailboxRateLimited, decode_invite
from mobe.kernel import DaemonRequestError, fsync_directory, ipc_errors

from ..address import OrgAddress, decode_address, validate_nodekey
from ..store import _digest, _read_json, _root, _write_json, mailbox_space_lock


_REJECTIONS = frozenset({ipc_errors.ORG_REQUESTS_CLOSED, ipc_errors.REQUEST_EXPIRED, "MEMBER_CONFLICT", "MEMBER_UNKNOWN",
                         "MEMBER_REVOKED", "ORG_ACTION_NOT_AUTHORIZED", ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
                         ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED})
_PORT_ERRORS = {
    "NOT_LOGGED_IN": ipc_errors.IDENTITY_UNBOUND, "PRINCIPAL_MISMATCH": ipc_errors.IDENTITY_CONFLICT,
    "MAILBOX_UNAUTHORIZED": ipc_errors.IDENTITY_CONFLICT, ipc_errors.ORG_REQUESTS_CLOSED: ipc_errors.ORG_REQUESTS_CLOSED,
    "MAILBOX_BOX_EXPIRED": ipc_errors.REQUEST_EXPIRED, "MAILBOX_BOX_INVALID": ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
    "INVITE_EXPIRED": ipc_errors.REQUEST_EXPIRED, "INVITE_INVALID": ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
}


def _error(code: str, data: dict | None = None) -> DaemonRequestError:
    message = "sign in again to the mailbox deployment" if code == ipc_errors.IDENTITY_UNBOUND else "organization membership request could not complete"
    return DaemonRequestError(code, message, data)


def _delay(value: object) -> int:
    return value if type(value) is int and value > 0 else 5000


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)
    fsync_directory(path.parent)


@dataclass(slots=True)
class MailboxRequester:
    home: Path
    mailbox: Any
    principal: Callable[[], tuple[str, str, str, int]]
    derive_key: Callable[[str], str]
    open_reply: Callable[..., dict]
    join: Callable[[str], dict]

    def request(self, text: str) -> dict:
        try:
            address = decode_address(text)
        except ValueError:
            raise _error(ipc_errors.INVALID_ARGUMENT) from None
        try:
            identity = self.principal()
            if not all(identity):
                raise _error(ipc_errors.IDENTITY_UNBOUND)
            if address.issuer != identity[0]:
                raise _error(ipc_errors.IDENTITY_CONFLICT)
            key = validate_nodekey(self.derive_key(address.authority_server_public))
            local_id = _digest(address.issuer, identity[1], address.mailbox_id, address.org,
                               address.authority_server_public, key)
            path = _root(self.home) / "outgoing" / (local_id + ".json")
            with mailbox_space_lock(self.home, local_id):
                return self._resume(path, address, identity, key)
        except DaemonRequestError as error:
            if error.code.startswith("INVITE_"):
                raise _error(_PORT_ERRORS.get(error.code, ipc_errors.SERVICE_UNAVAILABLE)) from None
            raise
        except Exception as error:
            code = getattr(error, "code", None)
            if code == ipc_errors.RATE_LIMITED:
                raise _error(ipc_errors.RATE_LIMITED, {"retryAfterMs": _delay(getattr(error, "retry_after_ms", None))}) from None
            raise _error(_PORT_ERRORS.get(code, ipc_errors.SERVICE_UNAVAILABLE)) from None

    def _check_identity(self, expected: tuple) -> None:
        if self.principal() != expected:
            raise _error(ipc_errors.IDENTITY_CONFLICT)

    def _resume(self, path: Path, address: OrgAddress, identity: tuple, key: str) -> dict:
        state = _read_json(path)
        self._check_identity(identity)
        if state is not None and "joined" in state:
            if state.get("joinedUntilMs", 0) > time.time() * 1000:
                return state["joined"]
            _remove(path)
            state = None
        if state is None:
            state = {"nonce": secrets.token_urlsafe(16)}
            _write_json(path, state)
        if "requestId" not in state:
            receipt = self.mailbox.post_request(address.mailbox_id, device_public_key=key,
                                                nonce=state["nonce"], timeout=5.0)
            self._check_identity(identity)
            if receipt.mailbox_id != address.mailbox_id or not receipt.request_id:
                raise _error(ipc_errors.SERVICE_UNAVAILABLE)
            state["requestId"] = receipt.request_id
            _write_json(path, state)
        if "reply" not in state:
            now_ms = int(time.time() * 1000)
            remaining = state.get("nextPollAtMs", 0) - now_ms
            if remaining > 0:
                raise _error(ipc_errors.REQUEST_PENDING, {"requestId": state["requestId"], "retryAfterMs": remaining})
            interval = min(15000, max(5000, 2 * state.get("pollIntervalMs", 0)))
            state.update(nextPollAtMs=now_ms + interval, pollIntervalMs=interval)
            _write_json(path, state)
            try:
                view = self.mailbox.read_request(address.mailbox_id, state["requestId"], timeout=5.0)
            except (MailboxClosedError, MailboxNotFound) as error:
                self._check_identity(identity)
                _remove(path)
                if error.detail in {"request-not-found", "request-expired"}:
                    raise _error(ipc_errors.REQUEST_EXPIRED) from None
                raise _error(ipc_errors.ORG_REQUESTS_CLOSED) from None
            except MailboxRateLimited as error:
                delay = max(interval, _delay(error.retry_after_ms))
                state["nextPollAtMs"] = int(time.time() * 1000) + delay
                _write_json(path, state)
                raise _error(ipc_errors.RATE_LIMITED, {"retryAfterMs": delay}) from None
            self._check_identity(identity)
            if (view.mailbox_id, view.request_id) != (address.mailbox_id, state["requestId"]):
                raise _error(ipc_errors.SERVICE_UNAVAILABLE)
            if view.status == "expired" or (view.expires_at_ms is not None and view.expires_at_ms <= time.time() * 1000):
                _remove(path)
                raise _error(ipc_errors.REQUEST_EXPIRED)
            if view.status == "closed":
                _remove(path)
                raise _error(ipc_errors.ORG_REQUESTS_CLOSED)
            if view.status == "completed":
                _remove(path)
                raise _error(ipc_errors.REQUEST_EXPIRED)
            if view.status == "pending" and view.decision is None:
                raise _error(ipc_errors.REQUEST_PENDING, {"requestId": view.request_id, "retryAfterMs": interval})
            if view.status == "refused" and view.decision == "rejected":
                _remove(path)
                reason = (view.error_code or "").upper()
                if reason == ipc_errors.RATE_LIMITED:
                    raise _error(ipc_errors.RATE_LIMITED, {"retryAfterMs": _delay(view.retry_after_ms)})
                raise _error(reason if reason in _REJECTIONS else ipc_errors.SERVICE_UNAVAILABLE)
            if view.status != "replied" or view.decision != "approved" or not view.reply_ciphertext:
                raise _error(ipc_errors.SERVICE_UNAVAILABLE)
            state["reply"] = view.reply_ciphertext
            _write_json(path, state)
        self._check_identity(identity)
        try:
            opened = self.open_reply(authority_server_public=address.authority_server_public,
                                     binding={"requestId": state["requestId"], "mailboxId": address.mailbox_id,
                                              "org": address.org, "uid": identity[1]}, ciphertext=state["reply"], timeout=5.0)
            payload = opened["payload"]
            link = decode_invite(payload)
            if link.org != address.org or link.tailnet["authority"]["serverPublic"] != address.authority_server_public:
                raise _error(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
            expiry = opened["expiresAtMs"]
            inner_expiries = (link.tailnet["expiresAtMs"], int(datetime.fromisoformat(link.expires_at).timestamp() * 1000))
            if min(expiry, *inner_expiries) <= time.time() * 1000:
                raise _error(ipc_errors.REQUEST_EXPIRED)
            if max(inner_expiries) > expiry:
                raise _error(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
            self._check_identity(identity)
            result = self.join(payload)
        except Exception as error:
            if getattr(error, "code", None) in {"MAILBOX_BOX_EXPIRED", "INVITE_EXPIRED", ipc_errors.REQUEST_EXPIRED}:
                _remove(path)
                raise _error(ipc_errors.REQUEST_EXPIRED) from None
            raise
        _write_json(path, {"nonce": state["nonce"], "requestId": state["requestId"], "joined": result, "joinedUntilMs": expiry})
        return result
