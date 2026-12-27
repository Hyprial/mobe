# Decision record (P2 BetterAuth mailbox processor & worker, v1.1, 2026-12-09):
# - All network I/O runs strictly outside any ``OrgCellActor`` turn.
# - JWT validation follows HTTP contract v1.1 §8:
#   ``iss``, ``requestId``, ``mailboxId``, ``sub``, ``preferred_username``,
#   ``devicePublicKey``, ``iat``, ``exp``; ``org`` and authority context come
#   from local mailbox binding, never from BetterAuth or JWT claims.  Missing
#   ``sub`` or ``preferred_username`` is rejected; ``preferred_username`` is
#   treated as an opaque non-empty string verbatim for P1 membership owner /
#   precheck, while ``sub`` is used for durable records and sealed binding.
# - ``network_isolated`` disables worker startup and outbound polling completely;
#   non-authority replicas never poll even when ``acceptRequests`` replicates.
# - Discover locally owned organizations even without a mailbox. Idle scans read
#   local state every 75 seconds so they can pick up a replicated policy change.
# - Shutdown and logout invalidate queued and in-flight calls immediately via
#   ``cancel_event`` and account-generation checks.
# - The switch and an existing seat are checked again immediately before every
#   approval is sent, and so is the expiry of its credential; an expired one is
#   issued again (2026-12-24, ``invitations/delivery.py``).
# - Missing ``ports.precheck`` always fails closed (deferred, zero issuance).
# - BetterAuth v1.1 enforces uniqueness over live (pending+replied) requests
#   and ends delivered replies in ``completed``.  Authority keeps only
#   single-requestId crash-recovery (no cross-requestId active-grant dedup).
# - Freshly-minted 5-minute proof JWT expiry or >30s skew defers for a fresh
#   poll instead of permanently refusing a live 24h pending request.
# - Reply 409/410 terminal handling matches explicit ``request_not_pending``,
#   ``request_expired``, or ``mailbox_closed`` codes only (other 409s defer).
# - Close-vs-issue races are closed by re-checking private mailbox ``state ==
#   "active"`` under ``mailbox_space_lock`` both before issuing and before
#   replying.
# - Worker observes account generation (owner, uid, issuer, login generation):
#   any change cancels the in-flight pass immediately; same-account relogin
#   recovers cleanly under the new login generation while logout or principal
#   mismatch halts polling until re-started.
# - Tailnet slice 2 verified device binding (2026-12-12): re-uses existing
#   signed JWT identity and derived key (``sub``, ``preferred_username``,
#   non-zero ``devicePublicKey``), cross-checks raw list-item fields, enforces
#   durable retry-state binding across ``issuing``/``issued`` records, and
#   refuses missing/drifted bindings without ever downgrading to bearer.
"""Authority-side BetterAuth mailbox processor, worker, and daemon lifecycle hooks."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
import time
from typing import Any

from mobe.identity import normalize_issuer, org_from_space_name
from mobe.kernel import ipc_errors

from ..authorities.polling import PollHistory
from ..lifecycle.registry import registry_lifecycle
from .address import validate_issuer, validate_mailbox_id
from .invitations import resolve_proof
from .invitations.polling import PollTarget, has_active_invitations, poll_targets
from .invitations.upkeep import (
    credential_is_refused, forget_closed_mailbox, mailbox_backfill, mailbox_is_gone, mailbox_upkeep,
    maintain_public_address, owner_matches, release_replaced,
)
from .invitations.delivery import DEFER, account_answer, delivery_refusal, expires_too_soon, renewed_attempt
from .policy import read_accept_requests
from .scheduling import DEFAULT_GAP_SECONDS, MailboxKey, MailboxWork
from .scheduling.loop import run_worker, same_account_relogin
from .scheduling.targets import scheduled_mailboxes
from .ports import (
    InvitationProof,
    MailboxRequestInvalid,
    MailboxRequestItem,
    MailboxVerifierUnavailable,
    RequestMailboxPorts,
    _has_valid_device_binding,
    _normalize_refuse_reason,
    _terminal_reply_code,
    _valid_trimmed,
    _validate_verified,
)
from .store import (
    MailboxStoreError,
    REPLY_BINDING_VERSION,
    check_24h_quota,
    deterministic_operation_id,
    mailbox_space_lock,
    read_issuance_state,
    read_request_record,
    record_24h_approval,
    write_request_record,
)

_APP_WORKER_LOCK = threading.Lock()
_STALE_PROOF_CODES = frozenset({"request_expired", "proof_expired", "proof_stale"})
_TERMINAL_ISSUER_CODES = frozenset({
    "OPERATION_CONFLICT",
    "INVITE_INVALID",
    "INVITE_WITHDRAWN",
    "MEMBER_CONFLICT",
    "MEMBER_REVOKED",
    ipc_errors.ORG_REQUESTS_CLOSED,
    ipc_errors.REQUEST_EXPIRED,
})


def _now_ms(override: int | None) -> int:
    return int(time.time() * 1000) if override is None else override


def _is_authenticated_generation(gen: object | None) -> bool:
    if gen is None:
        return False
    if isinstance(gen, tuple) and len(gen) == 4:
        owner, uid, issuer, login_gen = gen
        return bool(owner) and bool(uid) and bool(issuer) and login_gen is not None
    return bool(gen)


def _is_cancelled(
    cancel_event: threading.Event | None,
    expected_generation: object | None,
    generation_reader: Callable[[], object | None] | None,
) -> bool:
    if cancel_event is not None and cancel_event.is_set():
        return True
    if generation_reader is not None:
        current = generation_reader()
        if not _is_authenticated_generation(current):
            return True
        if expected_generation is not None and current != expected_generation:
            return True
    return False


def _send_and_mark_replied(
    home: Path,
    ports: RequestMailboxPorts,
    *,
    space_id: str,
    target: PollTarget,
    record: dict[str, Any],
    now_ms: int,
    clock: Callable[[], int],
    expected_generation: object | None = None,
    generation_reader: Callable[[], object | None] | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    if _is_cancelled(cancel_event, expected_generation, generation_reader):
        return False
    with mailbox_space_lock(home, space_id):
        if not target.active(home, space_id, now_ms):
            return False
    decision = "approve" if record["decision"] in {"approve", "approved"} else "refuse"
    reason = _normalize_refuse_reason(record["errorCode"]) if record.get("errorCode") else None
    if decision == "approve" and expires_too_soon(record.get("grantExpiresAtMs"), clock()):
        return False
    try:
        ports.mailbox.reply_request(
            target.mailbox_id,
            record["requestId"],
            decision=decision,
            reply_ciphertext=record.get("replyCiphertext") if decision == "approve" else None,
            error_code=reason if decision == "refuse" else None,
        )
    except Exception as error:  # noqa: BLE001
        terminal = _terminal_reply_code(error)
        if terminal is None:
            return False
        with mailbox_space_lock(home, space_id):
            write_request_record(
                home,
                {**record, "state": "replied", "terminalCode": terminal, "updatedAtMs": now_ms},
            )
        return terminal == "request_not_pending"
    with mailbox_space_lock(home, space_id):
        write_request_record(home, {**record, "state": "replied", "updatedAtMs": now_ms})
    return True


def _request_record(
    *, space_id: str, mailbox_id: str, request_id: str, state: str, decision: str, now_ms: int,
    operation_id: str = "", sub: str = "", preferred_username: str = "", device_public_key: str = "",
    reply_ciphertext: str | None = None, grant_expires_at_ms: int | None = None,
    error_code: str | None = None, retry_after_ms: int | None = None,
    existing_member: bool = False, attempt: int = 0,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "spaceId": space_id, "mailboxId": mailbox_id, "requestId": request_id,
        "replyBindingVersion": REPLY_BINDING_VERSION,
        "operationId": operation_id, "sub": sub, "preferredUsername": preferred_username,
        "devicePublicKey": device_public_key, "state": state, "decision": decision,
        "replyCiphertext": reply_ciphertext, "grantExpiresAtMs": grant_expires_at_ms,
        "errorCode": error_code, "retryAfterMs": retry_after_ms,
        "createdAtMs": now_ms, "updatedAtMs": now_ms,
    }
    if existing_member:
        record["existingMember"] = True
    if attempt:
        record["attempt"] = attempt
    return record


def _process_one_item(
    *, home: Path, fs: Any, org: str, space_id: str, tailnet_id: str, target: PollTarget,
    item: MailboxRequestItem, ports: RequestMailboxPorts, now_ms: int, clock: Callable[[], int],
    expected_generation: object | None, generation_reader: Callable[[], object | None] | None,
    cancel_event: threading.Event | None, log: Callable[..., None],
) -> str:
    issuer, mailbox_id = target.issuer, target.mailbox_id

    def cancelled() -> bool:
        return _is_cancelled(cancel_event, expected_generation, generation_reader)

    def send_reply(record: dict[str, Any]) -> bool:
        return _send_and_mark_replied(
            home, ports, space_id=space_id, target=target, record=record,
            now_ms=now_ms, clock=clock, expected_generation=expected_generation,
            generation_reader=generation_reader, cancel_event=cancel_event,
        )

    def held_back(record: dict[str, Any]) -> str | None:
        refusal = delivery_refusal(
            record, home=home, fs=fs, space_id=space_id, tailnet_id=tailnet_id,
            invitation_only=target.invitation_only, ports=ports, log=log,
        )
        if refusal is None or refusal == DEFER:
            return refusal
        return reject(
            refusal, sub=str(record.get("sub", "")),
            preferred_username=str(record.get("preferredUsername", "")),
            device_public_key=str(record.get("devicePublicKey", "")),
        )

    def send_checked(record: dict[str, Any]) -> str:
        if outcome := held_back(record):
            return outcome
        if not send_reply(record):
            return "deferred"
        return "approved" if record["decision"] in {"approve", "approved"} else "rejected"

    def reject(
        error_code: str, *, sub: str = "", preferred_username: str = "", device_public_key: str = "",
    ) -> str:
        if cancelled():
            return "deferred"
        with mailbox_space_lock(home, space_id):
            if not target.active(home, space_id, now_ms):
                return "deferred"
            record = write_request_record(
                home,
                _request_record(
                    space_id=space_id, mailbox_id=mailbox_id, request_id=item.request_id,
                    state="rejected", decision="refuse", now_ms=now_ms, sub=sub,
                    preferred_username=preferred_username, device_public_key=device_public_key,
                    error_code=_normalize_refuse_reason(error_code),
                ),
            )
        send_reply(record)
        return "rejected"

    if not _valid_trimmed(item.request_id, 128):
        return "deferred"
    if item.status != "pending":
        return "skipped"
    if item.expires_at_ms is not None and (
        type(item.expires_at_ms) is not int or item.expires_at_ms <= now_ms
    ):
        return "skipped"
    if cancelled():
        return "deferred"
    with mailbox_space_lock(home, space_id):
        if not target.active(home, space_id, now_ms):
            return "deferred"
        existing = read_request_record(home, space_id, mailbox_id, item.request_id)
        renewal = None if existing is None else renewed_attempt(home, space_id, existing, now_ms)
    if existing is not None:
        if existing["state"] == "replied":
            return "skipped"
        if existing["state"] in {"issuing", "issued"} and existing.get("replyBindingVersion") != REPLY_BINDING_VERSION:
            return reject(ipc_errors.REQUEST_EXPIRED)
        if existing["state"] == "issued" and not _has_valid_device_binding(existing):
            return reject(ipc_errors.INVALID_REQUEST)
        if existing["state"] in {"issued", "rejected"} and renewal is None:
            return send_checked(existing)
        if renewal is not None and (outcome := held_back(existing)):
            return outcome
    if not isinstance(item.request_jwt, str) or not item.request_jwt.strip():
        return "deferred"

    try:
        item_mailbox = validate_mailbox_id(item.mailbox_id)
    except ValueError:
        return reject(ipc_errors.INVALID_REQUEST)
    if item_mailbox != mailbox_id:
        return reject(ipc_errors.INVALID_REQUEST)

    if cancelled():
        return "deferred"
    try:
        verified = ports.verifier.verify_request(
            item,
            expected_issuer=issuer,
            expected_mailbox_id=mailbox_id,
            now_ms=now_ms,
        )
    except MailboxVerifierUnavailable as error:
        log("warn", "org", "org.request.verifier_unavailable", org=org, reason=error.label)
        return "deferred"
    except MailboxRequestInvalid as error:
        if _normalize_refuse_reason(error.code) in _STALE_PROOF_CODES:
            log("warn", "org", "org.request.proof_stale", org=org, spaceId=space_id)
            return "deferred"
        return reject(error.code)
    except Exception:  # noqa: BLE001
        return "deferred"

    if cancelled():
        return "deferred"
    bad_code, is_stale_proof = _validate_verified(
        verified,
        item=item,
        expected_issuer=issuer,
        expected_mailbox_id=mailbox_id,
        now_ms=now_ms,
        clock_skew_ms=ports.clock_skew_ms,
    )
    if bad_code is not None:
        if is_stale_proof:
            log("warn", "org", "org.request.proof_stale", org=org, spaceId=space_id)
            return "deferred"
        return reject(bad_code)

    from ..authorities.sync import nonce as replica_nonce

    if verified.nonce in (
        replica_nonce("offer", space_id, verified.device_public_key),
        replica_nonce("owner", space_id, verified.device_public_key),
    ):
        return reject(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED)
    if not target.invitation_only and verified.nonce == replica_nonce("account", space_id, verified.device_public_key):
        code, ciphertext = account_answer(ports, space_id, tailnet_id, mailbox_id, verified)
        fields = {"sub": verified.sub, "preferred_username": verified.preferred_username, "device_public_key": verified.device_public_key}
        if code or cancelled():
            return reject(code, **fields) if code and code != "AUTHORITY_UNREACHABLE" else "deferred"
        return "approved" if send_reply(_request_record(
            space_id=space_id, mailbox_id=mailbox_id, request_id=item.request_id, state="issued", decision="approve",
            now_ms=now_ms, reply_ciphertext=ciphertext, grant_expires_at_ms=verified.exp_ms, existing_member=True, **fields,
        )) else "deferred"
    invitation = None
    if target.invitation_only:
        if not item.nonce or item.nonce != verified.nonce:
            return reject("INVITE_INVALID")
        with mailbox_space_lock(home, space_id):
            proof = resolve_proof(home, space_id, tailnet_id, verified, now_ms=now_ms, reserve=False)
        if isinstance(proof, str):
            return reject(proof)
        if expires_too_soon(proof, clock()):
            return reject("INVITE_EXPIRED")
        invitation = InvitationProof(item.nonce, proof)

    with mailbox_space_lock(home, space_id):
        if not target.active(home, space_id, now_ms):
            return "deferred"
        existing = read_request_record(home, space_id, mailbox_id, item.request_id)
        renewal = None if existing is None else renewed_attempt(home, space_id, existing, now_ms)
    resuming = existing is not None and existing["state"] == "issuing" and renewal is None
    attempt = int(existing.get("attempt", 0)) if resuming else renewal or 0
    operation_id = (
        str(existing["operationId"]) if resuming
        else deterministic_operation_id(space_id, mailbox_id, item.request_id, attempt)
    )
    if existing is not None and (resuming or renewal is not None) and (
        existing.get("sub") != verified.sub
        or existing.get("preferredUsername") != verified.preferred_username
        or existing.get("devicePublicKey") != verified.device_public_key
    ):
        return reject(
            "operation_conflict", sub=verified.sub, preferred_username=verified.preferred_username,
            device_public_key=verified.device_public_key,
        )

    if ports.precheck is None:
        log("warn", "org", "org.request.precheck_unconfigured", org=org, spaceId=space_id)
        return "deferred"

    existing_member = resuming and existing.get("existingMember") is True
    if not resuming:
        if cancelled():
            return "deferred"
        try:
            precheck_code = ports.precheck.precheck_admission(
                org=org,
                space_id=space_id,
                tailnet_id=tailnet_id,
                owner=verified.preferred_username,
                verified_sub=verified.sub,
            )
        except Exception:  # noqa: BLE001
            log("warn", "org", "org.request.precheck_failed", org=org, spaceId=space_id)
            return "deferred"
        if cancelled():
            return "deferred"
        if precheck_code == "AUTHORITY_UNREACHABLE":
            log("warn", "org", "org.request.precheck_unreachable", org=org, spaceId=space_id)
            return "deferred"
        if precheck_code:
            return reject(
                precheck_code,
                sub=verified.sub,
                preferred_username=verified.preferred_username,
                device_public_key=verified.device_public_key,
            )

        seat = None
        if ports.seat_version is not None:
            try:
                seat_code, seat = ports.seat_version(
                    space_id=space_id,
                    tailnet_id=tailnet_id,
                    owner=verified.preferred_username,
                    verified_sub=verified.sub,
                )
            except Exception:  # noqa: BLE001
                log("warn", "org", "org.request.seat_check_failed", org=org, spaceId=space_id)
                return "deferred"
            if cancelled():
                return "deferred"
            if seat_code == "AUTHORITY_UNREACHABLE":
                log("warn", "org", "org.request.seat_check_unreachable", org=org, spaceId=space_id)
                return "deferred"
            if seat_code:
                return reject(
                    seat_code,
                    sub=verified.sub,
                    preferred_username=verified.preferred_username,
                    device_public_key=verified.device_public_key,
                )
        existing_member = seat is not None
        if not target.invitation_only and not existing_member and not read_accept_requests(fs, space_id):
            return reject(
                ipc_errors.ORG_REQUESTS_CLOSED,
                sub=verified.sub,
                preferred_username=verified.preferred_username,
                device_public_key=verified.device_public_key,
            )

        with mailbox_space_lock(home, space_id):
            if not target.active(home, space_id, now_ms):
                return "deferred"
            if existing_member:
                allowed, retry_after_ms = True, None
            else:
                allowed, retry_after_ms = check_24h_quota(
                    home, space_id, now_ms=now_ms, limit=ports.max_approvals_per_24h, request_id=item.request_id
                )
            refusal = None
            if allowed and target.invitation_only:
                deadline = resolve_proof(home, space_id, tailnet_id, verified, now_ms=now_ms, reserve=True)
                if isinstance(deadline, str):
                    refusal = deadline
            if not allowed or refusal:
                quota_rec = write_request_record(
                    home,
                    _request_record(
                        space_id=space_id, mailbox_id=mailbox_id, request_id=item.request_id,
                        state="rejected", decision="refuse", now_ms=now_ms, sub=verified.sub,
                        preferred_username=verified.preferred_username,
                        device_public_key=verified.device_public_key,
                        error_code=_normalize_refuse_reason(refusal) if refusal else "rate_limited", retry_after_ms=retry_after_ms,
                    ),
                )
            else:
                quota_rec = None
                write_request_record(
                    home,
                    _request_record(
                        space_id=space_id, mailbox_id=mailbox_id, request_id=item.request_id,
                        state="issuing", decision="approve", now_ms=now_ms,
                        operation_id=operation_id, sub=verified.sub,
                        preferred_username=verified.preferred_username,
                        device_public_key=verified.device_public_key,
                        existing_member=existing_member, attempt=attempt,
                    ),
                )
        if quota_rec is not None:
            send_reply(quota_rec)
            if not allowed:
                log("info", "org", "org.request.rate_limited", org=org, spaceId=space_id, retryAfterMs=retry_after_ms)
            return "rejected"

    if cancelled():
        return "deferred"
    try:
        issue_kwargs: dict[str, Any] = {}
        if invitation:
            issue_kwargs["invitation"] = invitation
        elif not target.invitation_only and existing_member:
            issue_kwargs["existing_member"] = True
        issued = ports.issuer.issue_and_encrypt(
            operation_id=operation_id,
            org=org,
            space_id=space_id,
            tailnet_id=tailnet_id,
            mailbox_id=mailbox_id,
            verified_sub=verified.sub,
            preferred_username=verified.preferred_username,
            device_public_key=verified.device_public_key,
            request_id=item.request_id,
            **issue_kwargs,
        )
    except Exception as error:  # noqa: BLE001
        err_code = getattr(error, "code", None)
        if isinstance(err_code, str) and err_code in _TERMINAL_ISSUER_CODES:
            return reject(
                err_code, sub=verified.sub, preferred_username=verified.preferred_username,
                device_public_key=verified.device_public_key,
            )
        log("warn", "org", "org.request.issue_deferred", org=org, spaceId=space_id)
        return "deferred"

    with mailbox_space_lock(home, space_id):
        still_active = target.active(home, space_id, now_ms)
        issuance = read_issuance_state(home, space_id, operation_id)
        is_seat_issuance = issuance is not None and issuance.get("seatVersion") is not None
        issued_record = write_request_record(
            home,
            _request_record(
                space_id=space_id, mailbox_id=mailbox_id, request_id=item.request_id,
                state="issued", decision="approve", now_ms=now_ms,
                operation_id=operation_id, sub=verified.sub,
                preferred_username=verified.preferred_username,
                device_public_key=verified.device_public_key,
                reply_ciphertext=issued.reply_ciphertext,
                grant_expires_at_ms=issued.expires_at_ms,
                existing_member=existing_member or is_seat_issuance, attempt=attempt,
            ),
        )
        if not still_active:
            return "deferred"
        if not (is_seat_issuance or existing_member):
            record_24h_approval(home, space_id, request_id=item.request_id, now_ms=now_ms)

    outcome = send_checked(issued_record)
    if outcome == "approved":
        log("info", "org", "org.request.approved", org=org, spaceId=space_id)
    return outcome


def process_org_mailbox_once(
    *,
    home: Path,
    fs: Any,
    org: str,
    space_id: str,
    tailnet_id: str,
    ports: RequestMailboxPorts,
    now_ms: int | None = None,
    account_generation: Callable[[], object | None] | None = None,
    cancel_event: threading.Event | None = None,
    logger: Callable[..., None] | None = None,
    polls: PollHistory | None = None,
    mailbox: MailboxKey | None = None,
) -> dict[str, Any]:
    """Run one non-actor poll pass.

    ``closed_mailbox`` names a public mailbox to replace: the issuer closed it or
    refuses its credential. ``emptied_mailboxes`` maps each replaced one this
    pass found nothing left to do in to the time its listing began. ``now_ms`` fixes the clock for the whole pass.
    """

    log = logger or (lambda *_a, **_k: None)
    counts: dict[str, Any] = {"approved": 0, "rejected": 0, "deferred": 0, "skipped": 0}
    ts_ms = _now_ms(now_ms)
    gen_reader = account_generation or ports.account_generation
    expected_gen = gen_reader() if gen_reader is not None else None
    if _is_cancelled(cancel_event, expected_gen, gen_reader):
        return counts
    deployed = ports.deployed_issuer() if ports.deployed_issuer is not None else None
    try:
        expected_issuer = validate_issuer(deployed)
    except ValueError:
        return counts
    for target in poll_targets(home, fs, space_id, ts_ms, ports):
        operation = "invitation" if target.invitation_only else "mailbox"
        if mailbox is not None and mailbox != MailboxKey(space_id, target.mailbox_id, operation):
            continue
        if target.issuer != expected_issuer or _is_cancelled(cancel_event, expected_gen, gen_reader):
            continue
        try:
            if target.replaced and not ports.mailbox.holds_mailbox(target.mailbox_id):
                continue

            def read(target=target):
                return ports.mailbox.list_requests(target.mailbox_id, cursor=target.cursor)

            listed_at = _now_ms(None)
            page = read() if polls is None else polls.mailbox_query(operation, read)
        except Exception as error:
            if mailbox_is_gone(error) and (target.invitation_only or target.replaced):
                try:
                    forget_closed_mailbox(home, ports, space_id, target.mailbox_id)
                    continue
                except Exception:  # noqa: BLE001
                    pass
            elif not target.invitation_only and (mailbox_is_gone(error) or credential_is_refused(error)):
                if target.replaced:
                    counts.setdefault("emptied_mailboxes", {})[target.mailbox_id] = listed_at
                else:
                    counts["closed_mailbox"] = target.mailbox_id
            if polls is None:
                log("warn", "org", "org.request.list_failed")
            counts["list_failed"] = 1
            continue
        if polls is not None:
            polls.note_requests(item.created_at_ms for item in page.items if item.status == "pending")
        deferred, emptied = False, target.replaced and target.cursor is None and page.next_cursor is None
        for item in page.items:
            if _is_cancelled(cancel_event, expected_gen, gen_reader):
                break
            outcome = _process_one_item(
                home=home, fs=fs, org=org, space_id=space_id, tailnet_id=tailnet_id, target=target, item=item,
                ports=ports, now_ms=_now_ms(now_ms), clock=lambda: _now_ms(now_ms), expected_generation=expected_gen, generation_reader=gen_reader,
                cancel_event=cancel_event, log=log,
            )
            counts[outcome] += 1
            deferred |= outcome == "deferred"
            emptied &= outcome == "skipped"
        if emptied and not _is_cancelled(cancel_event, expected_gen, gen_reader):
            counts.setdefault("emptied_mailboxes", {})[target.mailbox_id] = listed_at
        if page.next_cursor != target.cursor and not deferred and not _is_cancelled(cancel_event, expected_gen, gen_reader):
            try:
                target.advance(home, org, space_id, page.next_cursor, ts_ms)
            except MailboxStoreError:
                pass
    return counts


class OrgRequestMailboxWorker:
    """Bounded background poll worker strictly outside OrgCellActor turns."""

    def __init__(
        self,
        *,
        poll_org: Callable[[str], bool | None] | None = None,
        poll_interval_seconds: float = 5.0,
        poll_mailbox: Callable[[MailboxKey], bool | None] | None = None,
        list_mailboxes: Callable[[str], list[MailboxWork]] | None = None,
        query_gap: float = 0.0,
        account_generation: Callable[[], object | None] | None = None,
        can_recover_generation: Callable[[object | None, object | None], bool] | None = None,
        refresh_spaces: Callable[[], set[str]] | None = None,
        logger: Callable[..., None] | None = None,
        upkeep: Callable[[], float | None] | None = None,
    ) -> None:
        if poll_mailbox is None and poll_org is None:
            raise TypeError("a poll callback is required")

        def poll_space(key: MailboxKey) -> bool | None:
            assert poll_org is not None
            return poll_org(key.space_id)

        self._poll_mailbox = poll_mailbox or poll_space
        self._list_mailboxes = list_mailboxes
        self._query_gap = query_gap
        self._upkeep = upkeep or (lambda: None)
        self._interval = max(0.01, float(poll_interval_seconds))
        self._account_generation = account_generation
        self._can_recover_generation = can_recover_generation
        self._refresh_spaces = refresh_spaces
        self._expected_generation: object | None = None
        self._log = logger or (lambda *_a, **_k: None)
        self.polls = PollHistory(self._log, lambda: time.monotonic())
        self._guard = threading.Lock()
        self._active_spaces: set[str] = set()
        self._dirty_spaces: set[str] = set()
        self._issued: dict[MailboxKey, int] = {}
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.cancelled_by_generation = False
        self.generation_cancels = 0
        self.generation_recoveries = 0

    def is_running(self) -> bool:
        with self._guard:
            return self._thread is not None and self._thread.is_alive()

    def resume_org(self, space_id: str, *, invitation: tuple[str, int] | None = None) -> None:
        with self._guard:
            self._active_spaces.add(space_id)
            self._dirty_spaces.add(space_id)
            if invitation is not None:
                box, issued_ms = invitation
                key = MailboxKey(space_id, box, "invitation")
                self._issued[key] = max(issued_ms, self._issued.get(key, issued_ms))
        self._wake_event.set()

    def wake_upkeep(self) -> None:
        """Prompt the next round to read newly persisted release markers."""
        self._wake_event.set()

    def start(self) -> None:
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                return
            self.cancelled_by_generation = False
            self.polls.pending.clear()
            self._expected_generation = (
                self._account_generation() if self._account_generation is not None else None
            )
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="org-request-mailbox-worker",
                daemon=True,
            )
            self._thread.start()

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop_event.set()
        with self._guard:
            self._active_spaces.clear()
            thread = self._thread
        self._wake_event.set()
        if thread is not None:
            thread.join(timeout=timeout)

    def _generation_changed(self) -> bool:
        if self._account_generation is None:
            return False
        return self._account_generation() != self._expected_generation

    def _handle_generation_change(self) -> bool:
        current = self._account_generation() if self._account_generation is not None else None
        if current == self._expected_generation:
            return True
        previous = self._expected_generation
        self.cancelled_by_generation = True
        self.polls.pending.clear()
        self.generation_cancels += 1
        self._log("info", "org", "org.request.worker_cancelled_generation_change")
        if self._can_recover_generation is not None and self._can_recover_generation(previous, current):
            self._expected_generation = current
            self.generation_recoveries += 1
            if self._refresh_spaces is not None:
                try:
                    refreshed = self._refresh_spaces()
                    with self._guard:
                        self._active_spaces = set(refreshed)
                except Exception:  # noqa: BLE001
                    pass
            self._log("info", "org", "org.request.worker_recovered_generation_change")
            return True
        self._stop_event.set()
        return False

    def _loop(self) -> None:
        run_worker(self, lambda: time.monotonic(), lambda: _now_ms(None))


def _app_account_generation(app: Any) -> tuple[object, object, object, object]:
    from mobe.identity import read_login_generation

    raw_issuer = getattr(app, "user_issuer", None)
    issuer = normalize_issuer(raw_issuer) if isinstance(raw_issuer, str) and raw_issuer else None
    home = getattr(app, "mobe_home", None)
    login_gen = read_login_generation(Path(home)) if home else None
    return (getattr(app, "owner", None), getattr(app, "user_id", None), issuer, login_gen)


def _is_local_authority_space(app: Any, fs: Any, home: Path, space: Any) -> bool:
    if not owner_matches(app, getattr(space, "owner", None)):
        return False
    ports = getattr(app, "_request_mailbox_ports", None)
    return bool(poll_targets(home, fs, space.space_id, _now_ms(None), ports))


def _is_live_tailnet_authority(app: Any, tailnet_id: str) -> bool:
    from mobe.core.runtime.ports import Scope

    tailnet = getattr(app, "_tailnet_service", None)
    node_id = getattr(app, "node_id", None)
    if tailnet is None or not isinstance(node_id, str) or not node_id:
        return False
    try:
        snapshot = tailnet.status(tailnet.bind(Scope(local_scope_id=tailnet_id)), deadline=2.0)
    except Exception:  # noqa: BLE001
        return False
    table = snapshot.tailnet(tailnet_id)
    return (
        table is not None and not table.closed
        and table.role == "authority" and table.authority_device_id == node_id
    )


def _discover_active_spaces(app: Any) -> set[str]:
    if getattr(app, "network_isolated", False) or getattr(app, "_org_request_mailbox_closed", False):
        return set()
    runtime = getattr(app, "_orgfs_runtime", None)
    fs = getattr(runtime, "facade", None) if runtime is not None else None
    home = getattr(app, "mobe_home", None)
    if fs is None or not home:
        return set()
    active: set[str] = set()
    try:
        for space in fs.spaces():
            if org_from_space_name(space.name, space_id=space.space_id) and owner_matches(app, space.owner):
                active.add(space.space_id)
    except Exception:  # noqa: BLE001
        return set()
    from ..authorities.login import waiting

    return active | set(waiting(app))


def _poll_space_for_app(
    app: Any, space_id: str, *, cancel_event: threading.Event | None = None, polls: PollHistory | None = None,
    mailbox: MailboxKey | None = None,
) -> bool | None:
    from ..create.sub_org import effective_tailnet_id

    if (
        getattr(app, "network_isolated", False)
        or getattr(app, "_org_request_mailbox_closed", False)
        or (cancel_event is not None and cancel_event.is_set())
    ):
        return
    ports = getattr(app, "_request_mailbox_ports", None)
    runtime = getattr(app, "_orgfs_runtime", None)
    home = getattr(app, "mobe_home", None)
    if ports is None or runtime is None or not home:
        return
    fs = getattr(runtime, "facade", None)
    if fs is None:
        return
    from ..authorities.login import waiting
    from ..authorities.sync import offer_to_new_device, poll_waiting

    pending = waiting(app).get(space_id)
    if pending is not None:
        if mailbox is None or mailbox == MailboxKey(space_id, pending.address.mailbox_id, "device-sync"):
            return poll_waiting(app, pending, cancel_event, polls=polls)
        return None
    if mailbox is not None and mailbox.operation == "device-sync":
        return None
    space = next((s for s in fs.spaces() if s.space_id == space_id), None)
    if space is None or not _is_local_authority_space(app, fs, Path(home), space):
        return
    org = org_from_space_name(space.name, space_id=space.space_id)
    if org is None:
        return
    tailnet_id = effective_tailnet_id(fs, Path(home), org, space_id=space_id)
    if not _is_live_tailnet_authority(app, tailnet_id):
        return
    gen_fn = ports.account_generation or (lambda: _app_account_generation(app))
    counts = process_org_mailbox_once(
        home=Path(home),
        fs=fs,
        org=org,
        space_id=space_id,
        tailnet_id=tailnet_id,
        ports=ports,
        account_generation=gen_fn,
        cancel_event=cancel_event,
        logger=getattr(app, "_log", None),
        polls=polls,
        mailbox=mailbox,
    )
    if tailnet_id == space_id and not (cancel_event and cancel_event.is_set()):
        offer_to_new_device(app, space_id, fs, polls=polls)
    for emptied, listed_at in counts.get("emptied_mailboxes", {}).items():
        release_replaced(app, org, space_id, emptied, listed_at)
    closed = counts.get("closed_mailbox")
    if (closed or not counts.get("list_failed")) and not (cancel_event and cancel_event.is_set()):
        maintain_public_address(app, org, closed)
    return not counts.get("list_failed")


def start_org_request_mailbox_worker_for_app(
    app: Any, *, poll_interval_seconds: float = 5.0,
    invitation: tuple[str, str, int] | None = None, reopening: bool = True,
) -> OrgRequestMailboxWorker | None:
    """Start the daemon's non-actor mailbox worker when ports are configured."""
    with _APP_WORKER_LOCK:
        if not reopening and getattr(app, "_org_request_mailbox_closed", False):
            return None
        return _start_worker(app, poll_interval_seconds, invitation)


def _start_worker(app: Any, poll_interval_seconds: float, invitation: tuple[str, str, int] | None):
    app._org_request_mailbox_closed = False
    if getattr(app, "network_isolated", False):
        return None
    ports = getattr(app, "_request_mailbox_ports", None)
    if ports is None:
        return None
    gen_fn = ports.account_generation or (lambda: _app_account_generation(app))
    if not _is_authenticated_generation(gen_fn()):
        return None
    existing = getattr(app, "_org_request_mailbox_worker", None)
    if isinstance(existing, OrgRequestMailboxWorker) and existing.is_running():
        if invitation is not None:
            space_id, box, issued_ms = invitation
            existing.resume_org(space_id, invitation=(box, issued_ms))
        return existing

    def poll_one(mailbox: MailboxKey) -> bool | None:
        return _poll_space_for_app(
            app, mailbox.space_id, cancel_event=worker.stop_event, polls=worker.polls, mailbox=mailbox,
        )

    sweep = mailbox_upkeep(
        Path(app.mobe_home), ports, app._log,
        running=lambda: not worker.stop_event.is_set() and not worker._generation_changed(),
    )
    backfill = mailbox_backfill(
        app,
        running=lambda: not worker.stop_event.is_set() and not worker._generation_changed(),
        is_live_authority=lambda tid: _is_live_tailnet_authority(app, tid),
    )

    registry_due = 0.0

    def upkeep() -> float | None:
        nonlocal registry_due
        delay = sweep()
        backfill_delay = backfill()
        if backfill_delay is not None:
            delay = backfill_delay if delay is None else min(delay, backfill_delay)
        swept_at = time.monotonic()
        if swept_at < registry_due:
            return min(registry_due - swept_at, delay if delay is not None else float("inf"))
        lifecycle = registry_lifecycle(app)
        if lifecycle is not None and not worker.stop_event.is_set():
            lifecycle.reregistration.check()
            lifecycle.account_records.check()
        registry_due = time.monotonic() + worker._interval
        return None if delay is None else max(0.0, delay - (time.monotonic() - swept_at))

    worker = OrgRequestMailboxWorker(
        poll_mailbox=poll_one,
        list_mailboxes=lambda space: scheduled_mailboxes(app, space, _now_ms(None), time.monotonic()),
        query_gap=DEFAULT_GAP_SECONDS,
        poll_interval_seconds=poll_interval_seconds,
        account_generation=gen_fn,
        can_recover_generation=same_account_relogin,
        refresh_spaces=lambda: _discover_active_spaces(app),
        logger=getattr(app, "_log", None),
        upkeep=upkeep,
    )
    for space_id in _discover_active_spaces(app):
        worker.resume_org(space_id)
    if invitation is not None:
        space_id, box, issued_ms = invitation
        worker.resume_org(space_id, invitation=(box, issued_ms))
    app._org_request_mailbox_worker = worker
    worker.start()
    return worker


def stop_org_request_mailbox_worker_for_app(app: Any, *, timeout: float = 5.0) -> None:
    """Stop the daemon's BetterAuth mailbox worker cleanly on close or rebind."""

    with _APP_WORKER_LOCK:
        app._org_request_mailbox_closed = True
        worker = getattr(app, "_org_request_mailbox_worker", None)
        app._org_request_mailbox_worker = None
        if isinstance(worker, OrgRequestMailboxWorker):
            worker.stop_event.set()
    if isinstance(worker, OrgRequestMailboxWorker):
        worker.stop(timeout=timeout)


def notify_org_request_policy_changed_for_app(
    app: Any, _org: str, space_id: str, accept: bool, *, invitation: tuple[str, int] | None = None,
) -> None:
    if getattr(app, "network_isolated", False) or getattr(app, "_org_request_mailbox_closed", False):
        return
    worker = getattr(app, "_org_request_mailbox_worker", None)
    home = getattr(app, "mobe_home", None)
    if accept or (home and has_active_invitations(Path(home), space_id, _now_ms(None))):
        if not isinstance(worker, OrgRequestMailboxWorker) or not worker.is_running():
            issued = (space_id, *invitation) if invitation is not None else None
            worker = start_org_request_mailbox_worker_for_app(app, invitation=issued, reopening=False)
            invitation = None
        if worker is not None:
            worker.resume_org(space_id, invitation=invitation)
    elif isinstance(worker, OrgRequestMailboxWorker):
        worker.resume_org(space_id)


__all__ = [
    "OrgRequestMailboxWorker",
    "notify_org_request_policy_changed_for_app",
    "process_org_mailbox_once",
    "start_org_request_mailbox_worker_for_app",
    "stop_org_request_mailbox_worker_for_app",
]
