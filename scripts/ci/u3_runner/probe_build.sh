#!/usr/bin/env bash
# Build the driver of the U3 hosted-runner probe (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The driver is the unit-test binary of the launcher crate, built in the
#   test profile. It is built and never run here: it is copied to one place
#   and the cases start it. Test code is compiled into a test binary only and
#   is never part of an application: the application build does not compile
#   the launcher crate with the test configuration.
# - The launcher crate is its own Cargo workspace with its own lock file, so
#   this build touches no file of the application build and runs offline
#   against the locked versions.
# - The binary is found through Cargo's JSON messages (the artifact whose
#   profile is the test profile and whose target is the library unit tests),
#   not by guessing a file name with a hash in it.
# - Only a GitHub-hosted Mac may run this.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

fail() { printf 'U3_PROBE_BUILD_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
[ -n "${GITHUB_WORKSPACE:-}" ] || fail "no checkout"
cd "$GITHUB_WORKSPACE" || fail "no checkout"

/bin/mkdir -p "$U3_ROOT"
/bin/chmod 700 "$U3_ROOT"

cargo test --locked --manifest-path clients/native/Cargo.toml -p mobe-shell-launcher --lib --no-run \
    --message-format=json >"$U3_ROOT/probe-build.jsonl" 2>"$U3_ROOT/probe-build.stderr" ||
    fail "the driver did not compile"

uv run --no-project --python 3.12 python -I -B - "$U3_ROOT/probe-build.jsonl" <<'PY' >"$U3_ROOT/probe-path.txt"
import json
import sys

found = []
with open(sys.argv[1], encoding="utf-8") as stream:
    for line in stream:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("reason") != "compiler-artifact":
            continue
        if not message.get("profile", {}).get("test"):
            continue
        target = message.get("target", {})
        if target.get("name") != "mobe_shell_launcher" or target.get("kind") != ["lib"]:
            continue
        executable = message.get("executable")
        if executable:
            found.append(executable)
if len(found) != 1:
    sys.exit(1)
print(found[0])
PY
[ -s "$U3_ROOT/probe-path.txt" ] || fail "the driver binary was not named exactly once"
probe="$(cat "$U3_ROOT/probe-path.txt")"
[ -x "$probe" ] || fail "the driver binary is not executable"

/bin/cp "$probe" "$U3_ROOT/probe-driver"
/bin/chmod 700 "$U3_ROOT/probe-driver"
"$U3_ROOT/probe-driver" --list --ignored --format terse >"$U3_ROOT/probe-list.txt" 2>&1 ||
    fail "the driver could not list ignored tests"
count="$(/usr/bin/grep -Fxc 'app_update::runner_probe::hosted_runner_swaps_a_real_bundle: test' "$U3_ROOT/probe-list.txt" || true)"
lines="$(/usr/bin/grep -c . "$U3_ROOT/probe-list.txt" || true)"
[ "$count" = 1 ] || fail "the probe test is not exactly one ignored test of the driver: found=${count:-0} lines=${lines:-0}"
[ "$lines" = 1 ] || fail "the driver lists more than the probe test as ignored: lines=$lines"
printf 'U3_PROBE_BUILD_OK ignored-tests=%s probe=1\n' "$lines"
