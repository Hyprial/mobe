#!/usr/bin/env bash
# Part B of the U3 hosted-runner probe: the same cases with applications that
# carry the real signing identity (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - Part B exists so that the two things Part A cannot cover are measured:
#   the swap started by the application's own first statement in main(), and
#   the real Team ID and Gatekeeper decision accepting a bundle. With a real
#   signature no stand-in is needed and no driver exists: the installed
#   application is opened and the product does everything itself.
# - Part B runs only after the swap code is merged and two internal builds
#   with a real signature exist. Until then its result is UNKNOWN, and this
#   script says so instead of passing: it prints `RESULT part-b UNKNOWN`
#   and exits 1, because a skipped job reads as a pass to nobody and a green
#   job reads as a pass to everybody.
# - The input file is scripts/ci/u3_runner/part-b.json. Its shape:
#     {"schema": 1, "track": "internal",
#      "installed": {"version": "...", "sourceCommit": "<40 hex>",
#                    "dmg": "<file name>", "sha256": "<64 hex>"},
#      "update":    {"version": "...", "sourceCommit": "<40 hex>",
#                    "dmg": "<file name>", "sha256": "<64 hex>"}}
#   `installed` is the application a person already has, `update` the one
#   staged for it. Both `null` means not configured. Every value is public
#   release data: a version, a commit, a file name and a digest.
# - Configured means: schema 1; a known track; both entries present; each
#   commit 40 lowercase hex characters; each digest 64; each version valid
#   for the track the way the product decides (stable: dotted numbers; other
#   tracks: dotted numbers, then +g and the first seven characters of the
#   entry's own commit); and the two versions different. A file that is
#   filled in but fails one of these is refused with the reason, not run.
# - The staging step that turns two signed disk images into what the product
#   reads is not written: it can only be written against real internal
#   builds and checked by running it. A configured file therefore also ends
#   in UNKNOWN, naming that step. Nothing here pretends Part B is ready.
# - Only a GitHub-hosted Mac may run this.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

u3_hosted_only || { printf 'RESULT part-b UNKNOWN hosted runner only\n'; exit 1; }
[ -f "$here/part-b.json" ] || { printf 'RESULT part-b UNKNOWN no input file\n'; exit 1; }
uv run --no-project --python 3.12 python -I -B - "$here/part-b.json" <<'PY'
import json
import re
import sys


def unknown(reason):
    print(f"RESULT part-b UNKNOWN {reason}")
    sys.exit(1)


try:
    with open(sys.argv[1], encoding="utf-8") as stream:
        data = json.load(stream)
except (OSError, ValueError) as error:
    unknown(f"the input file cannot be read ({type(error).__name__})")
if not isinstance(data, dict) or data.get("schema") != 1:
    unknown("the input file has no schema 1 object")
track = data.get("track")
entries = [data.get("installed"), data.get("update")]
if all(entry is None for entry in entries):
    unknown("not configured: two signed internal builds are needed")
if track not in ("internal", "nightly", "stable"):
    unknown("the track is not stable, nightly or internal")
names = ("installed", "update")
for name, entry in zip(names, entries):
    if not isinstance(entry, dict):
        unknown(f"the {name} entry is missing while the other is filled in")
    commit = entry.get("sourceCommit")
    version = entry.get("version")
    digest = entry.get("sha256")
    dmg = entry.get("dmg")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        unknown(f"the {name} commit is not 40 lowercase hex characters")
    if not isinstance(version, str) or len(version) > 128:
        unknown(f"the {name} version is missing or too long")
    base = version
    if track != "stable":
        suffix = f"+g{commit[:7]}"
        if not version.endswith(suffix):
            unknown(f"the {name} version does not end in {suffix}")
        base = version[: -len(suffix)]
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)+", base):
        unknown(f"the {name} version is not a dotted number before its build suffix")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        unknown(f"the {name} digest is not 64 lowercase hex characters")
    if (
        not isinstance(dmg, str)
        or not dmg.endswith(".dmg")
        or "/" in dmg
        or dmg.startswith(".")
    ):
        unknown(f"the {name} disk image name is missing or unsafe")
if entries[0].get("version") == entries[1].get("version"):
    unknown("the installed and the update version are the same")
unknown(
    "configured, but the staging step for signed disk images is not written; "
    "it is written and checked against the two real internal builds"
)
PY
exit 1
