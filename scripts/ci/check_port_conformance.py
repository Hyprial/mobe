#!/usr/bin/env python3
"""Shrink-only pyright gate: DaemonApplication matches every edge.api application port.

Design: docs/design/application-port-2026-12-20.md section 4 (#1357, #1414).
``core/app/daemon_wiring/__init__.py`` assigns ``DaemonApplication`` to each
port under ``TYPE_CHECKING``.  Runtime ``isinstance`` on a Protocol compares
member names only, so a signature mismatch is visible to a type checker alone.
This gate runs the pinned pyright on that file.

What fails the run:

- a diagnostic on a ``_check_*`` line.  It is a port mismatch and never has a
  ledger allowance;
- a port Protocol under ``core/edge/api/ports`` that declares members and has
  no ``_check_*`` line.  A Protocol that only combines other ports needs none;
- a ``_check_*`` line not written as ``cast("DaemonApplication", None)``;
- any other diagnostic in the file above ``port-conformance-baseline.json``.
  Rows are ``(path, rule, first message line, count)``; a row above the scan is
  stale.  With ``--base-ref <40-hex SHA>`` the ledger must not exceed the
  base's; when the base has none (first enablement) it must equal the scan.

What makes the run an error, so a silent pass is impossible:

- canaries.  A type pyright cannot resolve is assignable to everything.  For
  each member of each checked port a generated Protocol asks for a signature
  the application cannot have; pyright must reject every one;
- the selftest.  Fixtures with a missing keyword, an extra required parameter,
  a renamed parameter, a wrong return type and a missing method must be
  rejected, and matching ones accepted;
- pyright failing to start, exiting with 2 or more, or printing no JSON.

Both probes are part of the same pyright run, so each verdict carries its own
control.  The pyright version is the one pinned in check_pyright_windows.py.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from check_pyright_windows import DEFAULT_PYRIGHT as DEFAULT_PYRIGHT, FATAL_EXIT
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_pyright_windows import DEFAULT_PYRIGHT as DEFAULT_PYRIGHT, FATAL_EXIT

ROOT = Path(__file__).resolve().parents[2]
CHECKS = "src/mobe/core/app/daemon_wiring/__init__.py"
PORTS = "src/mobe/core/edge/api/ports"
BASELINE_RELATIVE_PATH = "scripts/ci/port-conformance-baseline.json"
APPLICATION = "DaemonApplication"
PREFIX = "_check_"
TIMEOUT_SECONDS = 300

SELFTEST = '''
from collections.abc import Mapping
from typing import Any, Protocol, cast


class Port(Protocol):
    def run(self, params: Mapping[str, Any], *, flag: bool) -> int: ...


class Same:
    def run(self, params: Mapping[str, Any], *, flag: bool) -> int: ...


class Untyped:
    def run(self, params, *, flag):
        return params["count"]


class MissingKeyword:
    def run(self, params: Mapping[str, Any]) -> int: ...


class ExtraRequired:
    def run(self, params: Mapping[str, Any], extra: str, *, flag: bool) -> int: ...


class RenamedParameter:
    def run(self, arguments: Mapping[str, Any], *, flag: bool) -> int: ...


class WrongReturn:
    def run(self, params: Mapping[str, Any], *, flag: bool) -> str: ...


class MissingMethod:
    pass


accept_same: Port = cast(Same, None)
accept_untyped: Port = cast(Untyped, None)
reject_missing_keyword: Port = cast(MissingKeyword, None)
reject_extra_required: Port = cast(ExtraRequired, None)
reject_renamed_parameter: Port = cast(RenamedParameter, None)
reject_wrong_return: Port = cast(WrongReturn, None)
reject_missing_method: Port = cast(MissingMethod, None)
'''


class GateError(RuntimeError):
    """No trustworthy verdict: fail closed, never skip."""


def port_members(root: Path) -> dict[str, list[str]]:
    """Port Protocols that declare members, by class name."""

    ports: dict[str, list[str]] = {}
    for path in sorted((root / PORTS).rglob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.ClassDef) or not node.name.endswith("Port"):
                continue
            members = [item.name for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
            members += [item.target.id for item in node.body
                        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)]
            if members:
                if node.name in ports:
                    raise GateError(f"port {node.name} is defined twice under {PORTS}")
                ports[node.name] = sorted(set(members))
    if not ports:
        raise GateError(f"no port Protocol found under {PORTS}")
    return ports


def conformance_checks(root: Path) -> tuple[dict[str, int], dict[str, str], list[str]]:
    """``(port -> line, imported name -> module, malformed lines)`` of the TYPE_CHECKING block."""

    checks: dict[str, int] = {}
    modules: dict[str, str] = {}
    malformed: list[str] = []
    for block in ast.parse((root / CHECKS).read_text(encoding="utf-8")).body:
        if not isinstance(block, ast.If) or ast.unparse(block.test) != "TYPE_CHECKING":
            continue
        for node in block.body:
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules.update({alias.name: node.module for alias in node.names if alias.asname is None})
            if not isinstance(node, ast.AnnAssign) or not ast.unparse(node.target).startswith(PREFIX):
                continue
            value = ast.unparse(node.value) if node.value else ""
            if value != f"cast('{APPLICATION}', None)" or not isinstance(node.annotation, ast.Name):
                malformed.append(f"line {node.lineno}: {ast.unparse(node)}")
                continue
            checks[node.annotation.id] = node.lineno
    if APPLICATION not in modules:
        raise GateError(f"{CHECKS} does not import {APPLICATION} under TYPE_CHECKING")
    return checks, modules, malformed


def canary_source(ports: dict[str, list[str]], modules: dict[str, str]) -> tuple[str, dict[int, str]]:
    """Generated module and the lines pyright must reject."""

    lines = ["from typing import Any, Protocol, cast", f"from {modules[APPLICATION]} import {APPLICATION}"]
    lines += [f"from {modules[port]} import {port}" for port in sorted(ports)]
    expected: dict[int, str] = {}
    for port, members in sorted(ports.items()):
        for member in members:
            name = f"Canary_{port}_{member}"
            lines += [f"class {name}({port}, Protocol):", f"    def {member}(self, *, port_canary: int) -> Any: ...",
                      f"canary_{port}_{member}: {name} = cast({APPLICATION}, None)"]
            expected[len(lines)] = f"{port}.{member}"
    return "\n".join(lines) + "\n", expected


def run_pyright(command: str, root: Path, python: str, files: list[Path]) -> list[dict[str, Any]]:
    argv = [*shlex.split(command), "--outputjson", "--pythonplatform", "Linux", "--pythonversion", "3.12",
            "--pythonpath", python, *map(str, files)]
    try:
        completed = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GateError(f"cannot run pyright ({command}): {error}") from error
    if not 0 <= completed.returncode < FATAL_EXIT:
        raise GateError(f"pyright exited {completed.returncode}: {(completed.stderr or completed.stdout)[-2000:]}")
    try:
        report = json.loads(completed.stdout)
        analyzed = report["summary"]["filesAnalyzed"]
        diagnostics = report["generalDiagnostics"]
    except (ValueError, KeyError, TypeError) as error:
        raise GateError(f"pyright output is not a JSON report: {completed.stdout[-2000:]}") from error
    if analyzed != len(files):
        raise GateError(f"pyright analyzed {analyzed} of {len(files)} files")
    return [row for row in diagnostics if row.get("severity") == "error"]


def _line(row: dict[str, Any]) -> int:
    return row["range"]["start"]["line"] + 1


def scan(root: Path, pyright: str = DEFAULT_PYRIGHT, python: str = sys.executable) -> tuple[Counter, list[str], int]:
    """``(ledger rows, violations, canary count)`` for one tree."""

    root = root.resolve()
    ports = port_members(root)
    checks, modules, malformed = conformance_checks(root)
    violations = [f"malformed conformance check, {text}" for text in malformed]
    violations += [f"{port} has no {PREFIX}* line in {CHECKS}" for port in sorted(ports.keys() - checks.keys())]
    unknown = sorted(checks.keys() - ports.keys())
    if unknown:
        raise GateError(f"{CHECKS} checks ports that {PORTS} does not define: {unknown}")
    unimported = sorted(port for port in checks if port not in modules)
    if unimported:
        raise GateError(f"{CHECKS} does not import {unimported} under TYPE_CHECKING")
    source, expected = canary_source({port: ports[port] for port in checks}, modules)
    with tempfile.TemporaryDirectory(prefix="port-conformance-") as directory:
        target, canary, selftest = root / CHECKS, Path(directory) / "canary.py", Path(directory) / "selftest.py"
        canary.write_text(source, encoding="utf-8")
        selftest.write_text(SELFTEST, encoding="utf-8")
        rows: dict[Path, list[dict[str, Any]]] = {path.resolve(): [] for path in (target, canary, selftest)}
        for row in run_pyright(pyright, root, python, [target, canary, selftest]):
            try:
                rows[Path(row["file"]).resolve()].append(row)
            except KeyError as error:
                raise GateError(f"pyright reported an unexpected file: {row.get('file')}") from error
        canary_rows, selftest_rows, found = rows[canary.resolve()], rows[selftest.resolve()], rows[target.resolve()]
    rejected = {_line(row) for row in canary_rows if row.get("rule") == "reportAssignmentType"}
    silent = [name for line, name in expected.items() if line not in rejected]
    if silent:
        raise GateError(f"pyright does not compare these members (unresolved type?): {silent}")
    texts = SELFTEST.splitlines()
    wanted = {number for number, text in enumerate(texts, 1) if text.startswith("reject_")}
    actual = {_line(row) for row in selftest_rows}
    if actual != wanted:
        raise GateError(f"selftest mismatch: {[texts[number - 1] for number in sorted(actual ^ wanted)]}")
    ledger: Counter = Counter()
    lines = {line: port for port, line in checks.items()}
    for row in found:
        if _line(row) in lines:
            violations.append(f"{APPLICATION} does not match {lines[_line(row)]}: {row['message']}")
        else:
            ledger[(CHECKS, row.get("rule") or "", row["message"].splitlines()[0])] += 1
    return ledger, violations, len(expected)


def render(rows: Counter) -> str:
    entries = [{"path": key[0], "rule": key[1], "message": key[2], "count": rows[key]} for key in sorted(rows)]
    return json.dumps({"schema_version": 1, "entries": entries}, indent=2, ensure_ascii=False) + "\n"


def load(text: str) -> Counter:
    rows: Counter = Counter()
    for entry in json.loads(text)["entries"]:
        key = (entry["path"], entry["rule"], entry["message"])
        if key in rows or type(entry["count"]) is not int or entry["count"] < 1:
            raise GateError(f"invalid or duplicate ledger row: {entry}")
        rows[key] = entry["count"]
    return rows


def base_ledger(root: Path, base_ref: str) -> Counter | None:
    """The base's ledger; ``None`` when the base commit exists without one."""

    if not re.fullmatch(r"[0-9a-f]{40}", base_ref):
        raise GateError("--base-ref must be a full 40-character SHA")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                              capture_output=True, text=True, check=False)

    if git("cat-file", "-e", f"{base_ref}^{{commit}}").returncode:
        raise GateError(f"base commit {base_ref} is not available (fetch it first)")
    listed = git("ls-tree", "--name-only", base_ref, "--", BASELINE_RELATIVE_PATH)
    if listed.returncode:
        raise GateError(f"cannot list the base tree: {listed.stderr.strip()}")
    if not listed.stdout.strip():
        return None
    shown = git("show", f"{base_ref}:{BASELINE_RELATIVE_PATH}")
    if shown.returncode:
        raise GateError(f"cannot read the base ledger: {shown.stderr.strip()}")
    return load(shown.stdout)


def ledger_violations(found: Counter, ledger: Counter, base: Counter | None) -> list[str]:
    problems = [f"new diagnostic above the ledger: {key} ({count} > {ledger[key]})"
                for key, count in sorted(found.items()) if count > ledger[key]]
    problems += [f"stale ledger row, prune it: {key} ({count} > {found[key]})"
                 for key, count in sorted(ledger.items()) if count > found[key]]
    if base is not None:
        problems += [f"ledger row grew against the base: {key} ({count} > {base[key]})"
                     for key, count in sorted(ledger.items()) if count > base[key]]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help="full 40-character SHA of the PR base")
    parser.add_argument("--write-pruned-baseline", action="store_true", help="needs --base-ref; rows only shrink")
    parser.add_argument("--pyright", default=DEFAULT_PYRIGHT, help=f"pyright command (default: {DEFAULT_PYRIGHT})")
    parser.add_argument("--python", default=sys.executable, help="interpreter whose site-packages pyright resolves")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    ledger_path = root / BASELINE_RELATIVE_PATH
    try:
        if args.write_pruned_baseline and not args.base_ref:
            parser.error("--write-pruned-baseline needs --base-ref")
        base = base_ledger(root, args.base_ref) if args.base_ref else None
        found, violations, canaries = scan(root, args.pyright, args.python)
        if args.write_pruned_baseline:
            ledger = found if base is None else found & base
            ledger_path.write_text(render(ledger), encoding="utf-8")
        else:
            ledger = load(ledger_path.read_text(encoding="utf-8"))
        violations += ledger_violations(found, ledger, base)
    except (GateError, OSError, SyntaxError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": "FAIL" if violations else "PASS", "canaries": canaries,
                      "entries": len(ledger), "occurrences": sum(ledger.values()), "violations": violations},
                     indent=2 if violations else None, ensure_ascii=False))
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
