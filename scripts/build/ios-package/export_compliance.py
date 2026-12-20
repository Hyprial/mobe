"""Write or check the export-compliance keys app-store.sh declares in an iOS Info.plist.

Decisions (owner approved, 2026-12-20):
- Basis: the owner answered the App Store Connect export-compliance
  questionnaire for build 0.5.6 (1.1) on 2026-12-20: the app uses encryption,
  only standard algorithms (WireGuard ChaCha20-Poly1305 and Curve25519, none
  proprietary), and it is not distributed in France (France = No). Apple
  showed no Info.plist text; the build metadata it recorded reads "App
  使用非豁免类加密 否" (uses non-exempt encryption: No), status Testing.
- So the bundle declares ITSAppUsesNonExemptEncryption as boolean false and
  no ITSEncryptionExportComplianceCode, matching that recorded result, so
  later uploads skip the questionnaire.
- EXPORT_COMPLIANCE is the one declaration of the keys; the build writes and
  the check compares this same value, so they cannot drift.
- Every declared key must be present with the declared value and type; extra
  keys in the Info.plist are not this check's concern. An empty declaration
  fails, so removing the keys cannot pass silently.
- --apply writes the keys with plistlib (app-store.sh, so the build needs no
  plutil for them and the tests run on any host); --check compares (mobile-guard).
- Exit 0 on success, 1 on a mismatch, 2 on bad input; findings go to stderr.
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

EXPORT_COMPLIANCE: dict[str, object] = {"ITSAppUsesNonExemptEncryption": False}


def declared_keys() -> dict[str, object]:
    if not EXPORT_COMPLIANCE:
        raise ValueError("EXPORT_COMPLIANCE must not be empty")
    return dict(EXPORT_COMPLIANCE)


def mismatches(info: dict[str, object], keys: dict[str, object]) -> list[str]:
    found = []
    for key, expected in keys.items():
        if key not in info:
            found.append(f"{key}: missing, expected {expected!r}")
        elif type(info[key]) is not type(expected) or info[key] != expected:
            found.append(f"{key}: {info[key]!r}, expected {expected!r}")
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("--apply", "--check"):
        print("usage: export_compliance.py --apply|--check <Info.plist>", file=sys.stderr)
        return 2
    path = Path(argv[1])
    try:
        keys = declared_keys()
        info = plistlib.loads(path.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException) as exc:
        print(f"export compliance: {exc}", file=sys.stderr)
        return 2
    if argv[0] == "--apply":
        info.update(keys)
        path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML))
        return 0
    found = mismatches(info, keys)
    for line in found:
        print(f"export compliance: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
