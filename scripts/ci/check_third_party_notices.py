#!/usr/bin/env python3
"""Repository gate: the committed notice bundle still matches the lockfiles.

Runs offline in CI.  Any lockfile hash drift, missing or extra component,
Apache-2.0 component without a NOTICE decision, or missing/empty upstream text
is one named failure.  Regenerate on a networked development machine with
``scripts/ci/third_party_notices.py``.

``--go-modules`` additionally lists the sidecar's modules for every published
target with ``go list`` (no compiling) and requires each one in the record of
its platform, so sidecar code that starts using an already locked module on
another platform is caught without regenerating.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from third_party_collectors import PUBLISHED_GO_TARGETS, SIDECAR, list_go_modules
from third_party_notices import check_repo, go_platform_record

ROOT = Path(__file__).resolve().parents[2]


def check_go_listing(root: Path) -> list[str]:
    """Modules that a published build links but its platform does not record."""

    record = go_platform_record(root)["platforms"]
    errors: dict[str, None] = {}
    for target in PUBLISHED_GO_TARGETS:
        platform = target[0]
        for path, module in sorted(list_go_modules(root / SIDECAR, target).items()):
            if f"{path}@{module['Version']}" not in record.get(platform, ()):
                errors[f"{platform}: Go module {path} {module['Version']} has no notice entry"] = None
    return list(errors)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--go-modules", action="store_true", help="also list the sidecar's modules (needs Go)")
    arguments = parser.parse_args(argv)
    errors = check_repo(arguments.root)
    if arguments.go_modules and not errors:
        errors = check_go_listing(arguments.root)
    for error in errors:
        print(f"NOTICES {error}")
    print(f"third-party-notices: {'FAIL' if errors else 'PASS'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
