"""Run compare() over every first-parent gate.yml change on dev, the #1775 head, and synthetic tampering."""

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from compare import compare

REPO = sys.argv[1]
G = ".github/workflows/gate.yml"


def git(*a):
    return subprocess.run(
        ["git", "-C", REPO, *a], capture_output=True, text=True, check=True
    ).stdout


commits = git("log", "--first-parent", "--format=%h", "origin/dev", "--", G).split()
passed = judged = 0
for c in commits:
    try:
        old = git("show", f"{c}^1:{G}")
    except subprocess.CalledProcessError:
        continue
    r = compare(old, git("show", f"{c}:{G}"))
    judged += 1
    passed += not r
    title = git("log", "-1", "--format=%ad %s", "--date=short", c).strip()
    title = re.sub(r"Merge pull request (#\d+) from [^/\s]+/", r"\1 ", title)
    print(f"{c} {title[:70]:72} {'OWNER: ' + '; '.join(r) if r else 'NORMAL'}")
print(f"normal path: {passed} of {judged}")
