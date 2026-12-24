"""Read-only staging preflight and registry observations for one newly created DM fixture."""

from __future__ import annotations

import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

import _org_network_membership_defaults as defaults
import _org_network_membership_registry as registry
from _org_network_membership_auth import PrerequisiteUnavailable
from _org_network_membership_gui_bridge import _unique_object_pairs
from _org_network_membership_topology import is_canonical_uuid4

_COMMON = (
    "sourceMatches", "defaultAbsentA", "defaultAbsentB", "slotsOk", "registryHealthy", "identityA",
    "identityB", "distinctAccounts", "distinctTokens", "registryListOk", "listStatusOk", "listEnvelopeOk", "listArrayOk", "bEmpty",
)
_GROUP = ("rowObjectOk", "rowFieldsOk", "uuidOk", "typeOk", "createdAtOk")


def _diagnostics():
    return {"checks": {}, "notEvaluated": dict.fromkeys(_COMMON + _GROUP, True), "counts": {}, "httpClass": {}}


def _success_diagnostics(count):
    """Reconstruct both allowed success shapes. Never import diagnostic fields supplied by the caller."""
    checks = _COMMON + _GROUP if count else _COMMON
    http = {"defaultA": 4, "defaultB": 4, "listA": 2, "listB": 2}
    return {
        "checks": dict.fromkeys(checks, True), "notEvaluated": {} if count else dict.fromkeys(_GROUP, True),
        "counts": {"candidateCountA": count, "candidateCountB": 0}, "httpClass": http,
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
    _check(os.environ.get("GITHUB_JOB") in ("staging-user-dm", "staging-group-members"))
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    _check(all(re.fullmatch("[1-9][0-9]{0,19}", v) for v in (run_id, attempt)))
    return {
        "diagnostics": _diagnostics(),
        "runId": run_id, "runAttempt": attempt, "status": "UNKNOWN", "leftovers": "UNKNOWN",
    }


def read_receipt(path: Path, sha: str):
    """Only import a complete, same-attempt recovery result, never free-form artifact data."""
    try:
        _check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4096)
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object_pairs)
        count = data["recovery"]["diagnostics"]["counts"]["candidateCountA"]
        _check(type(count) is int and count >= 0)
        record = initial_record()
        record.update(diagnostics=_success_diagnostics(count), status="PASS", leftovers="UNKNOWN" if count else "NONE")
        expected = {"step": "recover", "status": "PASS", "sha": sha, "recovery": record}
        _check(json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True))
        return record
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise PrerequisiteUnavailable("invalid prior cleanup receipt", item="RECOVERY_UNKNOWN") from None


def _read_rows(issuer, token, diag=None, operation=None, *, report=None):
    """Reject malformed entries instead of dropping them from a uniqueness or absence check."""
    with observe(diag, "registryListOk"):
        transport = _http(report if report is not None else diag, operation)
        status, body = registry._registry_call(issuer, token, "/orgs", step="dm-registry", **transport)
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


def verify_b_clear(tracker, config, protected, *, after_login=False):
    _, token = _tokens(tracker, config, protected)
    rows = _read_rows(config.staging_issuer, token)
    _check(not rows or (after_login and all(r["type"] == "personal" for r in rows)))


def owned_presence(issuer, tokens, creator, space, phase, report):
    """Read only the recorded group out of each view. Never select by order or name."""
    present = []
    for slot, token in zip("AB", tokens, strict=True):
        rows = _read_rows(issuer, token, operation=phase + slot, report=report)
        matches = [r for r in rows if r["id"] == space]
        _check(len(matches) <= 1)
        if matches:
            row = matches[0]
            _check(row["type"] == "group")
            if slot == "A":
                _check(row["creator"] in (creator, "u." + creator))
        present.append(bool(matches))
    return tuple(present)


def recover_prior(tracker, config, protected, record):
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

    first, second = (
        _read_rows(issuer, token, diag, "list" + slot) for slot, token in zip("AB", tokens, strict=True)
    )
    _check(not second, diag, "bEmpty")
    record.update(status="PASS", leftovers="UNKNOWN" if first else "NONE")
