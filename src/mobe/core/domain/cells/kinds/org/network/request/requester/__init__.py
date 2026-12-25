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
# - Time budget (2026-12-10, org.request time budget): every external step
#   (derive key, mailbox post, mailbox read, open reply) is given
#   min(its cap, what remains of the call) instead of a written-down 5 s.  The
#   call's total is the declared org.request deadline minus a margin; budget.py
#   holds the caps, the margin and the override rule.  The clock starts when the
#   request enters the daemon, which is why the budget is passed in; a caller
#   that passes none gives every step its cap, as the unit tests do.
# - Cause (same rulings): a step that runs out or is refused is answered as
#   SERVICE_UNAVAILABLE with {phase, reason}.  phase is the issuer request
#   that failed when the credential layer names one (discovery, token), else
#   the step that was running; reason is timeout or refused.  The same two
#   words are logged once as org.request.failed.  The log carries no token,
#   ciphertext, address or issuer, and the answer carries nothing else.
# - A rate limit, a closed or expired request and an ended login keep their own
#   codes: they are answers, not failures, and the caller acts on the code.
# - Earlier request (2026-12-23, invite replaces the earlier request): a
#   mailbox holds one open join request per device.  When a second invitation
#   is pasted before the first is finished, the service answers with the reply
#   of the first one.  A decrypted reply whose grant mark is well formed and
#   names another invitation is that case and nothing else: the mark decides,
#   what follows it is neither decoded nor checked, the approval is never
#   used, the saved request id is forgotten so that the next try posts a new
#   request, and the caller gets REQUEST_PENDING with earlierRequest and a
#   wait of a little over a minute.  A missing or malformed mark, or nothing
#   after it, stays INVITE_INVALID.  The daemon does not sleep through that
#   wait: it is longer than the internal wait, which handles up to 5 s.
# - Invitation selection and redemption use the same scope lock. A saved
#   attempt without a request ID can still be waiting for a post receipt or
#   for the earlier-request follow-up. A terminal outcome ends the attempt;
#   an earlier link selected again starts a fresh attempt unless it joined.
#   An unmarked attempt predating the scope counts as earlier. A marked
#   attempt absent from the scope may be a selection interrupted between writes.
# - Account proof (2026-12-25): a member admitted without an account sends the
#   same kind of request with another nonce, saved under its own local id. Its
#   reply never reaches ``join``: an authority that does not know the purpose
#   may answer with an ordinary credential, which is dropped. The reply is not
#   saved either; if it cannot be opened now, the next try posts a new request.
"""Resume an authenticated mailbox request and redeem its device-bound reply locally."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import secrets
import time
from typing import Any

from mobe.identity import (
    MailboxClosedError, MailboxError, MailboxNotFound, MailboxRateLimited, MailboxUnavailable, decode_invite,
)
from mobe.kernel import DaemonRequestError, fsync_directory, ipc_errors

from ...authorities import ACCOUNT_RECORDED
from ..address import ADDRESS_V2_SCHEME, OrgAddressV2, decode_operator_address_v2, validate_nodekey
from ..invitations import AccountInvitation, open_invitation
from ..ports import InvitationProof, login_busy_text
from ..store import _digest, _read_json, _root, _write_json, mailbox_space_lock
from .budget import (
    SIDECAR_TIMEOUT, CallBudget, call_budget_seconds, phase_data, step_allowance, step_caps,
)

__all__ = ["CallBudget", "MailboxRequester", "call_budget_seconds", "step_caps"]


_REJECTIONS = frozenset({ipc_errors.ORG_REQUESTS_CLOSED, ipc_errors.REQUEST_EXPIRED, "MEMBER_CONFLICT", "MEMBER_UNKNOWN",
                         "MEMBER_REVOKED", "ORG_ACTION_NOT_AUTHORIZED", ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
                         ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED})
_PORT_ERRORS = {
    "NOT_LOGGED_IN": ipc_errors.IDENTITY_UNBOUND, "PRINCIPAL_MISMATCH": ipc_errors.IDENTITY_CONFLICT,
    "MAILBOX_UNAUTHORIZED": ipc_errors.IDENTITY_CONFLICT, ipc_errors.ORG_REQUESTS_CLOSED: ipc_errors.ORG_REQUESTS_CLOSED,
    "MAILBOX_BOX_EXPIRED": ipc_errors.REQUEST_EXPIRED, "MAILBOX_BOX_INVALID": ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
    "INVITE_EXPIRED": ipc_errors.REQUEST_EXPIRED, "INVITE_INVALID": ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
}
_TIMEOUT_TOLERANCE_S = 0.05
_TIMEOUT_DETAILS = frozenset({"timeout", "identity-busy"})
EARLIER_REQUEST_RETRY_MS = 65_000
_GRANT_MARK = re.compile(r"([A-Za-z0-9_-]{22}):.", re.DOTALL)


def _error(code: str, data: dict | None = None, text: str | None = None) -> DaemonRequestError:
    messages = {
        ipc_errors.IDENTITY_UNBOUND: "sign in again to the mailbox deployment",
        ipc_errors.INVITE_SUPERSEDED: "已改用新的邀请链接",
        "INVITE_WITHDRAWN": "The invitation was withdrawn. Ask the organization owner for a new link.",
    }
    return DaemonRequestError(code, text or messages.get(code, "organization membership request could not complete"), data)


def _delay(value: object) -> int:
    return value if type(value) is int and value > 0 else 5000


def _earlier_request_mark(payload: object, proof: InvitationProof) -> bool:
    """Whether a reply without this invitation's grant prefix carries another invitation's.

    A grant mark is the version, a 22-character nonce and a colon.  Another
    version, no nonce, a malformed nonce or nothing after the mark is not the
    mark of another invitation; that reply stays INVITE_INVALID.
    """

    version = proof.grant_prefix[:len(proof.grant_prefix) - len(proof.nonce) - 1]
    if not isinstance(payload, str) or not payload.startswith(version):
        return False
    mark = _GRANT_MARK.match(payload.removeprefix(version))
    return mark is not None and mark[1] != proof.nonce


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)
    fsync_directory(path.parent)


def _ran_out(error: BaseException, spent: float, allowance: float) -> bool:
    """Whether a step ran out of time: it used its allowance, or the layer below said so.

    Neither signal alone is enough.  The credential layer reports a timed-out
    discovery as ``issuer-unreachable``, so only the elapsed time tells that
    one; a fake or a fast transport can time out long before the allowance.
    """

    timed_out = isinstance(error, TimeoutError) or (
        isinstance(error, MailboxError) and error.detail in _TIMEOUT_DETAILS
    )
    return spent >= allowance - _TIMEOUT_TOLERANCE_S or timed_out or getattr(error, "code", None) == SIDECAR_TIMEOUT


def _step_failure(step: str, error: BaseException, spent: float, allowance: float) -> DaemonRequestError:
    """The caller-visible cause of one failed external step: two closed words and nothing else.

    The credential layer names the issuer request that failed (discovery,
    token); its ``mailbox`` is the step that was running, so the caller sees
    whether the post or the read failed.
    """

    phase = getattr(error, "step", None)
    return _error(ipc_errors.SERVICE_UNAVAILABLE, phase_data(
        step if phase in (None, "mailbox") else phase, "timeout" if _ran_out(error, spent, allowance) else "refused",
    ), login_busy_text(error))


@dataclass(slots=True)
class MailboxRequester:
    home: Path
    mailbox: Any
    principal: Callable[[], tuple[str, str, str, int]]
    derive_key: Callable[..., str]
    open_reply: Callable[..., dict]
    join: Callable[[str], dict]
    budget: CallBudget | None = None
    log: Callable[..., None] | None = None
    replica_app: Any | None = None

    def _allowance(self, step: str) -> float:
        """Seconds this step may take now; a step with nothing left is reported as run out."""

        return step_allowance(step, self.budget)

    def _run(self, step: str, action: Callable[..., Any], *arguments: Any, **keywords: Any) -> Any:
        """Run one external step under its own allowance and report the step that failed.

        Every mailbox error except ``MailboxUnavailable`` is an answer the
        caller acts on by its code (ended login, changed identity, rate limit,
        closed or expired request), so it passes to the mapping in ``request``.
        An unavailable mailbox, a bare error from the sidecar adapter and any
        other failure are this step's failure and are logged once.
        """

        allowance = self._allowance(step)
        started = time.monotonic()
        try:
            return action(*arguments, **keywords, timeout=allowance)
        except DaemonRequestError as error:
            if error.data is not None:
                raise
            failure = _step_failure(step, error, time.monotonic() - started, allowance)
        except MailboxError as error:
            if not isinstance(error, MailboxUnavailable):
                self._report_timeout_that_ended_the_login(step, error, time.monotonic() - started, allowance)
                raise
            failure = _step_failure(step, error, time.monotonic() - started, allowance)
        except Exception as error:
            failure = _step_failure(step, error, time.monotonic() - started, allowance)
            failure.cause_code = getattr(error, "code", None)
        if self.log is not None:
            self.log("warn", "org", "org.request.failed", **failure.data)
        raise failure from None

    def _report_timeout_that_ended_the_login(self, step, error, spent, allowance) -> None:
        """Log a token request that ran out and left the login unusable.

        The caller is answered ``IDENTITY_UNBOUND``, which is the action it
        must take: the refresh token may have been rotated and is never
        replayed.  That answer has no data, so the cause is only logged here.
        """

        if self.log is None or not _ran_out(error, spent, allowance):
            return
        phase = getattr(error, "step", None)
        self.log("warn", "org", "org.request.failed",
                 **phase_data(step if phase in (None, "mailbox") else phase, "timeout"))

    def accept_invitation(self, text: str, *, wait: Callable[[float], bool] | None = None) -> dict:
        try:
            invitation = open_invitation(text)
        except ValueError:
            raise _error("INVITE_INVALID") from None
        if invitation.expires_at_ms <= time.time() * 1000:
            raise _error("INVITE_EXPIRED")
        return self._submit(invitation.address, invitation=invitation, wait=wait)

    def request(self, text: str) -> dict:
        try:
            address = decode_operator_address_v2(text)
        except ValueError:
            raise _error(ipc_errors.INVALID_ARGUMENT) from None
        return self._submit(address)

    def record_account(self, text: str) -> None:
        """Prove this member device's account to its authority; return once it is on record."""

        try:
            address = decode_operator_address_v2(text)
        except ValueError:
            raise _error(ipc_errors.INVALID_ARGUMENT) from None
        self._submit(address, account=True)

    def _submit(
        self, address: OrgAddressV2, *, invitation: AccountInvitation | None = None,
        wait: Callable[[float], bool] | None = None, account: bool = False,
    ) -> dict:
        try:
            identity = self.principal()
            if not all(identity):
                raise _error(ipc_errors.IDENTITY_UNBOUND)
            if address.issuer != identity[0]:
                raise _error(ipc_errors.IDENTITY_CONFLICT)
            key = validate_nodekey(self._run("derive-key", self.derive_key, address.authority_server_public))
            scope_id = _digest(ADDRESS_V2_SCHEME, address.issuer, identity[1], address.mailbox_id, address.org_id,
                               address.authority_server_public, key)
            local_id = _digest("invite-v4", scope_id, invitation.code) if invitation else scope_id
            if account:
                local_id = _digest("account-v1", scope_id)
            outgoing = _root(self.home) / "outgoing"
            path = outgoing / (local_id + ".json")
            lock_id = f"invitation-{scope_id}" if invitation else scope_id
            resume_id = None
            while True:
                try:
                    with mailbox_space_lock(self.home, lock_id):
                        if invitation:
                            self._select_invitation(outgoing / f"{lock_id}.scope", path, invitation, identity, key, resume_id)
                        return self._resume(path, address, identity, key, invitation, resume_id, account)
                except DaemonRequestError as pending:
                    if not invitation or not wait or pending.code != ipc_errors.REQUEST_PENDING:
                        raise
                    delay = pending.data["retryAfterMs"] / 1000
                    if delay > 5 or (self.budget and self.budget.allowance("mailbox-read") <= delay):
                        raise
                    resume_id = pending.data["requestId"]
                    if wait(delay):
                        raise
                    wait = None
        except DaemonRequestError as error:
            if invitation and error.code == ipc_errors.REQUEST_EXPIRED:
                raise _error("INVITE_EXPIRED") from None
            if not invitation and error.code.startswith("INVITE_"):
                raise _error(_PORT_ERRORS.get(error.code, ipc_errors.SERVICE_UNAVAILABLE)) from None
            raise
        except Exception as error:
            code = getattr(error, "code", None)
            if code == ipc_errors.RATE_LIMITED:
                raise _error(ipc_errors.RATE_LIMITED, {"retryAfterMs": _delay(getattr(error, "retry_after_ms", None))}) from None
            raise _error(_PORT_ERRORS.get(code, ipc_errors.SERVICE_UNAVAILABLE)) from None

    def _select_invitation(
        self, scope: Path, attempt: Path, invitation: AccountInvitation, identity: tuple,
        key: str, resume_id: str | None,
    ) -> None:
        self._check_identity(identity)
        now = int(time.time() * 1000)
        if invitation.expires_at_ms <= now:
            raise _error("INVITE_EXPIRED")
        saved = _read_json(scope) or {"current": attempt.stem, "seen": {}}
        current = saved["current"]
        seen = {link: expiry for link, expiry in saved["seen"].items() if expiry > now}
        old = _read_json(attempt) if current != attempt.stem else None
        if current != attempt.stem and (attempt.stem in seen or (old is not None and not old.get("scoped"))):
            seen[attempt.stem] = invitation.expires_at_ms
            active = _read_json(attempt.with_name(f"{current}.json"))
            if resume_id or (active is not None and (current in seen or "joined" in active)):
                if seen != saved["seen"]:
                    _write_json(scope, {**saved, "seen": seen})
                raise _error(ipc_errors.INVITE_SUPERSEDED)
            if old is not None and "joined" not in old:
                _remove(attempt)
        if not attempt.exists() and resume_id is None:
            nonce = invitation.nonce(identity[1], identity[2], key)
            _write_json(attempt, {"nonce": nonce, "scoped": True})
        seen[attempt.stem] = invitation.expires_at_ms
        selected = {"current": attempt.stem, "seen": seen}
        if selected != saved:
            _write_json(scope, selected)

    def _check_identity(self, expected: tuple) -> None:
        if self.principal() != expected:
            raise _error(ipc_errors.IDENTITY_CONFLICT)

    def _resume(
        self, path: Path, address: OrgAddressV2, identity: tuple, key: str,
        invitation: AccountInvitation | None = None, resume_id: str | None = None, account: bool = False,
    ) -> dict:
        state = _read_json(path)
        self._check_identity(identity)
        if invitation and invitation.expires_at_ms <= time.time() * 1000:
            raise _error("INVITE_EXPIRED")
        if resume_id and (not state or state.get("requestId") != resume_id):
            raise _error("INVITE_INVALID")
        if state is not None and "joined" in state:
            if invitation:
                raise _error("INVITE_CONSUMED")
            if state.get("joinedUntilMs", 0) > time.time() * 1000:
                return state["joined"]
            _remove(path)
            state = None
        if state is None:
            nonce = invitation.nonce(identity[1], identity[2], key) if invitation else secrets.token_urlsafe(16)
            if account:
                from ...authorities.sync import nonce as replica_nonce

                nonce = replica_nonce("account", address.org_id, key)
            elif self.replica_app is not None and not invitation:
                from ...authorities.sync import has_replica, nonce as replica_nonce

                if has_replica(self.replica_app, address.org_id):
                    nonce = replica_nonce("offer", address.org_id, key)
            state = {"nonce": nonce}
            _write_json(path, state)
        if "requestId" not in state:
            try:
                receipt = self._run("mailbox-post", self.mailbox.post_request, address.mailbox_id,
                                    device_public_key=key, nonce=state["nonce"])
            except MailboxClosedError:
                if invitation:
                    _remove(path)
                raise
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
                view = self._run("mailbox-read", self.mailbox.read_request, address.mailbox_id,
                                 state["requestId"])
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
                if reason == "INVITE_WITHDRAWN":
                    raise _error(reason if invitation else ipc_errors.REQUEST_EXPIRED)
                if invitation and reason in {"INVITE_EXPIRED", "INVITE_INVALID", "INVITE_CONSUMED"}:
                    raise _error(reason)
                raise _error(reason if reason in _REJECTIONS else ipc_errors.SERVICE_UNAVAILABLE)
            if view.status != "replied" or view.decision != "approved" or not view.reply_ciphertext:
                raise _error(ipc_errors.SERVICE_UNAVAILABLE)
            state["reply"] = view.reply_ciphertext
            if account:
                _remove(path)
            else:
                _write_json(path, state)
        self._check_identity(identity)
        try:
            opened = self._run("open-reply", self.open_reply,
                               authority_server_public=address.authority_server_public,
                               binding={"requestId": state["requestId"], "mailboxId": address.mailbox_id,
                                        "org": address.org_id, "uid": identity[1]},
                               ciphertext=state["reply"])
            payload = opened["payload"]
            if account:
                self._check_identity(identity)
                if payload != ACCOUNT_RECORDED:
                    raise _error(ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED)
                return {}
            if self.replica_app is not None and not invitation and isinstance(payload, str):
                from ...authorities.sync import PREFIX, nonce as replica_nonce, supply

                if payload.startswith(PREFIX):
                    if state["nonce"] != replica_nonce("offer", address.org_id, key):
                        raise _error(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
                    self._check_identity(identity)
                    if opened["expiresAtMs"] <= time.time() * 1000:
                        _remove(path)
                        raise _error(ipc_errors.REQUEST_EXPIRED)
                    result = supply(self.replica_app, address, json.loads(payload.removeprefix(PREFIX)))
                    _remove(path)
                    return result
            if invitation:
                proof = InvitationProof(invitation.nonce(identity[1], identity[2], key), invitation.expires_at_ms)
                if not isinstance(payload, str):
                    _remove(path)
                    raise _error("INVITE_INVALID")
                if _earlier_request_mark(payload, proof):
                    self._check_identity(identity)
                    request_id = state["requestId"]
                    _write_json(path, {"nonce": state["nonce"]})
                    raise _error(ipc_errors.REQUEST_PENDING, {
                        "requestId": request_id, "retryAfterMs": EARLIER_REQUEST_RETRY_MS, "earlierRequest": True,
                    })
                if not payload.startswith(proof.grant_prefix):
                    _remove(path)
                    raise _error("INVITE_INVALID")
                payload = payload.removeprefix(proof.grant_prefix)
            link = decode_invite(payload)
            if link.space_id != address.org_id or link.tailnet["authority"]["serverPublic"] != address.authority_server_public:
                raise _error(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
            expiry = opened["expiresAtMs"]
            inner_expiries = (link.tailnet["expiresAtMs"], int(datetime.fromisoformat(link.expires_at).timestamp() * 1000))
            if min(expiry, *inner_expiries) <= time.time() * 1000:
                raise _error(ipc_errors.REQUEST_EXPIRED)
            if invitation and expiry > invitation.expires_at_ms:
                raise _error("INVITE_INVALID")
            if max(inner_expiries) > expiry:
                raise _error(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
            self._check_identity(identity)
            result = self.join(payload)
        except DaemonRequestError as error:
            if error.code == "INVITE_WITHDRAWN" or (
                invitation and error.code in {"INVITE_EXPIRED", ipc_errors.REQUEST_EXPIRED}
            ) or (not invitation and not account and (
                error.code == ipc_errors.REQUEST_EXPIRED
                or getattr(error, "cause_code", None) == "MAILBOX_BOX_EXPIRED"
            )):
                _remove(path)
                if not invitation and error.code in {"INVITE_WITHDRAWN", ipc_errors.SERVICE_UNAVAILABLE}:
                    raise _error(ipc_errors.REQUEST_EXPIRED) from error
            raise
        except Exception as error:
            if getattr(error, "code", None) in {"MAILBOX_BOX_EXPIRED", "INVITE_EXPIRED", ipc_errors.REQUEST_EXPIRED}:
                _remove(path)
                raise _error(ipc_errors.REQUEST_EXPIRED) from None
            raise
        _write_json(path, {"nonce": state["nonce"], "requestId": state["requestId"], "joined": result, "joinedUntilMs": expiry})
        return result
