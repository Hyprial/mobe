#!/usr/bin/env python3
"""List or delete the organizations that staging test accounts left behind.

Default is a listing; ``--confirm`` deletes. Accounts come only from the E2E
settings ``MOBE_STAGING_ISSUER``, ``MOBE_PROD_ISSUER`` and
``MOBE_STAGING_ACCOUNTS_JSON``, checked by the same validator as the E2E run: it
refuses the production issuer and any address outside the ``tester-N`` slots.
Only organizations whose creator is the verified test account are touched.

This clears the registry row, its member rows and its join address on the login
service. It does not stop a network that is still running or clean any home, so
do not run ``--confirm`` during an E2E run that uses the same accounts.

Exit codes: 0 done, 1 a request failed or an organization is still registered,
2 the settings are missing or refused.

    uv run python scripts/cleanup-test-orgs.py [--account N]... [--confirm]
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "contract" / "e2e"))

from _org_network_membership_auth import (  # noqa: E402
    HttpRequestFn,
    PrerequisiteUnavailable,
    ScenarioFailure,
    StagingAccount,
    default_http_request,
    validate_accounts,
)
from _org_network_membership_defaults import verified_account_uid  # noqa: E402
from _org_network_membership_registry import (  # noqa: E402
    mint_mobe_access_token,
    registry_delete_org,
    registry_list_orgs,
)
from _org_network_membership_topology import is_canonical_uuid4  # noqa: E402


def owned_orgs(issuer: str, token: str, uid: str, http: HttpRequestFn) -> list[dict[str, Any]]:
    """The organizations this account created; memberships in others are left out."""

    return [
        row
        for row in registry_list_orgs(issuer, token, http_request=http)
        if row.get("creator") == uid and is_canonical_uuid4(row.get("id"))
    ]


def describe(row: Mapping[str, Any]) -> str:
    created = row.get("createdAt")
    when = (
        datetime.fromtimestamp(created / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if type(created) is int
        else "unknown"
    )
    address = "join address published" if row.get("joinAddress") else "no join address"
    return f"{row['id']}  {row.get('type')}  created {when}  {address}"


def clean_account(
    issuer: str,
    account: StagingAccount,
    *,
    confirm: bool,
    http: HttpRequestFn,
    mint: Callable[..., str],
) -> bool:
    """List one account's organizations, delete them when confirmed; True when none failed."""

    token = mint(issuer, account, account_index=account.index, http_request=http)
    uid = verified_account_uid(issuer, account, access_token=token, http_request=http)
    rows = owned_orgs(issuer, token, uid, http)
    print(f"accounts[{account.index}]: {len(rows)} organization(s)")
    for row in rows:
        print(f"  {describe(row)}")
    if not confirm or not rows:
        return True
    for row in rows:
        status, _ = registry_delete_org(issuer, token, row["id"], http_request=http)
        if status != 200:
            print(f"  delete {row['id']}: http-status={status}", file=sys.stderr)
    listed = {row["id"] for row in rows}
    left = [row["id"] for row in owned_orgs(issuer, token, uid, http) if row["id"] in listed]
    print(f"  deleted {len(rows) - len(left)} of {len(rows)}")
    for org_id in left:
        print(f"  still registered: {org_id}", file=sys.stderr)
    return not left


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] = os.environ,
    http: HttpRequestFn = default_http_request,
    mint: Callable[..., str] = mint_mobe_access_token,
) -> int:
    parser = argparse.ArgumentParser(description="List or delete organizations of staging test accounts.")
    parser.add_argument("--account", type=int, action="append", metavar="N", help="only this account slot; repeatable")
    parser.add_argument("--confirm", action="store_true", help="delete the listed organizations; cannot be undone")
    args = parser.parse_args(argv)
    try:
        issuer, _, accounts = validate_accounts(environ)
    except PrerequisiteUnavailable as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    slots = {account.index for account in accounts}
    wanted = set(args.account) if args.account else slots
    if wanted - slots:
        print(f"refused: no account slot {sorted(wanted - slots)}; available: {sorted(slots)}", file=sys.stderr)
        return 2
    ok = True
    for account in accounts:
        if account.index not in wanted:
            continue
        try:
            ok &= clean_account(issuer, account, confirm=args.confirm, http=http, mint=mint)
        except ScenarioFailure as error:
            ok = False
            print(f"accounts[{account.index}] failed: {error.code} {error.detail}".rstrip(), file=sys.stderr)
    if not args.confirm:
        print("Listing only. Add --confirm to delete.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
