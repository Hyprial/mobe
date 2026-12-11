#!/usr/bin/env python3
"""Repository gate: the committed notice bundle still matches the lockfiles.

Runs offline in CI.  Any lockfile hash drift, missing or extra component,
Apache-2.0 component without a NOTICE decision, or missing/empty upstream text
is one named failure.  Regenerate on a networked development machine with
``scripts/ci/third_party_notices.py``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from third_party_notices import check_repo

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    arguments = parser.parse_args(argv)
    errors = check_repo(arguments.root)
    for error in errors:
        print(f"NOTICES {error}")
    print(f"third-party-notices: {'FAIL' if errors else 'PASS'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
