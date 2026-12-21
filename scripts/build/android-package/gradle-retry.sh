#!/bin/bash
# Run one Gradle command and retry it only when a dependency download failed.
# Decisions (#1605, 2026-12-21):
# - Release run 50721547119 lost its Android part because Gradle could not fetch
#   the org.jetbrains.kotlin.android plugin once; one failed platform holds back
#   the whole five-platform release.
# - A failed run is retried only when its output names an unresolved or
#   undownloaded dependency and shows no compile, lint or test failure. Any other
#   failure ends at once with Gradle's own exit code.
# - At most 3 attempts, waiting 20 and then 60 seconds. A dependency that really
#   does not exist therefore still fails, after the third attempt.
# - A retry adds --refresh-dependencies, so a cached "not found" answer is asked
#   again. Versions stay pinned by the build files.
# - MOBE_ANDROID_GRADLE_RETRY_DELAYS replaces the two waits (tests use "0 0").
# Usage: gradle-retry.sh <log file> <gradle> [arguments...]
set -euo pipefail

if (( $# < 2 )); then
    echo "usage: gradle-retry.sh <log file> <gradle> [arguments...]" >&2
    exit 2
fi
LOG="$1"
shift
read -r -a DELAYS <<< "${MOBE_ANDROID_GRADLE_RETRY_DELAYS:-20 60}"

DOWNLOAD_FAILURE='could not resolve plugin artifact|Could not resolve |Could not (GET|HEAD) |Could not download '
BUILD_FAILURE='^e: |error: |Compilation error|Compilation failed|Lint found errors|There were failing tests'

attempt=1
refresh=()
while :; do
    rc=0
    "$@" ${refresh[@]+"${refresh[@]}"} 2>&1 | tee "$LOG" || rc="${PIPESTATUS[0]}"
    if (( rc == 0 )); then exit 0; fi
    if ! grep -qE "$DOWNLOAD_FAILURE" "$LOG" || grep -qE "$BUILD_FAILURE" "$LOG"; then
        exit "$rc"
    fi
    if (( attempt > ${#DELAYS[@]} )); then
        echo "gradle-retry: dependency download still failing after $attempt attempts" >&2
        exit "$rc"
    fi
    delay="${DELAYS[$((attempt - 1))]}"
    echo "gradle-retry: dependency download failed on attempt $attempt; retrying in ${delay}s" >&2
    sleep "$delay"
    attempt=$((attempt + 1))
    refresh=(--refresh-dependencies)
done
