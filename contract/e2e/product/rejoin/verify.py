"""F08.03 obtains new temporary participants on each run and retains the original member's home."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys


def main():
    if os.getenv("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    product = Path(__file__).resolve().parents[1]
    helpers = runpy.run_path(str(product / "_local_members.py"))
    actors = runpy.run_path(str(product / "roles" / "verify.py"))
    groups = runpy.run_path(str(product / "removal" / "verify.py"))
    with helpers["members"]() as lab:
        case = actors["participants"](lab, helpers["ORG"])
        groups["prepare"](lab, helpers["ORG"], case)
        return subprocess.run(
            ["node", "gui/tests/acceptance/product/rejoin/verify.mjs"],
            cwd=helpers["ROOT"], input=json.dumps(case), text=True, timeout=540,
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print("F08.03 prerequisites", type(error).__name__, file=sys.stderr)
        sys.exit(2)
