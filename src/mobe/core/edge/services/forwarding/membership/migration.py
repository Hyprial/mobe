# Decision record (brief degraded-start, 2026-11-03): the startup resume of a
# pending invite redemption must not abort daemon start. A receipt with
# ``redemption`` and ``state != 'complete'`` whose ``initialize_once`` fails
# against the invite authority is recorded durably and retried by the
# forwarding reconcile tick with bounded backoff (30s base, 600s cap);
# every other resume/import failure on this path stays fatal.
#
# Decision record (release 0.5.5.3.4, combining #2319 with #2484): a pending
# redemption whose receipt ``lastError.code`` is permanent for that invite
# (PERMANENT_REDEMPTION_CODES: the sidecar refuses the same request forever)
# is stale. Startup and the reconcile retry no longer replay it; the degraded
# record keeps the code with ``retryable: false`` and ``nextAttemptAtMs: null``
# so doctor/ps say a fresh invite is needed. Only an explicit ``org join``
# (redeem_once) sends an invite again; a different inviteId replaces the stale
# request and clears that tailnet's degraded record, and so does a completed
# redemption. Transient codes keep #2319's bounded-backoff retry.
#
# Decision record (release 0.5.5.3.4 review follow-up): the degraded record
# stays a single file, with a precedence rule instead of per-tailnet keys. A
# stale (``retryable: false``) record never replaces another tailnet's record;
# a retryable one replaces another tailnet's stale one; attempts and firstAt
# are only inherited from the same tailnet's record. Receipts are resumed in
# tailnetId order and stale ones are held after every resume, so restarts
# converge on the same record whatever the receipt glob order. A pending
# redemption that completes at startup clears its tailnet's record. A
# non-retryable record makes the reconcile tick return before any disk read.
# A retryable record whose receipt has since become stale (an explicit join of
# the same inviteId refused permanently) is rewritten as stale by the next tick
# or start, and a record written before ``retryable`` existed derives it from
# its code on read. A stale receipt found without a record (upgrade path) gets
# stage-tagged text rebuilt from lastError.code (identical to the first degrade
# for INVITE_EXPIRED), because the receipt's lastError keeps {code, at}.
# Known limit: with two transient tailnets only one holds the record; the other
# is retried at the next start, not by the tick.
"""Invite redemption, bounded retry and local directory input for offline tools."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from mobe.core.edge.services.tailnet import (
    clear_degraded_redemption, hold_stale_redemptions, initialize_once,
    read_degraded_redemption, read_receipts, receipt_path,
    record_degraded_redemption, stale_redemption_code,
)
from ..policy import ForwardingSidecarError
from .settings import durable_json_write as atomic_json_write, pin_authority, tailnet_settings


def redeem_once(home: Path, invite: dict, rpc) -> None:
    tailnet_id = invite['tailnetId']
    params = {'tailnetId': tailnet_id, 'authority': invite['authority']}
    # Filtered status refuses unknown tailnets; initial redemption enumerates.
    status = rpc('membership-status', {})
    initialized = any(row['tailnetId'] == tailnet_id for row in status['tailnets'])
    path = receipt_path(home, tailnet_id)
    try:
        previous = json.loads(path.read_text())
    except FileNotFoundError:
        previous = None
    if previous is not None and previous['state'] == 'complete' and not initialized:
        raise ForwardingSidecarError('Restore the missing membership store before rejoining.', code='MEMBERSHIP_NOT_INITIALIZED')
    new_invite = (previous is None
        or previous.get('redemption', {}).get('invite', {}).get('inviteId') != invite['inviteId'])
    if previous is not None and previous['params']['authority'] != invite['authority']:
        explicit_repin = (previous['state'] == 'complete' and new_invite
            and tailnet_settings(home)['authorities'].get(tailnet_id) == invite['authority'])
        if not explicit_repin:
            raise ForwardingSidecarError('Explicit re-pin required.', code='AUTHORITY_PIN_MISMATCH')
    if new_invite:
        pin_authority(home, tailnet_id, invite['authority'])
        atomic_json_write(path, {'state': 'pending', 'params': params,
            'redemption': {'operationId': 'redeem-' + invite['inviteId'], 'invite': invite},
            'diagnostics': {'source': 'invite-v3'}})
        clear_degraded_redemption(home, tailnet_id=tailnet_id)
    initialize_once(home, params, rpc, initialized=initialized)
    clear_degraded_redemption(home, tailnet_id=tailnet_id)


def retry_degraded_redemption(app: Any) -> None:
    """Maintenance-tick hook: finish a degraded redemption once its backoff window elapsed.

    Best effort and throttled by the durable record's ``nextAttemptAtMs``; a
    completed redemption clears the record and logs ``membership.redemption
    .completed`` so status and doctor go quiet without a restart.
    """
    home = getattr(app, 'mobe_home', None)
    if home is None:
        return
    record = read_degraded_redemption(home)
    if record is None or record.get('retryable') is False:
        return
    if time.time_ns() // 1_000_000 < (record.get('nextAttemptAtMs') or 0):
        return
    supervisor = getattr(app, '_forwarding_supervisor', None)
    if supervisor is None:
        return
    tailnet_id = record['tailnetId']
    receipt = read_receipts(home).get(tailnet_id)
    if receipt is None or receipt.get('state') == 'complete' or 'redemption' not in receipt:
        clear_degraded_redemption(home)
        hold_stale_redemptions(home, read_receipts(home), getattr(app, '_log', None))
        return
    stale_code = stale_redemption_code(receipt)
    if stale_code is not None:
        hold_stale_redemptions(home, {tailnet_id: receipt}, getattr(app, '_log', None))
        return
    log = getattr(app, '_log', None)
    started_ms = time.time_ns() // 1_000_000
    try:
        initialize_once(home, receipt['params'], supervisor.membership_request, initialized=False)
    except ForwardingSidecarError as error:
        updated = record_degraded_redemption(home, tailnet_id=tailnet_id,
                                             invite_id=record.get('inviteId'),
                                             code=error.code, error=str(error))
        if log is not None:
            log('warn', 'zenoh', 'membership.redemption.retry-failed', tailnetId=tailnet_id,
                code=error.code, error=str(error)[:300], attempts=updated['attempts'],
                nextRetryAtMs=updated['nextAttemptAtMs'], retryable=updated['retryable'])
        return
    except Exception as error:  # noqa: BLE001 - the retry must never kill the tick
        # An unexpected failure is still a failed attempt: arm the same bounded
        # backoff so the tick never hot-loops on a due record.
        updated = record_degraded_redemption(home, tailnet_id=tailnet_id,
                                             invite_id=record.get('inviteId'),
                                             code=type(error).__name__, error=str(error))
        if log is not None:
            log('warn', 'zenoh', 'membership.redemption.retry-failed', tailnetId=tailnet_id,
                errorType=type(error).__name__, error=str(error)[:300],
                attempts=updated['attempts'], nextRetryAtMs=updated['nextAttemptAtMs'])
        return
    previous = clear_degraded_redemption(home)
    if log is not None:
        log('info', 'zenoh', 'membership.redemption.completed', tailnetId=tailnet_id,
            attempts=previous['attempts'] if previous else None,
            elapsedMs=time.time_ns() // 1_000_000 - started_ms)
    hold_stale_redemptions(home, read_receipts(home), getattr(app, '_log', None))
