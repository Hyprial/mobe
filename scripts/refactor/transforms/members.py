# Decision 2026-12-20: ``member_rename`` is intentionally narrow so CI replay
# can verify class-member renames without opening generic text replacement.
# Only class-body defs, Attribute nodes (outside import statements) and exact
# simple string literals (excluding docstrings, f-strings, bytes and
# concatenated strings) are rewritten; comments, docstrings, f-strings, kwargs,
# bare Name nodes and substring literals remain untouched as handwritten diff.
"""Narrow AST-level class member rename transform for the refactor toolchain.

Rule kind ``member_rename`` renames one member of an owning class across an
explicit list of Python files (always including ``class_path``). All checks
and rewrites are staged in memory before writing anything to the workspace so
every refusal leaves the workspace untouched.
"""

from __future__ import annotations

import libcst as cst

from .common import Diagnostic, ERROR, Rule, RuleOutcome, ToolError, normalize_rel
from .parsing import ParsedPython, TransformContext

KINDS = ("member_rename",)
MAX_PATHS = 500


def _target_names(node: cst.BaseAssignTargetExpression) -> list[str]:
    if isinstance(node, cst.Name):
        return [node.value]
    if isinstance(node, (cst.Tuple, cst.List)):
        names: list[str] = []
        for elem in node.elements:
            if isinstance(elem, (cst.Element, cst.StarredElement)):
                names.extend(_target_names(elem.value))
        return names
    return []


def _small_stmt_member_names(small: cst.BaseSmallStatement) -> list[str]:
    if isinstance(small, cst.Assign):
        names: list[str] = []
        for target in small.targets:
            names.extend(_target_names(target.target))
        return names
    if isinstance(small, cst.AnnAssign):
        return _target_names(small.target)
    return []


def _class_body_members(cls: cst.ClassDef) -> set[str]:
    members: set[str] = set()
    body = cls.body
    if isinstance(body, cst.IndentedBlock):
        for stmt in body.body:
            if isinstance(stmt, cst.FunctionDef):
                members.add(stmt.name.value)
            elif isinstance(stmt, cst.SimpleStatementLine):
                for small in stmt.body:
                    members.update(_small_stmt_member_names(small))
    elif isinstance(body, cst.SimpleStatementSuite):
        for small in body.body:
            members.update(_small_stmt_member_names(small))
    return members


def _docstring_node(body: object) -> cst.SimpleString | None:
    if isinstance(body, cst.IndentedBlock):
        stmts = body.body
    elif isinstance(body, cst.SimpleStatementSuite):
        if body.body and isinstance(body.body[0], cst.Expr):
            value = body.body[0].value
            if isinstance(value, cst.SimpleString):
                return value
        return None
    elif isinstance(body, (list, tuple)):
        stmts = body
    else:
        return None
    if not stmts:
        return None
    first = stmts[0]
    if isinstance(first, cst.SimpleStatementLine) and first.body:
        small = first.body[0]
        if isinstance(small, cst.Expr) and isinstance(small.value, cst.SimpleString):
            return small.value
    return None


class _StructureCollector(cst.CSTVisitor):
    def __init__(self, target_class: str | None = None) -> None:
        self.target_class = target_class
        self.matching_classes: list[cst.ClassDef] = []
        self.class_method_ids: set[int] = set()
        self.docstring_ids: set[int] = set()

    def _record_docstring(self, body: object) -> None:
        doc = _docstring_node(body)
        if doc is not None:
            self.docstring_ids.add(id(doc))

    def visit_Module(self, node: cst.Module) -> bool:
        self._record_docstring(node.body)
        return True

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        if self.target_class is not None and node.name.value == self.target_class:
            self.matching_classes.append(node)
        self._record_docstring(node.body)
        if isinstance(node.body, cst.IndentedBlock):
            for stmt in node.body.body:
                if isinstance(stmt, cst.FunctionDef):
                    self.class_method_ids.add(id(stmt))
        return True

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self._record_docstring(node.body)
        return True


def _is_exact_simple_string(
    node: cst.SimpleString, target: str, docstring_ids: set[int]
) -> bool:
    if id(node) in docstring_ids:
        return False
    value = node.evaluated_value
    return isinstance(value, str) and value == target


class _CollisionFinder(cst.CSTVisitor):
    def __init__(
        self,
        new_name: str,
        class_method_ids: set[int],
        docstring_ids: set[int],
    ) -> None:
        self.new_name = new_name
        self.class_method_ids = class_method_ids
        self.docstring_ids = docstring_ids
        self.hits: list[tuple[str, cst.CSTNode]] = []

    def visit_Import(self, node: cst.Import) -> bool:
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        return False

    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> bool:
        return False

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if id(node) in self.class_method_ids and node.name.value == self.new_name:
            self.hits.append(("def", node))
        return True

    def visit_Attribute(self, node: cst.Attribute) -> bool:
        if node.attr.value == self.new_name:
            self.hits.append(("attribute", node))
        return True

    def visit_SimpleString(self, node: cst.SimpleString) -> bool:
        if _is_exact_simple_string(node, self.new_name, self.docstring_ids):
            self.hits.append(("string", node))
        return True


class _MemberRenamer(cst.CSTTransformer):
    def __init__(
        self,
        old_name: str,
        new_name: str,
        class_method_ids: set[int],
        docstring_ids: set[int],
    ) -> None:
        self.old_name = old_name
        self.new_name = new_name
        self.class_method_ids = class_method_ids
        self.docstring_ids = docstring_ids
        self.counts: dict[str, int] = {"def": 0, "attribute": 0, "string": 0}

    def visit_Import(self, node: cst.Import) -> bool:
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        return False

    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> bool:
        return False

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef:
        if id(original_node) in self.class_method_ids and original_node.name.value == self.old_name:
            self.counts["def"] += 1
            return updated_node.with_changes(
                name=updated_node.name.with_changes(value=self.new_name)
            )
        return updated_node

    def leave_Attribute(
        self, original_node: cst.Attribute, updated_node: cst.Attribute
    ) -> cst.Attribute:
        if original_node.attr.value == self.old_name:
            self.counts["attribute"] += 1
            return updated_node.with_changes(
                attr=updated_node.attr.with_changes(value=self.new_name)
            )
        return updated_node

    def leave_SimpleString(
        self, original_node: cst.SimpleString, updated_node: cst.SimpleString
    ) -> cst.SimpleString:
        if _is_exact_simple_string(original_node, self.old_name, self.docstring_ids):
            self.counts["string"] += 1
            new_literal = (
                original_node.prefix
                + original_node.quote
                + self.new_name
                + original_node.quote
            )
            return updated_node.with_changes(value=new_literal)
        return updated_node


def _refuse(
    outcome: RuleOutcome,
    code: str,
    message: str,
    path: str | None = None,
    line: int | None = None,
) -> RuleOutcome:
    outcome.diagnostics.append(Diagnostic(code, message, path, line, ERROR))
    outcome.status = "refused"
    return outcome


def _validate_inputs(
    rule: Rule, outcome: RuleOutcome
) -> tuple[str, str, str, str, list[str]] | None:
    raw_class_path = rule.get("class_path")
    class_name = rule.get("class_name")
    old_name = rule.get("old_name")
    new_name = rule.get("new_name")
    raw_paths = rule.get("paths")

    for label, value in (
        ("class_name", class_name),
        ("old_name", old_name),
        ("new_name", new_name),
    ):
        if not isinstance(value, str) or not value.isidentifier():
            _refuse(outcome, "INVALID-IDENTIFIER", f"{label} must be an identifier: {value!r}")
            return None
    if old_name == new_name:
        _refuse(outcome, "NO-OP-RENAME", f"old_name and new_name are identical: {old_name!r}")
        return None
    if not isinstance(raw_paths, list) or not raw_paths or len(raw_paths) > MAX_PATHS:
        _refuse(
            outcome,
            "INVALID-PATHS",
            f"paths must be a non-empty list of at most {MAX_PATHS} entries",
        )
        return None
    try:
        class_path = normalize_rel(str(raw_class_path))
    except ToolError as exc:
        _refuse(outcome, "INVALID-PATH", str(exc))
        return None
    if not class_path.endswith(".py"):
        _refuse(
            outcome,
            "NOT-PYTHON",
            f"class_path must be a Python file: {class_path}",
            class_path,
        )
        return None

    normalized_paths: list[str] = []
    seen: set[str] = set()
    for entry in raw_paths:
        if not isinstance(entry, str):
            _refuse(outcome, "INVALID-PATH", f"path entry must be a string: {entry!r}")
            return None
        try:
            rel = normalize_rel(entry)
        except ToolError as exc:
            _refuse(outcome, "INVALID-PATH", str(exc))
            return None
        if rel in seen:
            _refuse(outcome, "DUPLICATE-PATH", f"duplicate path in paths: {rel}", rel)
            return None
        if not rel.endswith(".py"):
            _refuse(outcome, "NOT-PYTHON", f"listed path is not a Python file: {rel}", rel)
            return None
        seen.add(rel)
        normalized_paths.append(rel)

    target_paths = list(dict.fromkeys([class_path, *normalized_paths]))
    return class_path, str(class_name), str(old_name), str(new_name), target_paths


def apply_rule(rule: Rule, ctx: TransformContext) -> RuleOutcome:
    ws = ctx.workspace
    outcome = RuleOutcome(
        rule_id=rule.rule_id,
        kind=rule.kind,
        stage=rule.stage,
        status="refused",
        expected_matches=rule.expected_matches,
    )
    validated = _validate_inputs(rule, outcome)
    if validated is None:
        return outcome
    class_path, class_name, old_name, new_name, target_paths = validated

    parsed_files: dict[str, ParsedPython] = {}
    for rel in target_paths:
        if not ws.exists(rel):
            return _refuse(outcome, "MISSING-INPUT", f"{rel} does not exist", rel)
        try:
            ctx.writable_strict(rel)
        except ToolError as exc:
            return _refuse(outcome, "SCOPE-READ-ONLY", str(exc), rel)
        try:
            parsed_files[rel] = ctx.parse(rel)
        except ToolError as exc:
            return _refuse(outcome, "PARSE-ERROR", str(exc), rel)

    collectors: dict[str, _StructureCollector] = {}
    for rel, parsed in parsed_files.items():
        collector = _StructureCollector(target_class=class_name if rel == class_path else None)
        parsed.module.visit(collector)
        collectors[rel] = collector

    owner_classes = collectors[class_path].matching_classes
    if not owner_classes:
        return _refuse(
            outcome,
            "MISSING-CLASS",
            f"{class_path} does not define class {class_name!r}",
            class_path,
        )
    owner_members: set[str] = set()
    for cls in owner_classes:
        owner_members.update(_class_body_members(cls))
    if old_name not in owner_members:
        return _refuse(
            outcome,
            "MISSING-MEMBER",
            f"class {class_name!r} in {class_path} has no member {old_name!r}",
            class_path,
        )
    if new_name in owner_members:
        return _refuse(
            outcome,
            "MEMBER-COLLISION",
            f"class {class_name!r} in {class_path} already defines member {new_name!r}",
            class_path,
        )

    for rel in target_paths:
        parsed = parsed_files[rel]
        collector = collectors[rel]
        finder = _CollisionFinder(
            new_name, collector.class_method_ids, collector.docstring_ids
        )
        parsed.module.visit(finder)
        if finder.hits:
            category, node = finder.hits[0]
            return _refuse(
                outcome,
                "MEMBER-COLLISION",
                f"{new_name!r} already appears in {rel} as a {category}",
                rel,
                parsed.line_of(node),
            )

    staged: dict[str, bytes] = {}
    per_file: dict[str, int] = {}
    by_category: dict[str, int] = {"def": 0, "attribute": 0, "string": 0}
    total = 0

    for rel in target_paths:
        parsed = parsed_files[rel]
        collector = collectors[rel]
        renamer = _MemberRenamer(
            old_name, new_name, collector.class_method_ids, collector.docstring_ids
        )
        new_module = parsed.module.visit(renamer)
        file_total = sum(renamer.counts.values())
        per_file[rel] = file_total
        for key in by_category:
            by_category[key] += renamer.counts[key]
        total += file_total
        if file_total > 0:
            staged[rel] = new_module.code.encode(parsed.encoding)

    outcome.matches = total
    outcome.detail = {
        "class_path": class_path,
        "class_name": class_name,
        "old_name": old_name,
        "new_name": new_name,
        "per_file": per_file,
        "by_category": by_category,
    }

    if total == 0:
        return _refuse(
            outcome,
            "EXPECTED-MATCHES",
            f"expected {rule.expected_matches} rewrites for {class_name}.{old_name} but found 0",
            class_path,
        )
    if total != rule.expected_matches:
        return _refuse(
            outcome,
            "MATCH-DRIFT",
            f"expected {rule.expected_matches} rewrites for {class_name}.{old_name} "
            f"but rewrote {total}",
            class_path,
        )

    for rel, data in staged.items():
        ws.write(rel, data)
    outcome.status = "applied"
    outcome.changed_paths = sorted(staged)
    return outcome


__all__ = ["KINDS", "MAX_PATHS", "apply_rule"]
