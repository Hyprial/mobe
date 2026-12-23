# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate, architecture-review side (audit section 4.5). The
#   review runs on a trusted dev checkout; PR code is data. PR files are
#   git objects that are parsed only, never imported or run.
# - Three duties, all before the model is asked and outside the 110,000
#   handwritten budget (nothing here enters the model input):
#   1. Ledger growth: head ledger against base ledger, after translating base
#      keys through the replay symbol_mappings when a replay verified. This
#      lives here and not in the gate because only the review holds a
#      trusted replay result; without it a mechanical move would look like
#      growth and be blocked.
#   2. Trigger ("touched"): path, symbol and base-or-head reach (audit 4.1).
#      Both sides are the PR's exact base and head commits, fetched as git
#      objects into the trusted checkout (anonymous, public repository) and
#      read with ls-tree/cat-file: no checkout, nothing executed. A failed
#      fetch or a fetched commit that is not the API's SHA fails closed
#      (t1rd plan B: stacked PRs and a dev that moved on are judged on the
#      exact trees; the CLI "ledger --base-ref" reads the same objects). Both use
#      the head ledger's helpers and wiring (the head may only add rows): a
#      row that does not resolve on the head side fails; one that does not
#      resolve on the base side is reported as new in this PR.
#      Changed lines come from the patch. A product file without one (GitHub
#      omits it for large files and renames, pure renames included) counts as
#      changed in full on both sides; an added file counts its whole head
#      side, a removed one its whole base side (t2dp 2026-12-07: when unsure,
#      trigger rather than miss). A product path that is missing from the
#      tree it must be read from fails closed instead of counting as
#      untouched.
#   3. A touched PR gets its merge commit scanned with the trusted AST
#      scanner and that commit's ledger. The required gate enforces the
#      runtime guard. The review compares trusted inputs before relying on
#      that requirement. It has no dependency on the gate run or its steps.
#      Failed fetches, scan failures and changed trusted inputs fail closed.
# - A failure becomes the non-waivable review status "no-new-blocking-waits": the
#   author's /architecture-review accept cannot release it; only an owner
#   forced merge can (section 4.4). The same verdict is published as its own
#   commit status "no-new-blocking-waits" so it outlives edited PR text.
# - An override row may arrive in the PR's own diff (t1rd 2026-12-07). Any
#   override row that is new against the base is put first in the review
#   report and in the status description as OWNER_CONFIRM. All gh operations
#   use the owner account, so no technical check can tell the owner from
#   another session; the rule is a convention: whoever sees the mark stops and
#   hands the merge to the owner (AGENTS.md, PR body known limits).
"""Actor turn wait check for the architecture review (trigger, ledger growth and trusted merge scan)."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from scripts.ci import actor_turn_waits as ledger_rules
from scripts.ci import actor_turn_waits_ast as scanner

CONTEXT = "no-new-blocking-waits"
OWNER_CONFIRM = "需 owner 确认"
TRIGGER_PATHS = (
    "src/mobe/*/cell_actor/*",
    "src/mobe/core/engine/*",
    ledger_rules.LEDGER,
    "scripts/ci/actor_turn_waits*.py",
    "scripts/ci/architecture_review_actor.py",
    "tests/support/turn_guard/*",
    ".github/workflows/gate.yml",
)
TRUSTED_INPUTS = (
    ".github/workflows/gate.yml",
    "scripts/ci/actor_turn_waits.py",
    "scripts/ci/actor_turn_waits_ast.py",
    "tests/support/turn_guard/__init__.py",
    "tests/support/turn_guard/plugin.py",
    "src/mobe/core/engine/turn_observer/__init__.py",
)
NO_REQUIRED_GATE = "no required gate runs for this base"
STALE = "trusted actor turn inputs changed; rebase onto current dev and rerun the gate"
GATE_WORKFLOW = ".github/workflows/gate.yml"
OWNER_HINT = "gate protected parts changed by this PR; owner merge required"
REBASE_HINT = "gate.yml is older than dev; rebase and rerun the gate"
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class StaleInputs(Exception):
    """The merge tree carries actor turn inputs that differ from the trusted checkout."""

    def __init__(self, paths: list[str], merge: str, base: str) -> None:
        self.reason = REBASE_HINT if paths == [GATE_WORKFLOW] else STALE
        super().__init__(f"Trusted actor turn inputs changed: {', '.join(paths)} (merge {merge}, base {base}); "
                         "rebase onto current dev and rerun the gate")


class ProtectedGateChange(Exception):
    """The PR changes a part of gate.yml that only the owner may merge."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__(f"{OWNER_HINT}: {'; '.join(reasons)}")


@dataclass
class Verdict:
    touched: bool = False
    reason: str = ""
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)

    def mark(self) -> str:
        return f"{OWNER_CONFIRM}：本 PR 新增 {len(self.overrides)} 个 override 行" if self.overrides else ""

    def line(self) -> str:
        if self.problems:
            text = f"actor turn：失败（{len(self.problems)} 项）"
        else:
            text = "actor turn：通过" if self.touched else "actor turn：未触及"
        return f"{self.mark()}；{text}" if self.overrides else text

    def report(self) -> dict:
        summary = ("Blocking waits inside actor turns grew or could not be verified. "
                   "Only an owner forced merge with a ledger override row releases this.")
        findings = [f"{self.mark()}: {row}" for row in self.overrides] + self.problems
        return {"status": CONTEXT, "summary": f"{self.mark()}. {summary}" if self.overrides else summary,
                "findings": findings[:10]}

    def status(self) -> tuple[str, str]:
        prefix = f"{OWNER_CONFIRM}; " if self.overrides else ""
        if self.problems:
            detail = self.reason or f"first: {self.problems[0]}"
            return "failure", f"{prefix}{len(self.problems)} problem(s); {detail}"[:140]
        return "success", prefix + ("touched; ledger and scan passed; guard enforced by gate" if self.touched else "未触及")


def changed_lines(patch: str) -> tuple[set[int], set[int]]:
    """Return (old line numbers removed, new line numbers added) of a unified patch."""

    old, new, old_at, new_at = set(), set(), 0, 0
    for line in patch.split("\n"):
        if match := HUNK.match(line):
            old_at, new_at = int(match[1]), int(match[2])
        elif line.startswith("+"):
            new.add(new_at)
            new_at += 1
        elif line.startswith("-"):
            old.add(old_at)
            old_at += 1
        elif not line.startswith("\\"):
            old_at += 1
            new_at += 1
    return old, new


def functions_at(index: scanner.Index, path: str, lines: set[int]) -> set[str]:
    out = set()
    if not lines or not path.endswith(".py") or not path.startswith(scanner.PRODUCT):
        return out
    for function in index.by_module.get(scanner.module_of(path), []):
        node = function.node
        start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
        if any(start <= line <= node.end_lineno for line in lines):
            out.add(function.key)
    return out


def watched(index: scanner.Index, result: scanner.Scan, helpers: list[str], wiring: list[dict]) -> set[str]:
    """Function keys whose change counts as touching actor code on one side."""

    keys = set().union(*result.reach.values()) if result.reach else set()
    for row in wiring:
        if row["kind"] in ("executor", "callback"):
            keys.add(row["target"])
        elif row["target"] in index.classes:
            module, _, qual = row["target"].partition(":")
            keys.update(f.key for f in index.by_module.get(module, []) if f.qual.startswith(qual + "."))
    names = [pattern.rsplit(".", 1)[-1] for pattern in helpers]
    keys.update(f.key for f in index.functions.values() if any(fnmatch.fnmatchcase(f.node.name, n) for n in names))
    return keys


def entry_paths(result: scanner.Scan) -> set[str]:
    return {entry.path for entry in result.entries} | {
        handler.path for entry in result.entries for handler in entry.handlers}


class Objects:
    """Exact base and head trees from git objects fetched into the trusted checkout (t1rd plan B)."""

    def __init__(self, root: Path, remote: str) -> None:
        self.root, self.remote = root, remote

    def git(self, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-c", "credential.helper=", *args], cwd=self.root, input=data,
                              capture_output=True, check=False, timeout=600)

    def fetch(self, shas: list[str]) -> None:
        for sha in shas:
            if not ledger_rules.SHA.fullmatch(sha or "") or set(sha) == {"0"}:
                raise ValueError(f"not a full commit SHA: {sha!r}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            options = ("--depth=1",)
        else:
            if all(self.has_commit(sha) for sha in shas):
                return
            options = ("--refmap=", "--no-prune", "--no-recurse-submodules")
        fetched = self.git("fetch", "--no-tags", *options, self.remote, *shas)
        if fetched.returncode != 0:
            raise ValueError(f"git fetch of {', '.join(shas)} failed: {fetched.stderr.decode()[-200:]}")
        for sha in shas:
            if not self.has_commit(sha):
                raise ValueError(f"fetched commit does not match {sha}")

    def has_commit(self, sha: str) -> bool:
        found = self.git("rev-parse", "--verify", "--end-of-options", f"{sha}^{{commit}}")
        return found.returncode == 0 and found.stdout.decode().strip() == sha

    def sources(self, sha: str) -> dict[str, str]:
        listed = self.git("ls-tree", "-r", "-z", "--name-only", sha, "--", "src/mobe")
        if listed.returncode != 0:
            raise ValueError(f"cannot list src/mobe at {sha}")
        names = [name for name in listed.stdout.decode().split("\0") if name.endswith(".py")]
        batch = self.git("cat-file", "--batch", data="".join(f"{sha}:{name}\n" for name in names).encode())
        out, position, data = {}, 0, batch.stdout
        for name in names:
            newline = data.index(b"\n", position)
            header = data[position:newline].split()
            if len(header) != 3:
                raise ValueError(f"cannot read {name} at {sha}")
            size = int(header[2])
            out[name] = data[newline + 1:newline + 1 + size].decode("utf-8")
            position = newline + 2 + size
        return out

    def ledger(self, sha: str) -> bytes | None:
        shown = self.git("show", f"{sha}:{ledger_rules.LEDGER}")
        if shown.returncode == 0:
            return shown.stdout
        if self.git("cat-file", "-e", f"{sha}:{ledger_rules.LEDGER}").returncode != 0:
            return None
        raise ValueError(f"cannot read {ledger_rules.LEDGER} at {sha}")


def whole_file(sources: dict[str, str], path: str, side: str, verdict: Verdict) -> set[int]:
    """Every line of one side of a file, or nothing (and a problem) when that side's tree lacks it."""

    if not path.startswith(scanner.PRODUCT) or not path.endswith(".py"):
        return set()
    if path not in sources:
        verdict.problems.append(f"fail closed: {path} is missing from the {side} tree")
        return set()
    return set(range(1, sources[path].count("\n") + 2))


def trigger(base: dict[str, str], head: dict[str, str], files: list[dict], ledger: dict,
            verdict: Verdict) -> None:
    """Decide whether the PR touches actor code; record head-side unresolved rows as problems."""

    paths = {path for file in files for path in (file["filename"], file.get("previous_filename")) if path}
    hits = sorted(path for path in paths if any(fnmatch.fnmatchcase(path, glob) for glob in TRIGGER_PATHS))
    product = [file for file in files if any(
        path and path.startswith(scanner.PRODUCT) and path.endswith(".py")
        for path in (file["filename"], file.get("previous_filename")))]
    if not hits and not product:
        return
    helpers, wiring = ledger_rules.ledger_inputs(ledger)
    sides = {}
    for side, sources in (("base", base), ("head", head)):
        index = scanner.Index.build(sources)
        result = scanner.scan(sources, helpers, wiring)
        sides[side] = (index, result, watched(index, result, helpers, wiring))
        if side == "head":
            verdict.problems.extend(f"head: {item}" for item in result.unresolved)
            verdict.problems.extend(f"head parse error: {item}" for item in result.errors)
        else:
            verdict.notes.extend(f"base: new in this PR: {item}" for item in result.unresolved)
    union = sides["base"][2] | sides["head"][2]
    hits.extend(sorted(paths & (entry_paths(sides["base"][1]) | entry_paths(sides["head"][1]))))
    for file in product:
        path, before = file["filename"], file.get("previous_filename") or file["filename"]
        old, new = changed_lines(file.get("patch") or "")
        patchless = not file.get("patch")
        if file["status"] != "removed" and (patchless or file["status"] == "added"):
            new = whole_file(head, path, "head", verdict)
        if file["status"] != "added" and (patchless or file["status"] == "removed"):
            old = whole_file(base, before, "base", verdict)
        changed = functions_at(sides["head"][0], path, new) | functions_at(sides["base"][0], before, old)
        hits.extend(sorted(changed & union))
    if hits:
        verdict.touched = True
        verdict.notes.append("touched by: " + ", ".join(dict.fromkeys(hits)))


def growth(base_ledger: dict | None, head_bytes: bytes, head_ledger: dict, base_ref: str,
           mappings: list[dict], head_paths: set[str]) -> list[str]:
    if base_ledger is None:
        return ledger_rules.first_seed(head_bytes, allowed=True, base_branch=base_ref)
    moved = ledger_rules.translate(base_ledger, mappings, ledger_rules.module_path_resolver(head_paths))
    return ledger_rules.compare_ledgers(moved, head_ledger)


def new_overrides(base_ledger: dict | None, head_ledger: dict) -> list[str]:
    before = {(ledger_rules.site_key(row), json.dumps(row["override"], sort_keys=True))
              for row in (base_ledger or {"sites": []})["sites"] if row["override"]}
    return [f"{ledger_rules.label(ledger_rules.site_key(row))} (PR #{row['override']['pr']}: "
            f"{row['override']['reason']})" for row in head_ledger["sites"] if row["override"]
            and (ledger_rules.site_key(row), json.dumps(row["override"], sort_keys=True)) not in before]


def scan_merge(objects: Objects, merge: str, verdict: Verdict) -> None:
    merge_bytes = objects.ledger(merge)
    if merge_bytes is None:
        raise ValueError(f"{ledger_rules.LEDGER} is missing from the merge tree")
    merge_ledger = ledger_rules.validate(json.loads(merge_bytes))
    result, elapsed = ledger_rules.run_scan(objects.sources(merge), merge_ledger)
    verdict.problems.extend(f"merge: {problem}" for problem in ledger_rules.compare_ast(result, merge_ledger))
    verdict.notes.append(f"merge actor turn scan: {elapsed:.2f} s")


def check(pull: dict, files: list[dict], mappings: list[dict], *, objects, root: Path,
          required_gate: bool, check_inputs: Callable[[dict], None]) -> Verdict:
    """Run the whole actor turn check for one PR; never raises for PR data problems."""

    verdict = Verdict()
    head_sha, base_sha = pull["head"]["sha"], pull["base"]["sha"]
    try:
        objects.fetch([base_sha, head_sha])
        head_bytes, base_bytes = objects.ledger(head_sha), objects.ledger(base_sha)
        if head_bytes is None:
            if any(ledger_rules.LEDGER in (f["filename"], f.get("previous_filename")) for f in files):
                raise ValueError(f"{ledger_rules.LEDGER} is removed or renamed by this PR")
            head_bytes = (root / ledger_rules.LEDGER).read_bytes()
            base_bytes = head_bytes
            verdict.notes.append("head predates the ledger; the trusted checkout ledger is used for both sides")
        head_ledger = ledger_rules.validate(json.loads(head_bytes))
        base_ledger = None if base_bytes is None else ledger_rules.validate(json.loads(base_bytes))
        base, head = objects.sources(base_sha), objects.sources(head_sha)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        verdict.problems.append(f"fail closed: {error}")
        return verdict
    except Exception as error:
        verdict.problems.append(f"fail closed: {type(error).__name__}")
        return verdict
    verdict.overrides = new_overrides(base_ledger, head_ledger)
    verdict.problems.extend(growth(base_ledger, head_bytes, head_ledger, pull["base"].get("ref"),
                                   mappings, set(head)))
    trigger(base, head, files, head_ledger, verdict)
    if verdict.touched:
        try:
            merge = pull.get("merge_commit_sha")
            if not isinstance(merge, str):
                raise ValueError("missing merge commit SHA")
            objects.fetch([merge])
            scan_merge(objects, merge, verdict)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
            verdict.problems.append(f"fail closed: {error}")
        except Exception as error:
            verdict.problems.append(f"fail closed: {type(error).__name__}")
        if not required_gate:
            verdict.reason = NO_REQUIRED_GATE
            verdict.problems.append(NO_REQUIRED_GATE)
        else:
            try:
                check_inputs(pull)
            except StaleInputs as stale:
                verdict.reason = stale.reason
                verdict.problems.insert(0, str(stale))
            except ProtectedGateChange as protected:
                verdict.reason = OWNER_HINT
                verdict.problems[:0] = [f"{OWNER_HINT}: {reason}" for reason in protected.reasons]
            except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
                verdict.problems.append(f"fail closed: {error}")
            except Exception as error:
                verdict.problems.append(f"fail closed: {type(error).__name__}")
    verdict.notes.append(f"base {base_sha} head {head_sha} ledger digest "
                         + hashlib.sha256(head_bytes).hexdigest()[:12])
    return verdict
