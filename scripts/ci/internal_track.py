#!/usr/bin/env python3
# Decision record (internal track mover, owner 2026-12-07):
# - Owner ruling 2026-10-26, kept: the release script (release_tracks.py, called
#   by the formal release and the nightly promotion) writes stable and nightly
#   only and never moves internal. That is why this mover is a separate script
#   and release_tracks.py gains no --internal entry.
# - Owner 2026-12-07 approved restoring the mover: internal is advanced on the
#   dev-gate side, by this script, after the gate for a push to dev succeeds.
#   .github/git-flow.json names the rule it implements,
#   tracks.internal = validated-dev-push.
# - The only write is Tracks.move("internal", ...) from release_tracks: the one
#   leased, bounded-retry tag writer. No push logic is duplicated here, stable
#   and nightly are never named as a move target, and no ref is ever deleted.
# - The candidate is a full 40-character lowercase commit SHA that the source
#   origin has and that is the head of dev or one of its ancestors. A commit
#   from another branch is refused, so a mistyped argument cannot point the
#   track off dev.
# - Only a fast-forward is a move. A candidate that equals internal, is behind
#   it, or diverges from it prints NO-PROMOTE and exits 0: a late run for an
#   older dev commit must never move the track back, and that is not an error.
# - A lost lease is recomputed from the internal value the competitor left,
#   never retried against the old target. Three passes bound contention, as in
#   Tracks.nightly. A rejection that leaves internal unchanged is a real push
#   failure and is raised as it is.
# - An internal tag that does not exist yet is created by the same call. An
#   empty lease value asks git to create the ref only when it is absent
#   (measured on git 2.53.0 against a local remote: created when missing,
#   rejected as stale when present), so it cannot overwrite an existing tag.
# - Reading the dev head and the candidate uses ls-remote and a fetch of bare
#   SHAs, so no local branch, remote-tracking ref or tag of the checkout changes.
"""Fast-forward refs/tags/internal to a validated dev commit; never writes another ref."""
from __future__ import annotations

import argparse
import os
import re
import sys

from release_tracks import TrackError, Tracks

PASSES = 3


def dev_head(tracks: Tracks) -> str:
    rows = tracks.network("ls-remote", tracks.remote, "refs/heads/dev")
    heads = [line.split()[0] for line in rows.splitlines() if line.split()[1:] == ["refs/heads/dev"]]
    if len(heads) != 1 or not re.fullmatch(r"[0-9a-f]{40}", heads[0]):
        raise TrackError("could not read one dev head from the source origin")
    return heads[0]


def require_dev_history(tracks: Tracks, candidate: str) -> None:
    head = dev_head(tracks)
    tracks.network("fetch", "--no-tags", tracks.remote, candidate, head)
    if tracks.git("rev-parse", f"{candidate}^{{commit}}") != candidate:
        raise TrackError(f"internal candidate {candidate} is not a commit")
    if not tracks.ancestor(candidate, head):
        raise TrackError(f"internal candidate {candidate} is outside dev history")


def report(sha: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"promoted={sha}\n")


def internal(tracks: Tracks, candidate: str) -> str:
    """Move internal to ``candidate`` when that is a fast-forward; return the SHA it was moved to, or ""."""

    if not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise TrackError("internal candidate must be a full commit SHA")
    require_dev_history(tracks, candidate)
    for _ in range(PASSES):
        previous, current = tracks.tag("internal")
        if current == candidate:
            print(f"NO-PROMOTE: internal already at {candidate}")
            return ""
        if current and not tracks.ancestor(current, candidate):
            print(f"NO-PROMOTE: candidate {candidate} is behind/diverges from {current}")
            return ""
        try:
            tracks.move("internal", candidate, previous)
        except TrackError:
            moved_to, _ = tracks.tag("internal")
            if moved_to == previous:
                raise
            print(f"internal changed concurrently to {moved_to or '<absent>'}; recomputing")
            continue
        report(candidate)
        return candidate
    raise TrackError(f"internal reconciliation did not converge after {PASSES} passes; rerun")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", help="Full commit SHA of the validated dev push")
    args = parser.parse_args()
    try:
        internal(Tracks(), args.candidate)
    except TrackError as exc:
        print(f"release-tracks: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
