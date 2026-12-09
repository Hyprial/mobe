#!/usr/bin/env python3
# Decision record (owner 2026-12-09, docs/design/cell-permission-boundary-2026-12-09.md):
# - org-cell decides who may write; user-cell decides how to write.  User-cell
#   source may neither call nor import the interfaces that write members, roles
#   or admission policy.
# - The baseline is zero and there is no baseline file: every hit is red.  A
#   hit found on dev goes to the owner, never into an allowlist.
# - SCAN_ROOTS may only grow.  Every root must exist and hold Python files, so a
#   moved directory cannot turn the gate into a silent pass.
# - The rules are AST based: comments, docstrings and plain string data never
#   count.  A string counts only as a call argument naming a forbidden daemon
#   method or a forbidden module, because then it dispatches or imports.
# - ``remove`` is too common a name (list, set, path) to ban everywhere; it is
#   banned only on a receiver whose dotted name mentions the org network.
# - Each run first executes built-in negative controls (a new call, a new
#   import, a dispatch by method name, an aliased reference) and fails if any
#   of them is not reported, so the gate cannot pass because its rules stopped
#   matching.
"""Enforce the OrgFS permission boundary between org-cell and user-cell."""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path

SCAN_ROOTS = (
    "src/mobe/core/domain/cells/kinds/user",
    "src/mobe/core/app/user_key",
    "src/mobe/core/edge/adapters/storage/user_delivery",
    "src/mobe/core/edge/adapters/transport/user_delivery",
)

FORBIDDEN_ATTRIBUTES = frozenset(
    {"invite", "remove_member", "install_admission_snapshot", "update_roles"}
)
NETWORK_ONLY_ATTRIBUTES = frozenset({"remove"})
FORBIDDEN_METHODS = frozenset(
    {"org.invite", "org.remove", "orgfs.invite", "orgfs.remove_member"}
)
FORBIDDEN_MODULES = (
    "mobe.core.domain.cells.kinds.org.network",
    "mobe.core.domain.cells.kinds.org.org_directory.policy",
    "mobe.core.domain.cells.kinds.org.cell_actor",
    "mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.spaces",
)

NEGATIVE_CONTROLS = {
    "new-call": "def grant(fs):\n    fs.invite('space', 'user:bob', 'rw')\n",
    "new-import": "from mobe.core.domain.cells.kinds.org.network import service\n",
    "from-parent-import": "from mobe.core.domain.cells.kinds.org import network\n",
    "dispatch-by-name": "def go(app):\n    app.request('orgfs.remove_member', {})\n",
    "aliased-reference": "def go(policy):\n    write = policy.update_roles\n    write('org', {})\n",
    "network-remove": "def go(self):\n    self._org_network.remove('org', 'bob')\n",
    "dynamic-import": "import importlib\nimportlib.import_module('mobe.core.domain.cells.kinds.org.cell_actor')\n",
}
CLEAN_CONTROL = (
    '"""Calls fs.invite(...) and org.invite only in prose."""\n'
    "# fs.invite('space', 'user:bob')\n"
    "PURPOSES = ('org.invite', 'org.join')\n"
    "def tidy(items, path):\n"
    "    items.remove(1)\n"
    "    path.remove()\n"
    "    return 'orgfs.invite'\n"
)


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.detail}"


def _forbidden_module(name: str) -> bool:
    return any(name == module or name.startswith(module + ".") for module in FORBIDDEN_MODULES)


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call):
        parts.append(_dotted(node.func) + "()")
    return ".".join(reversed(parts))


def _package_of(relative: str) -> list[str]:
    parts = Path(relative).with_suffix("").parts
    if parts and parts[0] == "src":
        parts = parts[1:]
    return list(parts[:-1])


def _resolve_from(node: ast.ImportFrom, relative: str) -> str:
    if node.level == 0:
        return node.module or ""
    package = _package_of(relative)
    if node.level > 1:
        package = package[: len(package) - (node.level - 1)]
    return ".".join(package + ([node.module] if node.module else []))


def scan_source(source: str, relative: str) -> list[Finding]:
    """Return every boundary finding in one module's source."""

    tree = ast.parse(source, filename=relative)
    findings: list[Finding] = []

    def hit(node: ast.AST, rule: str, detail: str) -> None:
        findings.append(Finding(relative, getattr(node, "lineno", 0), rule, detail))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _forbidden_module(alias.name):
                    hit(node, "CPB002", f"imports {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from(node, relative)
            for alias in node.names:
                full = f"{base}.{alias.name}" if base else alias.name
                if _forbidden_module(base) or _forbidden_module(full):
                    hit(node, "CPB002", f"imports {full}")
                elif alias.name in FORBIDDEN_ATTRIBUTES:
                    hit(node, "CPB001", f"imports {alias.name} from {base}")
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if node.attr in FORBIDDEN_ATTRIBUTES:
                hit(node, "CPB001", f"uses {_dotted(node)}")
            elif node.attr in NETWORK_ONLY_ATTRIBUTES and "network" in _dotted(node.value).lower():
                hit(node, "CPB001", f"uses {_dotted(node)}")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in FORBIDDEN_ATTRIBUTES:
                hit(node, "CPB001", f"uses {node.id}")
        if isinstance(node, ast.Call):
            for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    if argument.value in FORBIDDEN_METHODS:
                        hit(argument, "CPB003", f"dispatches {argument.value}")
                    elif _forbidden_module(argument.value):
                        hit(argument, "CPB002", f"imports {argument.value} dynamically")
    return sorted(set(findings))


def _control_path() -> str:
    return f"{SCAN_ROOTS[0]}/negative_control.py"


def run_negative_controls() -> list[str]:
    """Return one failure line per control that the rules do not catch."""

    failures = [
        f"negative control {name!r} was not reported"
        for name, source in NEGATIVE_CONTROLS.items()
        if not scan_source(source, _control_path())
    ]
    clean = scan_source(CLEAN_CONTROL, _control_path())
    failures.extend(f"clean control reported {finding.render()}" for finding in clean)
    return failures


def scan_tree(root: Path) -> tuple[list[Finding], list[str]]:
    """Scan every root; return findings and problems with the roots themselves."""

    findings: list[Finding] = []
    problems: list[str] = []
    for scan_root in SCAN_ROOTS:
        directory = root / scan_root
        files = sorted(directory.rglob("*.py")) if directory.is_dir() else []
        if not files:
            problems.append(f"scan root {scan_root} is missing or holds no Python files")
            continue
        for path in files:
            relative = path.relative_to(root).as_posix()
            try:
                findings.extend(scan_source(path.read_text(encoding="utf-8"), relative))
            except SyntaxError as error:
                problems.append(f"{relative}: cannot parse: {error.msg}")
    return sorted(set(findings)), problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    control_failures = run_negative_controls()
    findings, problems = scan_tree(args.root.resolve())
    for line in control_failures + problems:
        print(f"check_cell_permission_boundary: {line}", file=sys.stderr)
    for finding in findings:
        print(finding.render())
    if control_failures or problems or findings:
        print(
            f"check_cell_permission_boundary: FAIL findings={len(findings)} "
            f"problems={len(problems)} controls={len(control_failures)}",
            file=sys.stderr,
        )
        return 1
    print(
        f"check_cell_permission_boundary: OK roots={len(SCAN_ROOTS)} "
        f"controls={len(NEGATIVE_CONTROLS)} findings=0"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
