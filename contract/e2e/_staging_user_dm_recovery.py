"""Recover only the two-slot fixture from the failed DM step in dispatch 49740421905.

The frozen registry has no display names or total roster counts. Match both
authenticated views within the approved step window and count visible slots only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

import _org_network_membership_defaults as defaults
import _org_network_membership_registry as registry
from _org_network_membership_auth import PrerequisiteUnavailable
from _org_network_membership_gui_bridge import _unique_object_pairs
from _org_network_membership_topology import decode_v2_address, is_canonical_uuid4

PRIOR_RUN = "49740421905"
START_MS = int(datetime.fromisoformat("2026-12-16T07:07:04Z").timestamp() * 1000)
END_MS = int(datetime.fromisoformat("2026-12-16T07:10:25Z").timestamp() * 1000)


def _check(condition):
    if not condition:
        raise PrerequisiteUnavailable("prior cleanup unverified", item="RECOVERY_UNKNOWN")


def initial_record():
    _check(os.environ.get("GITHUB_JOB") == "staging-user-dm")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    _check(all(re.fullmatch("[1-9][0-9]{0,19}", v) for v in (run_id, attempt)))
    return {
        "runId": run_id, "runAttempt": attempt, "priorRunId": PRIOR_RUN, "status": "UNKNOWN",
        "memberCountBefore": "UNKNOWN", "memberCountAfter": "UNKNOWN", "orgIdSha256": None,
        "observedSlotCountBefore": None, "observedSlotCountAfterRemoval": None, "observedSlotCountAfter": None,
    }


def read_receipt(path: Path, sha: str):
    """Only import a complete, same-attempt recovery result, never free-form artifact data."""
    try:
        _check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4096)
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object_pairs)
        digest = data["recovery"]["orgIdSha256"]
        _check(digest is None or isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest))
        record = initial_record()
        record.update(
            status="PASS", orgIdSha256=digest, observedSlotCountBefore=2 if digest else 0,
            observedSlotCountAfterRemoval=1 if digest else None, observedSlotCountAfter=0,
        )
        expected = {"step": "recover", "status": "PASS", "sha": sha, "recovery": record}
        _check(json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True))
        return record
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise PrerequisiteUnavailable("invalid prior cleanup receipt", item="RECOVERY_UNKNOWN") from None


def _read_rows(issuer, token):
    """Reject malformed entries instead of dropping them from a uniqueness or absence check."""
    status, body = registry._registry_call(issuer, token, "/orgs", step="dm-registry")
    _check(status == 200 and set(body) == {"orgs"} and isinstance(body["orgs"], list))
    rows = body["orgs"]
    for row in rows:
        _check(isinstance(row, dict) and set(row) == {"id", "type", "creator", "joinAddress", "createdAt"})
        _check(is_canonical_uuid4(row["id"]) and row["type"] in ("group", "personal"))
        _check(type(row["createdAt"]) is int and row["createdAt"] > 0)
    return rows


def _tokens(tracker, config, protected):
    _check([a.index for a in config.accounts] == [0, 1] and not tracker.fatal_triggered)
    return tuple(tracker.token_for(config.staging_issuer, a, protected=protected) for a in config.accounts)


def verify_no_groups(tracker, config, protected):
    for token in _tokens(tracker, config, protected):
        if any(row["type"] != "personal" for row in _read_rows(config.staging_issuer, token)):
            raise AssertionError("unexpected staging group")


def recover_prior(tracker, config, protected, record, checkpoint):
    issuer = config.staging_issuer
    tokens = _tokens(tracker, config, protected)
    creator, member = (
        defaults.verified_account_uid(issuer, account, access_token=token, protected=protected)
        for account, token in zip(config.accounts, tokens, strict=True)
    )
    _check(creator != member and tokens[0] != tokens[1])

    def views():
        return tuple(_read_rows(issuer, token) for token in tokens)

    first, second = views()
    if not first and not second:
        record.update(observedSlotCountBefore=0, observedSlotCountAfter=0, status="PASS")
        return
    _check(len(first) == len(second) == 1)
    row = first[0]
    _check(row["type"] == "group" and row["creator"] == creator and second[0] == dict(row, creator=None))
    _check(START_MS <= row["createdAt"] <= END_MS)
    space = row["id"]
    try:
        address = decode_v2_address(row["joinAddress"])
    except ValueError:
        raise PrerequisiteUnavailable("invalid prior locator", item="RECOVERY_UNKNOWN") from None
    _check(address.issuer == issuer and address.org_id == space)
    protected.update((space, row["joinAddress"]))
    record.update(orgIdSha256=hashlib.sha256(space.encode()).hexdigest(), observedSlotCountBefore=2)
    _check(views() == (first, second))
    checkpoint()
    status, removed = registry.registry_remove_member(issuer, tokens[0], space, member)
    _check(status == 200 and removed.get("deleted") is True and removed == {
        "orgId": space, "memberUid": member, "deleted": True,
    })
    _check(views() == (first, []))
    record["observedSlotCountAfterRemoval"] = 1
    checkpoint()
    status, deleted = registry.registry_delete_org(issuer, tokens[0], space)
    _check(status == 200 and deleted.get("deleted") is True and deleted == {"id": space, "deleted": True})
    _check(views() == ([], []))
    record.update(observedSlotCountAfter=0, status="PASS")
