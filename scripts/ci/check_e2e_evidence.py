# Decisions (2026-12-08):
# - The credentialed E2E workflow uploads evidence only after this check
#   passes; any hit fails the job and nothing is uploaded.
# - Literal values are read from environment variables named on the command
#   line, never passed as arguments, so a value never appears in a process
#   table, a trace or this script's output.  A hit is reported by file and by
#   variable or pattern name only.
# - The approved App id is not a literal here: it is committed in the
#   repository and E2E-004 records it in its own evidence (gateway.ready).
# - Credential shapes cover Feishu access tokens, bearer headers and renewal
#   device-flow fields. A17's synthetic link and code are protected too.
# - No evidence file at all is a failure: an empty upload must not pass as a
#   clean one.
"""Refuse E2E evidence that carries a configured literal or a token shape.

Usage: check_e2e_evidence.py EVIDENCE_DIR --literal-env NAME [--literal-env NAME ...]

Exit codes: 0 clean, 1 a hit or no evidence file, 2 usage error.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    (
        "feishu-access-token",
        re.compile(rb"(?<![A-Za-z0-9_-])[tu]-[A-Za-z0-9_.-]{30,}"),
    ),
    ("bearer-header", re.compile(rb"Bearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    (
        "token-field",
        re.compile(
            rb'"(?:tenant_access_token|user_access_token|app_access_token|'
            rb'access_token|refresh_token)"\s*:\s*"[^"]{8,}"'
        ),
    ),
    (
        "device-flow-field",
        re.compile(rb'"(?:device_code|deviceCode|verification_url|verificationUrl|verification_uri_complete|verificationUri)"\s*:\s*"[^"\r\n]+"'),
    ),
    (
        "renewal-fixture",
        re.compile(rb"https://example\.invalid/e2e004-renewal-|e2e004-device-"),
    ),
)


def evidence_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


def literal_values(names: list[str]) -> tuple[dict[str, bytes], list[str]]:
    values: dict[str, bytes] = {}
    unset: list[str] = []
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            values[name] = value.encode("utf-8")
        else:
            unset.append(name)
    return values, unset


def scan(root: Path, literals: dict[str, bytes]) -> list[str]:
    hits: list[str] = []
    for path in evidence_files(root):
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
        for name, value in literals.items():
            if value in data:
                hits.append(f"{relative}: contains the value of {name}")
        for kind, pattern in TOKEN_PATTERNS:
            if pattern.search(data) is not None:
                hits.append(f"{relative}: matches token shape {kind}")
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_dir", type=Path)
    parser.add_argument("--literal-env", action="append", default=[], dest="names")
    arguments = parser.parse_args(argv)
    root: Path = arguments.evidence_dir
    if not root.is_dir():
        print(f"evidence directory is missing: {root}", file=sys.stderr)
        return 2
    if not arguments.names:
        print("at least one --literal-env is required", file=sys.stderr)
        return 2
    literals, unset = literal_values(arguments.names)
    for name in unset:
        print(f"note: {name} is empty; its literal is not checked")
    files = evidence_files(root)
    if not files:
        print("EVIDENCE CHECK FAIL: no evidence file to check")
        return 1
    hits = scan(root, literals)
    for hit in hits:
        print(f"EVIDENCE HIT {hit}")
    if hits:
        print(f"EVIDENCE CHECK FAIL: {len(hits)} hit(s) in {len(files)} file(s)")
        return 1
    print(
        f"EVIDENCE CHECK OK: {len(files)} file(s), {len(literals)} literal(s), "
        f"{len(TOKEN_PATTERNS)} token shape(s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
