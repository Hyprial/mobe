"""Synthetic edits of the current gate.yml. Each names the verdict the proposed rule must give."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from compare import compare, verdict

base = subprocess.run(
    ["git", "-C", sys.argv[1], "show", "origin/dev:.github/workflows/gate.yml"],
    capture_output=True,
    text=True,
    check=True,
).stdout


def r(a, b, n=1):
    assert base.count(a) >= 1, a
    return base.replace(a, b, n)


def after(marker, a, b):
    i = base.index(marker)
    assert a in base[i:], a
    return base[:i] + base[i:].replace(a, b, 1)


NEW = "      - name: New check\n        run: python scripts/ci/new.py\n"


def JOB(body):
    return base.replace("\n  gate:\n", f"\n  extra:\n{body}\n  gate:\n", 1)


STEPS = "    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
C = [
    ("normal", "comment only", "# note\n" + base),
    (
        "normal",
        "new static step before the scan",
        r(
            "      - name: Structural limits\n",
            NEW + "      - name: Structural limits\n",
        ),
    ),
    ("normal", "new static step at the end", r("\n  pytest:\n", NEW + "\n  pytest:\n")),
    (
        "normal",
        "new gui-unit step",
        after("\n  gui-unit:", "    steps:\n", "    steps:\n" + NEW),
    ),
    ("normal", "new independent job", JOB(STEPS)),
    (
        "owner",
        "guard step replaced by true",
        __import__("re").sub(
            r"(      - name: Actor turn guard [^\n]*\n)        run: \|\n(?:          [^\n]*\n)+",
            r"\1        run: true\n",
            base,
        ),
    ),
    (
        "owner",
        "new gate need not tested",
        r("needs: [static, pytest,", "needs: [static, extra, pytest,"),
    ),
    (
        "owner",
        "guard step renamed",
        r("name: Actor turn guard (", "name: Actor turn guard x ("),
    ),
    (
        "owner",
        "guard mode dropped in the shard",
        r("export MOBE_TURN_GUARD=observe", "true"),
    ),
    (
        "owner",
        "step before the shard writes GITHUB_ENV",
        after(
            "\n  pytest:",
            "    steps:\n",
            "    steps:\n      - run: echo A=1 >> $GITHUB_ENV\n",
        ),
    ),
    (
        "owner",
        "new static step writes GITHUB_ENV",
        r(
            "      - name: Structural limits\n",
            "      - run: echo A=1 >> $GITHUB_ENV\n      - name: Structural limits\n",
        ),
    ),
    (
        "owner",
        "new static step calls an action",
        r(
            "      - name: Structural limits\n",
            "      - uses: someone/thing@v1\n      - name: Structural limits\n",
        ),
    ),
    ("owner", "matrix reduced", r("shard: [1, 2, 3, 4]", "shard: [1]")),
    (
        "owner",
        "pytest container",
        after(
            "\n  pytest:",
            "    runs-on: ubuntu-latest",
            "    container: x\n    runs-on: ubuntu-latest",
        ),
    ),
    (
        "owner",
        "workflow env",
        r('  NO_COLOR: "1"', '  NO_COLOR: "1"\n  PYTHONPATH: "/x"'),
    ),
    (
        "owner",
        "workflow defaults",
        r("\njobs:\n", "\ndefaults:\n  run:\n    shell: sh\njobs:\n"),
    ),
    (
        "owner",
        "trigger narrowed",
        r("types: [opened, synchronize, reopened]", "types: [opened]"),
    ),
    ("owner", "job named like a shard", JOB("    name: pytest (1)\n" + STEPS)),
    (
        "owner",
        "job name from an expression",
        JOB("    name: ${{ github.actor }}\n" + STEPS),
    ),
    (
        "owner",
        "job that can write statuses",
        JOB("    permissions:\n      statuses: write\n" + STEPS),
    ),
    ("owner", "job with write-all", JOB("    permissions: write-all\n" + STEPS)),
    (
        "owner",
        "job using secrets",
        JOB("    runs-on: x\n    steps:\n      - run: echo ${{ secrets.X }}\n"),
    ),
    (
        "owner",
        "existing static check removed",
        r(
            '      - name: Structural limits\n        run: uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/check_structural_limits.py\n',
            "",
        ),
    ),
    (
        "owner",
        "existing static check made optional",
        r(
            "      - name: Ruff\n",
            "      - name: Ruff\n        continue-on-error: true\n",
        ),
    ),
    (
        "owner",
        "static turned off",
        after(
            "\n  static:",
            "    runs-on: ubuntu-latest",
            "    if: false\n    runs-on: ubuntu-latest",
        ),
    ),
    (
        "owner",
        "gate drops pytest",
        r(
            "needs: [static, pytest, actor-turn-audit,",
            "needs: [static, actor-turn-audit,",
        ),
    ),
    (
        "owner",
        "gate stops testing pytest",
        r('          test "${PYTEST}" = success\n', ""),
    ),
    (
        "owner",
        "audit job changed",
        after("\n  actor-turn-audit:", "timeout-minutes: 10", "timeout-minutes: 11"),
    ),
    ("owner", "duplicate jobs.pytest key", base + "\n  pytest:\n" + STEPS),
    ("owner", "anchor", r('  NO_COLOR: "1"', '  NO_COLOR: &a "1"')),
    ("owner", "unparseable", base + "\n\t:"),
]
bad = 0
for want, name, t in C:
    assert t != base, name
    got = compare(base, t)
    ok = (not got) == (want == "normal")
    bad += not ok
    print(
        f"{'ok ' if ok else 'BAD'} {want:6} {name:42} {'; '.join(got) or 'normal path'}"
    )
print(f"{len(C) - bad} of {len(C)} as expected")
newer = r(
    "      - name: Structural limits\n", NEW + "      - name: Structural limits\n"
)
assert compare(base, "") and compare("", base)
assert verdict(base, base, newer)[0] == "rebase"
assert verdict(base, newer, base)[0] == "normal"
assert verdict(base, newer, newer)[0] == "normal"
print("empty file rejected; older gate asks for a rebase")
