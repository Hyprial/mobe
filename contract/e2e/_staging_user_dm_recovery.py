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
from contextlib import contextmanager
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


_COMMON = (
    "sourceMatches", "defaultAbsentA", "defaultAbsentB", "slotsOk", "registryHealthy", "identityA",
    "identityB", "distinctAccounts", "distinctTokens", "registryListOk", "listStatusOk", "listEnvelopeOk", "listArrayOk",
)
_GROUP = (
    "rowObjectOk", "rowFieldsOk", "uuidOk", "typeOk", "createdAtOk", "singleCandidate", "groupType", "creatorIsA",
    "bMember", "bCreatorRedacted", "sameType", "sameAddress", "sameCreatedAt", "createdInWindow",
    "locatorValid", "issuerMatches", "spaceMatches", "unchangedBeforeWrite", "removalConfirmed",
    "onlyARemains", "deletionConfirmed", "bothEmpty",
)


def _diagnostics():
    return {"checks": {}, "notEvaluated": dict.fromkeys(_COMMON + _GROUP, True), "counts": {}, "httpClass": {}}


def _success_diagnostics(found):
    """Reconstruct both allowed success shapes. Never import diagnostic fields supplied by the caller."""
    checks = _COMMON + _GROUP if found else _COMMON
    http = {"defaultA": 4, "defaultB": 4, "listA": 2, "listB": 2}
    if found:
        http.update(dict.fromkeys(("recheckA", "recheckB", "remove", "afterRemoveA", "afterRemoveB",
                                   "delete", "afterDeleteA", "afterDeleteB"), 2))
    return {
        "checks": dict.fromkeys(checks, True), "notEvaluated": {} if found else dict.fromkeys(_GROUP, True),
        "counts": {"candidateCountA": int(found), "candidateCountB": int(found)}, "httpClass": http,
    }


def _mark(diag, key, value):
    if diag is not None:
        diag["notEvaluated"].pop(key, None)
        diag["checks"][key] = bool(value)


@contextmanager
def observe(diag, key):
    """Mark a failed operation even when the registry raises before returning a response."""
    _mark(diag, key, False)
    yield
    _mark(diag, key, True)


def _http(diag, operation):
    if diag is None:
        return {}

    def request(*args, **kwargs):
        diag["httpClass"][operation] = 0
        result = registry.default_http_request(*args, **kwargs)
        status = result[0]
        if isinstance(status, int) and 100 <= status < 600:
            diag["httpClass"][operation] = status // 100
        return result

    return {"http_request": request}


def default_probe(diag, slot):
    def get_default(*args, **kwargs):
        return registry.registry_get_default(*args, **kwargs, **_http(diag, "default" + slot))

    return get_default if diag is not None else None


def _check(condition, diag=None, key=None):
    _mark(diag, key, condition)
    if not condition:
        raise PrerequisiteUnavailable("prior cleanup unverified", item="RECOVERY_UNKNOWN")


def initial_record():
    _check(os.environ.get("GITHUB_JOB") == "staging-user-dm")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    _check(all(re.fullmatch("[1-9][0-9]{0,19}", v) for v in (run_id, attempt)))
    return {
        "diagnostics": _diagnostics(),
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
            diagnostics=_success_diagnostics(bool(digest)),
            status="PASS", orgIdSha256=digest, observedSlotCountBefore=2 if digest else 0,
            observedSlotCountAfterRemoval=1 if digest else None, observedSlotCountAfter=0,
        )
        expected = {"step": "recover", "status": "PASS", "sha": sha, "recovery": record}
        _check(json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True))
        return record
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise PrerequisiteUnavailable("invalid prior cleanup receipt", item="RECOVERY_UNKNOWN") from None


def _read_rows(issuer, token, diag=None, operation=None):
    """Reject malformed entries instead of dropping them from a uniqueness or absence check."""
    with observe(diag, "registryListOk"):
        status, body = registry._registry_call(issuer, token, "/orgs", step="dm-registry", **_http(diag, operation))
        _check(status == 200, diag, "listStatusOk")
        _check(set(body) == {"orgs"}, diag, "listEnvelopeOk")
        _check(isinstance(body["orgs"], list), diag, "listArrayOk")
    rows = body["orgs"]
    if operation in ("listA", "listB"):
        diag["counts"]["candidateCount" + operation[-1]] = len(rows)
    for row in rows:
        _check(isinstance(row, dict), diag, "rowObjectOk")
        _check(set(row) == {"id", "type", "creator", "joinAddress", "createdAt"}, diag, "rowFieldsOk")
        _check(is_canonical_uuid4(row["id"]), diag, "uuidOk")
        _check(row["type"] in ("group", "personal"), diag, "typeOk")
        _check(type(row["createdAt"]) is int and row["createdAt"] > 0, diag, "createdAtOk")
    return rows


def _tokens(tracker, config, protected, diag=None):
    _check([a.index for a in config.accounts] == [0, 1], diag, "slotsOk")
    _check(not tracker.fatal_triggered, diag, "registryHealthy")
    return tuple(tracker.token_for(config.staging_issuer, a, protected=protected) for a in config.accounts)


def verify_no_groups(tracker, config, protected):
    for token in _tokens(tracker, config, protected):
        if any(row["type"] != "personal" for row in _read_rows(config.staging_issuer, token)):
            raise AssertionError("unexpected staging group")


def recover_prior(tracker, config, protected, record, checkpoint):
    issuer = config.staging_issuer
    diag = record["diagnostics"]
    tokens = _tokens(tracker, config, protected, diag)

    def identity(slot, account, token):
        with observe(diag, "identity" + slot):
            return defaults.verified_account_uid(issuer, account, access_token=token, protected=protected)

    creator, member = (
        identity(slot, account, token)
        for slot, account, token in zip("AB", config.accounts, tokens, strict=True)
    )
    _check(creator != member, diag, "distinctAccounts")
    _check(tokens[0] != tokens[1], diag, "distinctTokens")

    def views(phase):
        return tuple(_read_rows(issuer, token, diag, phase + slot) for slot, token in zip("AB", tokens, strict=True))

    first, second = views("list")
    if not first and not second:
        record.update(observedSlotCountBefore=0, observedSlotCountAfter=0, status="PASS")
        return
    _check(len(first) == len(second) == 1, diag, "singleCandidate")
    row, peer = first[0], second[0]
    _check(row["type"] == "group", diag, "groupType")
    _check(row["creator"] == creator, diag, "creatorIsA")
    _mark(diag, "bMember", peer["id"] == row["id"])
    _mark(diag, "bCreatorRedacted", peer["creator"] is None)
    _mark(diag, "sameType", peer["type"] == row["type"])
    _mark(diag, "sameAddress", peer["joinAddress"] == row["joinAddress"])
    _mark(diag, "sameCreatedAt", peer["createdAt"] == row["createdAt"])
    _check(peer == dict(row, creator=None))
    _check(START_MS <= row["createdAt"] <= END_MS, diag, "createdInWindow")
    space = row["id"]
    try:
        with observe(diag, "locatorValid"):
            address = decode_v2_address(row["joinAddress"])
    except ValueError:
        raise PrerequisiteUnavailable("invalid prior locator", item="RECOVERY_UNKNOWN") from None
    _check(address.issuer == issuer, diag, "issuerMatches")
    _check(address.org_id == space, diag, "spaceMatches")
    protected.update((space, row["joinAddress"]))
    record.update(orgIdSha256=hashlib.sha256(space.encode()).hexdigest(), observedSlotCountBefore=2)
    _check(views("recheck") == (first, second), diag, "unchangedBeforeWrite")
    checkpoint()
    with observe(diag, "removalConfirmed"):
        status, removed = registry.registry_remove_member(issuer, tokens[0], space, member, **_http(diag, "remove"))
        _check(status == 200 and removed.get("deleted") is True and removed == {
            "orgId": space, "memberUid": member, "deleted": True,
        })
    _check(views("afterRemove") == (first, []), diag, "onlyARemains")
    record["observedSlotCountAfterRemoval"] = 1
    checkpoint()
    with observe(diag, "deletionConfirmed"):
        status, deleted = registry.registry_delete_org(issuer, tokens[0], space, **_http(diag, "delete"))
        _check(status == 200 and deleted.get("deleted") is True and deleted == {"id": space, "deleted": True})
    _check(views("afterDelete") == ([], []), diag, "bothEmpty")
    record.update(observedSlotCountAfter=0, status="PASS")
