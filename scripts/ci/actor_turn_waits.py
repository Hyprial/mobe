# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate (owner 2026-12-07; t1rd: hard block, no switch).
#   This file owns the only-out ledger scripts/ci/actor-turn-waits-baseline.json
#   and every comparison against it; actor_turn_waits_ast.py owns the scan.
# - Ledger rows are keyed by (source, actor, path, function, primitive), never
#   by line. "ast" rows carry the number of matching calls; "runtime" rows
#   come from the turn guard and carry no count because hits depend on which
#   tests a shard selected.
# - Three comparisons, each fails closed:
#   1. ast: findings on the scanned tree against the ledger's ast rows. A new
#      key or a higher count fails; a row the tree no longer produces (or a
#      lower count) fails too, so a fix must delete or lower its row in the
#      same PR. A wiring or helper row that does not resolve on the scanned
#      tree fails (no silent "no edge"); so does a parse error.
#   2. runtime: aggregated guard reports against the ledger's runtime rows. A
#      new key fails; a row nobody hit is only listed, because shards and
#      selected plans do not run every test.
#   3. ledger: head ledger against the base ledger read with git show from a
#      full 40-hex base. Rows may only leave or shrink; helpers and wiring may
#      only grow. Base keys are first translated through replay
#      symbol_mappings, so a verified mechanical move is not growth. An
#      override row is listed but the comparison still fails: the owner's
#      forced merge is the only release. A base without a ledger is allowed
#      once, only with --allow-first-seed, a dev or main base and the pinned
#      SHA-256 of the seeded file.
# - The first seed carries the runtime rows of the full guarded run as well
#   as the AST rows (t2dp 2026-12-07). The PR that wires the gate, the review
#   hook and the dev push audit leaves the ledger untouched: its merge push is
#   the first one the audit sees with a ledger on both sides, and growth there
#   would need an actor-turn-waits success that the review on dev cannot
#   publish before that merge, so the audit would fail closed.
# - Base-side wiring rows that do not resolve on the base tree are not
#   failures: the trigger uses base and head reach as a union, so a row added
#   by this PR is recorded as new on the base side. Only the head side must
#   resolve.
# - Runtime actor names are folded onto the most specific ActorSpec name
#   pattern from the scan (org-cell-3f2a -> org-cell-*); a name no pattern
#   matches falls back to masking hex and digit runs.
# - aggregate does not check the report format. Its only input is the
#   turn-waits-*.json the same gate job's turn guard wrote with this commit's
#   code (format 1, sites a list), so such a check is unreachable and was
#   removed (owner: no defensive code; found by the mutation check of the
#   2026-12-07 rebase onto the merged runtime guard).
"""Only-out ledger and comparisons for blocking waits inside actor turns."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import actor_turn_waits_ast as scanner  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LEDGER = "scripts/ci/actor-turn-waits-baseline.json"
FIRST_SEED_SHA256 = "847a14a1a8ca9e67ca8bb76f84bd6955c8ce875b1ef9535cd1b8b71cdea08124"
SEED_BRANCHES = frozenset({"dev", "main"})
SHA = re.compile(r"[0-9a-f]{40}")
SOURCES = ("ast", "runtime")
KINDS = ("executor", "receiver", "callback")
MIN_REASON = 10


class LedgerError(ValueError):
    """The ledger or its base cannot be read or does not hold its shape."""


def site_key(row: dict) -> tuple[str, str, str, str, str]:
    return (row["source"], row["actor"], row["path"], row["function"], row["primitive"])


def wiring_key(row: dict) -> tuple[str, str, str, str]:
    return (row["kind"], row.get("module", ""), row.get("spelling", ""), row["target"])


def _reason(value: object, where: str) -> None:
    if not isinstance(value, str) or len(value.strip()) < MIN_REASON:
        raise LedgerError(f"{where}: reason must have at least {MIN_REASON} characters")


def _override(value: object, where: str) -> None:
    if value is None:
        return
    if not isinstance(value, dict) or set(value) != {"pr", "head", "reason", "approvedBy"}:
        raise LedgerError(f"{where}: override needs exactly pr, head, reason, approvedBy")
    if not isinstance(value["pr"], int) or isinstance(value["pr"], bool) or value["pr"] <= 0:
        raise LedgerError(f"{where}: override pr must be a PR number")
    if not isinstance(value["head"], str) or not SHA.fullmatch(value["head"]):
        raise LedgerError(f"{where}: override head must be a full 40-hex SHA")
    if value["approvedBy"] != "owner":
        raise LedgerError(f"{where}: override approvedBy must be owner")
    _reason(value["reason"], f"{where} override")


def validate(ledger: object) -> dict:
    """Return ``ledger`` when it holds the version 1 shape, else raise LedgerError."""

    if not isinstance(ledger, dict) or set(ledger) != {"version", "policy", "helpers", "wiring", "sites"}:
        raise LedgerError("ledger needs exactly version, policy, helpers, wiring, sites")
    if ledger["version"] != 1 or not isinstance(ledger["policy"], str) or not ledger["policy"].strip():
        raise LedgerError("ledger version must be 1 with a policy text")
    seen: set = set()
    for number, row in enumerate(ledger["helpers"]):
        where = f"helpers[{number}]"
        if not isinstance(row, dict) or set(row) != {"pattern", "reason"} or not isinstance(row["pattern"], str):
            raise LedgerError(f"{where}: needs pattern and reason")
        if not row["pattern"].strip() or row["pattern"] in seen:
            raise LedgerError(f"{where}: empty or duplicate pattern")
        seen.add(row["pattern"])
        _reason(row["reason"], where)
    seen = set()
    for number, row in enumerate(ledger["wiring"]):
        where = f"wiring[{number}]"
        fields = {"kind", "target", "reason"} if isinstance(row, dict) and row.get("kind") == "executor" else {
            "kind", "module", "spelling", "target", "reason"}
        if not isinstance(row, dict) or set(row) != fields or row["kind"] not in KINDS:
            raise LedgerError(f"{where}: needs {', '.join(sorted(fields))} with a known kind")
        if not all(isinstance(row[name], str) and row[name] for name in fields - {"reason"}):
            raise LedgerError(f"{where}: empty field")
        if wiring_key(row) in seen:
            raise LedgerError(f"{where}: duplicate row")
        seen.add(wiring_key(row))
        _reason(row["reason"], where)
    seen = set()
    fields = {"source", "actor", "path", "function", "primitive", "bounded", "count", "reason", "override"}
    for number, row in enumerate(ledger["sites"]):
        where = f"sites[{number}]"
        if not isinstance(row, dict) or set(row) != fields or row["source"] not in SOURCES:
            raise LedgerError(f"{where}: needs {', '.join(sorted(fields))} with source ast or runtime")
        if not all(isinstance(row[name], str) and row[name] for name in ("actor", "path", "function", "primitive")):
            raise LedgerError(f"{where}: empty key field")
        if row["bounded"] not in (True, False, None):
            raise LedgerError(f"{where}: bounded must be true, false or null")
        count = row["count"]
        if row["source"] == "ast" and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
            raise LedgerError(f"{where}: ast rows need a positive count")
        if row["source"] == "runtime" and count is not None:
            raise LedgerError(f"{where}: runtime rows carry count null")
        if site_key(row) in seen:
            raise LedgerError(f"{where}: duplicate key")
        seen.add(site_key(row))
        _reason(row["reason"], where)
        _override(row["override"], where)
    return ledger


def load(path: Path) -> dict:
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as error:
        raise LedgerError(f"{path}: {error}") from None


def label(key: tuple) -> str:
    return " | ".join(str(part) for part in key)


def compare_ast(scan: scanner.Scan, ledger: dict) -> list[str]:
    """Return every difference between the scan and the ledger's ast rows."""

    problems = [f"parse error: {error}" for error in scan.errors]
    problems.extend(f"unresolved on scanned tree: {item}" for item in scan.unresolved)
    rows = {site_key(row)[1:]: row for row in ledger["sites"] if row["source"] == "ast"}
    for key, count in sorted(scan.findings.items()):
        row = rows.get(key)
        if row is None:
            chain = " -> ".join(scan.chains.get(key, []))
            problems.append(f"new turn wait: {label(key)} x{count}" + (f" :: {chain}" if chain else ""))
        elif count > row["count"]:
            problems.append(f"turn wait grew: {label(key)} {row['count']} -> {count}")
        elif count < row["count"]:
            problems.append(f"ledger row is stale, lower its count: {label(key)} {row['count']} -> {count}")
    for key in sorted(set(rows) - set(scan.findings)):
        problems.append(f"ledger row is stale, delete it: {label(key)}")
    return problems


def actor_pattern(name: str, patterns: list[str]) -> str:
    """Fold a runtime actor name onto the most specific scanned name pattern."""

    if name in patterns:
        return name
    matches = [pattern for pattern in patterns if "*" in pattern and fnmatch.fnmatchcase(name, pattern)]
    if matches:
        return max(matches, key=lambda pattern: (len(pattern.replace("*", "")), -pattern.count("*")))
    return re.sub(r"[0-9a-f]{6,}|\d+", "*", name)


def aggregate(reports: list[dict], patterns: list[str]) -> dict:
    """Merge worker reports of the turn guard into one report keyed like the ledger."""

    turns: dict[str, int] = {}
    dropped: dict[str, int] = {}
    sites: dict[tuple, dict] = {}
    for report in reports:
        for name, count in report.get("turns", {}).items():
            folded = actor_pattern(name, patterns)
            turns[folded] = turns.get(folded, 0) + count
        for reason, count in report.get("dropped", {}).items():
            dropped[reason] = dropped.get(reason, 0) + count
        for site in report["sites"]:
            actor = actor_pattern(site["actor"], patterns)
            key = ("runtime", actor, site["path"], site["function"], site["primitive"])
            merged = sites.setdefault(key, {"source": "runtime", "actor": actor, "path": site["path"],
                                            "function": site["function"], "primitive": site["primitive"],
                                            "bounded": True, "hits": 0, "seconds": 0.0, "max": 0.0,
                                            "lines": [], "names": []})
            merged["bounded"] = merged["bounded"] and bool(site["bounded"])
            merged["hits"] += site["hits"]
            merged["seconds"] += site["seconds"]
            merged["max"] = max(merged["max"], site["max"])
            merged["lines"] = sorted(set(merged["lines"]) | set(site.get("lines", [])))
            merged["names"] = sorted(set(merged["names"]) | {site["actor"]})
    return {"format": 1, "reports": len(reports), "turns": dict(sorted(turns.items())),
            "dropped": dict(sorted(dropped.items())),
            "sites": [sites[key] for key in sorted(sites)]}


def compare_runtime(report: dict, ledger: dict) -> tuple[list[str], list[str]]:
    """Return (new rows that fail, ledger rows nobody hit in this run)."""

    rows = {site_key(row) for row in ledger["sites"] if row["source"] == "runtime"}
    seen = {site_key(site) for site in report["sites"]}
    problems = [f"new turn wait: {label(site_key(site))} hits={site['hits']} lines={site['lines']}"
                for site in report["sites"] if site_key(site) not in rows]
    return problems, [label(key) for key in sorted(rows - seen)]


def module_path_resolver(paths: set[str]) -> Callable[[str], str | None]:
    def resolve(module: str) -> str | None:
        stem = "src/" + module.replace(".", "/")
        for candidate in (stem + ".py", stem + "/__init__.py"):
            if candidate in paths:
                return candidate
        return None
    return resolve


def translate(ledger: dict, mappings: list[dict], resolve: Callable[[str], str | None]) -> dict:
    """Return a copy of a base ledger with keys moved by replay symbol_mappings."""

    moved = {item["from"]: item["to"] for item in mappings}
    modules: dict[str, set[str]] = {}
    for source, target in moved.items():
        modules.setdefault(source.rpartition(".")[0], set()).add(target.rpartition(".")[0])
    whole = {old: next(iter(new)) for old, new in modules.items() if len(new) == 1}

    def symbol(module: str, qual: str) -> tuple[str, str]:
        top, dot, rest = qual.partition(".")
        target = moved.get(f"{module}.{top}")
        if target is None:
            return module, qual
        new_module, _, new_top = target.rpartition(".")
        return new_module, new_top + dot + rest

    sites = []
    for row in ledger["sites"]:
        module = scanner.module_of(row["path"])
        new_module, function = symbol(module, row["function"])
        path = resolve(new_module) if new_module != module else row["path"]
        sites.append({**row, "path": path or row["path"], "function": function})
    wiring = []
    for row in ledger["wiring"]:
        module, colon, qual = row["target"].partition(":")
        new_module, new_qual = symbol(module, qual) if colon else (module, "")
        moved_row = {**row, "target": f"{new_module}:{new_qual}" if colon else row["target"]}
        if "module" in row:
            moved_row["module"] = whole.get(row["module"], row["module"])
        wiring.append(moved_row)
    return {**ledger, "sites": sites, "wiring": wiring}


def compare_ledgers(base: dict, head: dict) -> list[str]:
    """Return every way ``head`` grew relative to ``base`` (rows in, names out)."""

    problems = []
    before = {site_key(row): row for row in base["sites"]}
    for row in head["sites"]:
        key, old = site_key(row), before.get(site_key(row))
        note = f" (override PR #{row['override']['pr']}: {row['override']['reason']})" if row["override"] else ""
        if old is None:
            problems.append(f"ledger row added: {label(key)}{note}")
        elif row["count"] is not None and old["count"] is not None and row["count"] > old["count"]:
            problems.append(f"ledger count grew: {label(key)} {old['count']} -> {row['count']}{note}")
    patterns = {row["pattern"] for row in head["helpers"]}
    problems.extend(f"helper removed: {row['pattern']}" for row in base["helpers"] if row["pattern"] not in patterns)
    wiring = {wiring_key(row) for row in head["wiring"]}
    problems.extend(f"wiring row removed: {label(wiring_key(row))}" for row in base["wiring"]
                    if wiring_key(row) not in wiring)
    return problems


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False)


def base_ledger(base_ref: str) -> dict | None:
    """Read the ledger at ``base_ref``; None only when the base has no ledger file."""

    if not isinstance(base_ref, str) or not SHA.fullmatch(base_ref) or set(base_ref) == {"0"}:
        raise LedgerError("--base-ref must be a full 40-hex commit SHA")
    if git("cat-file", "-e", f"{base_ref}^{{commit}}").returncode != 0:
        raise LedgerError(f"base commit {base_ref} is not available")
    if git("cat-file", "-e", f"{base_ref}:{LEDGER}").returncode != 0:
        return None
    shown = git("show", f"{base_ref}:{LEDGER}")
    if shown.returncode != 0:
        raise LedgerError(f"cannot read {LEDGER} at {base_ref}")
    try:
        return validate(json.loads(shown.stdout))
    except json.JSONDecodeError as error:
        raise LedgerError(f"base ledger is not JSON: {error}") from None


def first_seed(head_bytes: bytes, *, allowed: bool, base_branch: str | None) -> list[str]:
    if not allowed:
        return ["base has no ledger; first seed needs --allow-first-seed"]
    if base_branch not in SEED_BRANCHES:
        return [f"first seed is only allowed on a dev or main base, not {base_branch!r}"]
    digest = hashlib.sha256(head_bytes).hexdigest()
    if digest != FIRST_SEED_SHA256:
        return [f"first seed must match the pinned SHA-256 {FIRST_SEED_SHA256}, got {digest}"]
    return []


def tree_sources(root: Path) -> dict[str, str]:
    base = root / "src" / "mobe"
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(base.rglob("*.py")) if "__pycache__" not in path.parts}


def git_sources(ref: str, prefix: str = "src/mobe") -> dict[str, str]:
    listed = git("ls-tree", "-r", "-z", "--name-only", ref, "--", prefix)
    if listed.returncode != 0:
        raise LedgerError(f"cannot list {prefix} at {ref}")
    names = [name for name in listed.stdout.decode().split("\0") if name.endswith(".py")]
    batch = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, check=True, capture_output=True,
                           input="".join(f"{ref}:{name}\n" for name in names).encode())
    out, position = {}, 0
    data = batch.stdout
    for name in names:
        newline = data.index(b"\n", position)
        header = data[position:newline].split()
        if len(header) != 3:
            raise LedgerError(f"cannot read {name} at {ref}")
        size = int(header[2])
        out[name] = data[newline + 1:newline + 1 + size].decode("utf-8")
        position = newline + 2 + size
    return out


def ledger_inputs(ledger: dict) -> tuple[list[str], list[dict]]:
    helpers = [row["pattern"] for row in ledger["helpers"]]
    wiring = [{key: value for key, value in row.items() if key != "reason"} for row in ledger["wiring"]]
    return helpers, wiring


def run_scan(sources: dict[str, str], ledger: dict) -> tuple[scanner.Scan, float]:
    helpers, wiring = ledger_inputs(ledger)
    started = time.monotonic()
    result = scanner.scan(sources, helpers, wiring)
    return result, time.monotonic() - started


def _emit(title: str, problems: list[str], extra: list[str] = ()) -> int:
    for line in extra:
        print(line)
    if problems:
        print(f"{title}: FAIL ({len(problems)})")
        for line in problems:
            print("  " + line)
        return 1
    print(f"{title}: PASS")
    return 0


def cmd_ast(args: argparse.Namespace) -> int:
    ledger = load(Path(args.ledger))
    root = Path(args.root)
    sources = git_sources(args.ref) if args.ref else tree_sources(root)
    result, elapsed = run_scan(sources, ledger)
    rows = sum(1 for row in ledger["sites"] if row["source"] == "ast")
    stats = [f"entries={len(result.entries)} reach={sum(map(len, result.reach.values()))} "
             f"findings={len(result.findings)} ledger_ast_rows={rows} seconds={elapsed:.2f}"]
    if args.json:
        Path(args.json).write_text(json.dumps({
            "findings": [{"key": list(key), "count": count, "chain": result.chains.get(key, [])}
                         for key, count in sorted(result.findings.items())],
            "patterns": sorted({entry.actor for entry in result.entries}),
            "unresolved": result.unresolved, "errors": result.errors, "seconds": elapsed,
        }, indent=1), encoding="utf-8")
    return _emit("actor turn waits (ast)", compare_ast(result, ledger), stats)


def cmd_aggregate(args: argparse.Namespace) -> int:
    files = sorted(Path(args.dir).rglob("turn-waits-*.json"))
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    patterns = sorted({entry.actor for entry in scanner.entries(scanner.Index.build(tree_sources(Path(args.root))))})
    merged = aggregate(reports, patterns)
    Path(args.out).write_text(json.dumps(merged, indent=1), encoding="utf-8")
    print(f"aggregated {len(files)} guard reports: turns={sum(merged['turns'].values())} sites={len(merged['sites'])}")
    return 0


def cmd_runtime(args: argparse.Namespace) -> int:
    ledger = load(Path(args.ledger))
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    problems, idle = compare_runtime(report, ledger)
    extra = [f"reports={report['reports']} turns={sum(report['turns'].values())} sites={len(report['sites'])} "
             f"dropped={report['dropped']}"]
    extra.extend(f"not hit in this run (allowed): {line}" for line in idle)
    return _emit("actor turn waits (runtime)", problems, extra)


def cmd_ledger(args: argparse.Namespace) -> int:
    path = Path(args.ledger)
    head_bytes = path.read_bytes()
    head = load(path)
    base = base_ledger(args.base_ref)
    if base is None:
        return _emit("actor turn ledger (first seed)", first_seed(
            head_bytes, allowed=args.allow_first_seed, base_branch=args.base_branch))
    mappings = json.loads(Path(args.mappings).read_text(encoding="utf-8")) if args.mappings else []
    listed = git("ls-files", "src/mobe")
    resolve = module_path_resolver(set(listed.stdout.decode().split()))
    return _emit("actor turn ledger", compare_ledgers(translate(base, mappings, resolve), head))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    ast_cmd = commands.add_parser("ast", help="scan a tree and compare with the ledger's ast rows")
    ast_cmd.add_argument("--root", default=str(ROOT))
    ast_cmd.add_argument("--ref", help="scan this commit from git objects instead of the working tree")
    ast_cmd.add_argument("--ledger", default=str(ROOT / LEDGER))
    ast_cmd.add_argument("--json")
    ast_cmd.set_defaults(run=cmd_ast)
    agg = commands.add_parser("aggregate", help="merge turn guard reports")
    agg.add_argument("--dir", required=True)
    agg.add_argument("--root", default=str(ROOT))
    agg.add_argument("--out", required=True)
    agg.set_defaults(run=cmd_aggregate)
    runtime = commands.add_parser("runtime", help="compare an aggregated guard report with the ledger")
    runtime.add_argument("--report", required=True)
    runtime.add_argument("--ledger", default=str(ROOT / LEDGER))
    runtime.set_defaults(run=cmd_runtime)
    ledger = commands.add_parser("ledger", help="compare the ledger with its base")
    ledger.add_argument("--base-ref", required=True)
    ledger.add_argument("--base-branch")
    ledger.add_argument("--allow-first-seed", action="store_true")
    ledger.add_argument("--mappings", help="JSON list of replay symbol_mappings")
    ledger.add_argument("--ledger", default=str(ROOT / LEDGER))
    ledger.set_defaults(run=cmd_ledger)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except LedgerError as error:
        print(f"actor turn waits: FAIL (fail closed): {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
