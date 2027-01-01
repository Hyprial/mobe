"""F04.02 desktop evidence. A real paired phone and re-pairing are assessed separately under #3182."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from ..account_change.run import observe
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from account_change.run import observe


CHECKS = ("action", "outcome", "recovery")


def verdict(proof, grants, attempts):
    def verified(*fields):
        return all(proof.get(field) is True for field in fields)

    result = dict.fromkeys(CHECKS, "BLOCKED")
    if not verified("prepared") or grants[:1] != [(1, 0)]:
        return result
    if proof.get("noDuplicate") is False or proof.get("noWrites") is False:
        result["recovery"] = "FAIL"
    if not verified("confirmed"):
        if proof.get("assertion") or proof.get("timeout"):
            result["action"] = "FAIL"
        return result
    result["action"] = "PASS"
    if not verified("private") or grants != [(1, 0), (2, 0)] or attempts != 2:
        if proof.get("assertion") or proof.get("timeout") or len(grants) >= 2 or attempts > 2:
            result["outcome"] = "FAIL"
        return result
    if not verified("restored", "sameDevice", "history"):
        result["outcome"] = "FAIL"
        return result
    result["outcome"] = "PASS"
    if not verified("committed", "lost", "held", "checked"):
        if verified("committed", "lost") and proof.get("protected") is False:
            result["recovery"] = "FAIL"
        return result
    safe = verified("protected", "noDuplicate", "noWrites", "welcome", "refreshed", "reconciled")
    result["recovery"] = "PASS" if safe else "FAIL"
    return result


def exercise():
    proof, grants, attempts = observe("logout")
    checks = verdict(proof, grants, attempts)
    site = proof.get("failureSite")
    if isinstance(site, str) and re.fullmatch(r"(?:workspace|change|session|confirm|receipt)\.mjs:\d+:\d+", site):
        print("F04.02 stopped at", site)
    flags = (
        "prepared", "confirmed", "private", "restored", "sameDevice", "history",
        "committed", "lost", "held", "protected", "checked", "noDuplicate", "noWrites",
        "welcome", "refreshed", "reconciled", "assertion", "timeout", "interrupted",
    )
    print("F04.02 desktop", {name: proof.get(name) is True for name in flags})
    if checks["outcome"] == "PASS":
        print("F04.02 desktop outcome PASS, phone access and re-pairing BLOCKED pending #3182")
        checks["outcome"] = "BLOCKED"
    return checks


def main():
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    if job["cases"] != {"F04.02": list(CHECKS)}:
        raise ValueError("unexpected assertion list")
    response = {key: job[key] for key in ("token", "sha", "batch")}
    try:
        checks = exercise()
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print("F04.02 desktop", type(error).__name__)
        checks = dict.fromkeys(CHECKS, "BLOCKED")
    response["results"] = {"F04.02": checks}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(response, stream)


if __name__ == "__main__":
    main()
