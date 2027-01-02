"""Opt-in isolated connector trial. Refuses unpinned hc or a nonisolated home."""

import argparse
import os
from pathlib import Path
import sys


def main():
    if not __debug__ or os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise SystemExit("Require isolation and enabled assertions")
    if sys.argv[1:] in (["--worker"], ["--signed-worker"]):
        sys.path.insert(0, str(Path(__file__).resolve().parents[5]))
        from tests.daemon.harnesses.external.trial.driver import child

        child(signed=sys.argv[1] == "--signed-worker")
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument(
        "--case", choices=("pair", "handover", "interrupted", "reselect", "expiry", "installation", "all"), default="all"
    )
    parser.add_argument("--catalog-out", type=Path)
    options = parser.parse_args()
    if options.catalog_out and options.case != "installation":
        parser.error("--catalog-out requires --case installation")
    os.umask(0o077)
    from .driver import run
    from .cases import pair, handover, interrupted, reselect, expiry

    for scenario in (pair, handover, interrupted, reselect, expiry):
        if options.case in ("all", scenario.__name__):
            run(scenario, options.archive, interrupt_inventory=scenario in (interrupted, reselect))

    if options.case in ("all", "installation"):
        from .installation import exercise

        exercise(options.archive, options.catalog_out)


if __name__ == "__main__":
    main()
