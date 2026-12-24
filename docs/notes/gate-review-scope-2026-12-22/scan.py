"""Trusted (dev) wait scanner over the exact merge tree of a PR, read as git objects. Args: trusted dir, repo, sha..."""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from scripts.ci import actor_turn_waits as rules, architecture_review_actor as actor

objects = actor.Objects(Path(sys.argv[2]), "unused")
for sha in sys.argv[3:]:
    t = time.monotonic()
    ledger = rules.validate(json.loads(objects.ledger(sha)))
    src = objects.sources(sha)
    read = time.monotonic() - t
    result, took = rules.run_scan(src, ledger)
    print(
        sha[:10],
        "files",
        len(src),
        f"read {read:.1f}s scan {took:.1f}s",
        "problems",
        rules.compare_ast(result, ledger),
    )
