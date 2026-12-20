#!/usr/bin/env python3
# Decisions (P1 of docs/design/internal-five-platform-release-2026-12-20.md, section 4.6; owner 2026-12-20):
# - packaging/clients/signing-certificates.json is the one non-secret record of
#   the signing certificates: environment, kind, public SHA-256 and notAfter.
#   Apple issues Developer ID Application certificates for about 13 months and
#   Apple Distribution certificates for one year, so expiry is tracked here.
# - expiry: a certificate is judged by the latest notAfter of its
#   (environment, kind) group, so the old row kept during a renewal (add the
#   new row, overwrite the secret, then drop the old row) does not raise an
#   alarm or stop a release. Within 60 days it warns; once expired it warns,
#   and with --fail-on-expired (the signing workflows' admit) it exits 1 so an
#   automatic release stops with a clear reason instead of failing at signing.
#   The gate runs it without that flag: an expired certificate must not turn
#   every pull request red.
# - fingerprint: a signing job passes the public SHA-256 of the certificate it
#   imported. A registered value must match; a group whose rows all have a null
#   sha256 (release-signing until the next stable run prints it, owner ruling
#   2026-12-20) only warns and echoes the value, which is public data.
# - --now exists for tests; the registry is never compared with the wall clock
#   inside a test.
"""Check signing certificate expiry and fingerprints against the certificate registry."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

REGISTRY = Path(__file__).resolve().parents[2] / "packaging" / "clients" / "signing-certificates.json"
ENVIRONMENTS = frozenset({"release-signing", "macos-auto-signing", "ios-auto-upload"})
KINDS = frozenset({"developer-id-application", "apple-distribution"})
SHA256 = re.compile(r"^[0-9A-F]{64}$")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
WARN_DAYS = 60


class RegistryError(ValueError):
    """The registry file does not have the expected shape."""


def load(path: Path = REGISTRY) -> list[dict]:
    """Return the validated certificate rows of the registry."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RegistryError(f"cannot read {path}: {error}") from error
    if not isinstance(document, dict) or document.get("schemaVersion") != 1 or not isinstance(document.get("certificates"), list):
        raise RegistryError("registry must be an object with schemaVersion 1 and a certificates list")
    rows = document["certificates"]
    for index, row in enumerate(rows):
        where = f"certificates[{index}]"
        if not isinstance(row, dict) or not {"environment", "kind", "sha256", "notAfter"} <= set(row) or set(row) - {"environment", "kind", "sha256", "notAfter", "todo"}:
            raise RegistryError(f"{where} must have exactly environment, kind, sha256, notAfter and an optional todo")
        if row["environment"] not in ENVIRONMENTS or row["kind"] not in KINDS:
            raise RegistryError(f"{where} has an unknown environment or kind")
        if row["sha256"] is not None and not (isinstance(row["sha256"], str) and SHA256.fullmatch(row["sha256"])):
            raise RegistryError(f"{where}.sha256 must be 64 upper-case hex digits or null")
        if row["sha256"] is None and not row.get("todo"):
            raise RegistryError(f"{where} has no sha256 and must say why in todo")
        if not (isinstance(row["notAfter"], str) and TIMESTAMP.fullmatch(row["notAfter"])):
            raise RegistryError(f"{where}.notAfter must be YYYY-MM-DDTHH:MM:SSZ")
    return rows


def _not_after(row: dict) -> dt.datetime:
    return dt.datetime.strptime(row["notAfter"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def _groups(rows: list[dict], environments: set[str] | None) -> dict[tuple[str, str], list[dict]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if environments is None or row["environment"] in environments:
            groups.setdefault((row["environment"], row["kind"]), []).append(row)
    return groups


def expiry(rows: list[dict], now: dt.datetime, *, environments: set[str] | None = None, fail_on_expired: bool = False, warn_days: int = WARN_DAYS) -> tuple[int, list[str]]:
    """Return the exit code and the annotation lines for the expiry check."""

    lines: list[str] = []
    code = 0
    groups = _groups(rows, environments)
    if environments and not groups:
        return 1, [f"::error title=Signing certificate registry::no certificate registered for {', '.join(sorted(environments))}"]
    for (environment, kind), group in sorted(groups.items()):
        latest = max(_not_after(row) for row in group)
        days = (latest - now).total_seconds() / 86400
        label = f"{environment} {kind} certificate expires {latest:%Y-%m-%d %H:%M} UTC"
        if days < 0:
            level = "error" if fail_on_expired else "warning"
            lines.append(f"::{level} title=Signing certificate expired::{label}; renew it (docs/guides/signing-credentials.md)")
            code = 1 if fail_on_expired else code
        elif days <= warn_days:
            lines.append(f"::warning title=Signing certificate expiry::{label}, in {int(days)} days; renew it (docs/guides/signing-credentials.md)")
        else:
            lines.append(f"{label} ({int(days)} days left)")
    return code, lines


def fingerprint(rows: list[dict], environment: str, kind: str, observed: str) -> tuple[int, list[str]]:
    """Return the exit code and the annotation lines for one imported certificate."""

    value = observed.replace(":", "").strip().upper()
    if not SHA256.fullmatch(value):
        return 1, ["::error title=Signing certificate fingerprint::the imported certificate SHA-256 is malformed"]
    group = _groups(rows, {environment}).get((environment, kind), [])
    if not group:
        return 1, [f"::error title=Signing certificate fingerprint::no {kind} certificate is registered for {environment}"]
    known = {row["sha256"] for row in group if row["sha256"]}
    if value in known:
        return 0, [f"{environment} {kind} certificate SHA-256 {value} is registered"]
    if not known:
        return 0, [f"::warning title=Signing certificate fingerprint::{environment} {kind} fingerprint is not registered yet; imported certificate SHA-256 {value}"]
    return 1, [f"::error title=Signing certificate fingerprint::{environment} {kind} certificate SHA-256 {value} is not in the registry"]


def _parse_now(text: str | None) -> dt.datetime:
    if text is None:
        return dt.datetime.now(dt.timezone.utc)
    if not TIMESTAMP.fullmatch(text):
        raise SystemExit("--now must be YYYY-MM-DDTHH:MM:SSZ")
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("expiry", help="warn before and report after certificate expiry")
    check.add_argument("--environment", action="append", choices=sorted(ENVIRONMENTS))
    check.add_argument("--fail-on-expired", action="store_true")
    check.add_argument("--now")
    match = commands.add_parser("fingerprint", help="check an imported certificate against the registry")
    match.add_argument("--environment", required=True, choices=sorted(ENVIRONMENTS))
    match.add_argument("--kind", required=True, choices=sorted(KINDS))
    match.add_argument("--sha256", required=True)
    args = parser.parse_args(argv)
    try:
        rows = load(args.registry)
    except RegistryError as error:
        print(f"::error title=Signing certificate registry::{error}")
        return 2
    if args.command == "expiry":
        environments = set(args.environment) if args.environment else None
        code, lines = expiry(rows, _parse_now(args.now), environments=environments, fail_on_expired=args.fail_on_expired)
    else:
        code, lines = fingerprint(rows, args.environment, args.kind, args.sha256)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
