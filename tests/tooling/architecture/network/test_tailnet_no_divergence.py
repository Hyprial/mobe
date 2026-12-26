# Decision record (tailnet-no-divergence A1, 2026-12-14):
# - Enforces the single-tailnet-capability, zero-business-divergence invariant
#   across Python (core/runtime/ports/tailnet, core/edge/services/tailnet,
#   core/domain/cells/kinds/org) and Go (sidecar/mobe-tailcat/internal/membership).
# - Structural Python AST and Go source scanning catches:
#   (1) retired personal / user-cell scope symbols, BindingKind, Binding.kind,
#       PERSONAL_READY, and non-directory targetKind references by name and location;
#   (2) business-dependent binding or registry-classification branches in if,
#       match, ternary, or dict-dispatch structures;
#   (3) alternate create, invite, join, leave, revoke, or destroy mutation
#       paths in the Tailnet Python or Go membership layer.
# - Explicitly distinguishes forwarding wrappers, validation arms, disabled-
#   operation refusals, neutral operation kinds (credential op.kind),
#   inspect.Parameter.kind, file-entry kinds, and OrgFS protocol spellings from
#   divergent second mutation paths.
# Decision record (signed device list, 2026-12-24, #2699):
# - signed-roster-put and signed-roster-get are the two local operations of the
#   approved list exchange, registered by exact name and never by a pattern. The list
#   decides who can connect, so it belongs to the network layer. The switch in R3 also
#   removes dm-roster and the earlier list read through roster-fetch.
"""Source-scanning architecture guard against Tailnet business divergence."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]

TAILNET_PORT_ROOT = Path("src/mobe/core/runtime/ports/tailnet")
TAILNET_SERVICE_ROOT = Path("src/mobe/core/edge/services/tailnet")
TAILNET_LIFECYCLE_ROOT = Path("src/mobe/core/edge/services/tailnet/lifecycle")
ORG_DOMAIN_ROOT = Path("src/mobe/core/domain/cells/kinds/org")
GO_MEMBERSHIP_ROOT = Path("sidecar/mobe-tailcat/internal/membership")
PYTHON_SCAN_ROOTS = (TAILNET_PORT_ROOT, TAILNET_SERVICE_ROOT, ORG_DOMAIN_ROOT)

RETIRED_IDENTIFIERS = frozenset({
    "BindingKind", "UserCell", "RootSpace", "SubSpace",
    "PERSONAL_READY", "personal_ready", "personal_org", "personalOrg",
    "personalOrgName", "PersonalOrgOwnerStore", "personal_tailnet",
    "personalTailnet", "personal_scope", "personalScope",
    "user_cell_scope", "userCellScope", "user_cell_tailnet", "userCellTailnet",
})

RETIRED_STRING_LITERALS = frozenset({
    "PERSONAL_READY", "personal_ready", "personal-org", "personal_org",
    "personalOrg", "personalOrgName", "migrated-personal", "PersonalOrgOwnerStore",
    "BindingKind", "UserCell", "RootSpace", "SubSpace",
    "personal-tailnet", "personal_tailnet",
})

CLASSIFICATION_BRANCH_IDENTIFIERS = frozenset({
    "binding_kind", "bindingKind", "target_kind", "targetKind",
    "scope_kind", "scopeKind", "registry_kind", "registryKind",
    "registry_classification", "registryClassification",
    "org_classification", "orgClassification", "business_kind", "businessKind",
    "account_kind", "accountKind", "space_kind", "spaceKind",
    "cell_kind", "cellKind", "is_personal", "isPersonal",
    "personal_mode", "personalMode", "personal_scope", "personalScope",
    "registry_type", "registryType", "org_type", "orgType",
    "account_type", "accountType", "space_type", "spaceType",
    "cell_type", "cellType", "binding_type", "bindingType",
    "business_type", "businessType",
})

CLASSIFICATION_DICT_KEYS = frozenset({
    "targetKind", "bindingKind", "scopeKind", "registryKind",
    "registryClassification", "orgClassification", "businessKind",
    "accountKind", "spaceKind", "cellKind",
    "registryType", "orgType", "accountType", "spaceType",
    "cellType", "bindingType", "businessType",
})

REGISTRY_TYPE_VALUES = frozenset({
    "personal", "organization", "org", "team", "enterprise",
    "company", "individual", "workspace", "work", "family",
})

REGISTRY_TYPE_RECEIVER_MARKERS = (
    "registry", "org_record", "org_info", "org_entry", "org_meta",
    "account_record", "account_info", "classification",
)

LEGACY_LEAVE_JOURNAL_BOUNDARY = (
    "src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py",
    "_legacy_journal_non_owning",
)

BINDING_RECEIVER_NAMES = frozenset({
    "target", "binding", "bound", "scope",
    "tailnet_target", "leave_target", "join_target", "personal_target",
})

LIFECYCLE_VERBS = ("create", "invite", "join", "leave", "revoke", "destroy")

AUTHORITY_OPS = frozenset({"authority-set", "replica-allow", "replica-offer"})
AUTHORITY_SERVICE = "src/mobe/core/edge/services/tailnet/lifecycle/service.py"

CANONICAL_SIDECAR_MUTATION_OPS: dict[str, tuple[str, frozenset[str]]] = {
    **{op: ("authority", frozenset({AUTHORITY_SERVICE})) for op in AUTHORITY_OPS},
    "membership-init": ("create", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/create.py",
        "src/mobe/core/edge/services/tailnet/receipts/replay.py",
    })),
    "invite-create": ("invite", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/invite.py",
    })),
    "invite-redeem": ("join", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/join.py",
        "src/mobe/core/edge/services/tailnet/receipts/replay.py",
    })),
    "tailnet-forget": ("leave", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/departure/leave.py",
    })),
    "member-revoke": ("revoke", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/departure/revoke.py",
        "src/mobe/core/edge/services/tailnet/lifecycle/departure/journal.py",
    })),
    "tailnet-shutdown": ("destroy", frozenset({
        "src/mobe/core/edge/services/tailnet/lifecycle/departure/destroy.py",
    })),
}

CANONICAL_LIFECYCLE_MUTATORS: dict[str, frozenset[tuple[str, str]]] = {
    "create": frozenset({("src/mobe/core/edge/services/tailnet/lifecycle/create.py", "create_tailnet")}),
    "invite": frozenset({("src/mobe/core/edge/services/tailnet/lifecycle/invite.py", "invite_tailnet")}),
    "join": frozenset({
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "join_tailnet"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "_redeem_entry"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "_resume_entry"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "_run_redemption"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "announce_join"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/join.py", "retry_degraded_redemption"),
    }),
    "leave": frozenset({("src/mobe/core/edge/services/tailnet/lifecycle/departure/leave.py", "leave_tailnet")}),
    "revoke": frozenset({
        ("src/mobe/core/edge/services/tailnet/lifecycle/departure/revoke.py", "revoke_devices"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/departure/journal.py", "prepare_revoke"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/departure/journal.py", "commit_revoke"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/departure/journal.py", "mark_revoke_projected"),
    }),
    "destroy": frozenset({("src/mobe/core/edge/services/tailnet/lifecycle/departure/destroy.py", "destroy_tailnet")}),
}

SIDECAR_RPC_CALL_NAMES = frozenset({"request", "membership_request", "_call", "_request", "initialize_once"})
DURABLE_MUTATION_CALL_NAMES = frozenset({"durable_json_write", "atomic_json_write", "pin_authority", "write_text", "unlink"})
ALTERNATE_FUNC_MARKERS = ("personal", "user_cell", "usercell", "alternate", "_alt", "alt_", "_v2", "_legacy", "_second", "_shadow")

EXPECTED_GO_WIRE_OPS = AUTHORITY_OPS | frozenset({
    "membership-init", "roster-fetch", "member-announce", "member-revoke",
    "membership-status", "invite-create", "invite-redeem", "authority-repin",
    "tailnet-shutdown", "tailnet-forget", "invite-withdraw", "invite-decisions",
    "dm-roster", "signed-roster-put", "signed-roster-get",
})
GO_LIFECYCLE_OPS = AUTHORITY_OPS | frozenset({
    "membership-init", "invite-create", "invite-redeem",
    "tailnet-forget", "member-revoke", "tailnet-shutdown",
})

GO_FORBIDDEN_TOKEN_RE = re.compile(
    r"\b(personal\w*|user_?cell\w*|binding_?kind\w*|target_?kind\w*|org_?kind\w*|"
    r"registry_?kind\w*|registry_?classification\w*|account_?kind\w*|scope_?kind\w*|"
    r"registry_?type\w*|org_?type\w*|account_?type\w*|business_?type\w*)\b",
    re.IGNORECASE,
)
GO_ALT_LIFECYCLE_FUNC_RE = re.compile(
    r"(?:personal|usercell|alt|alternate|legacy|shadow|v2).*(?:create|init|invite|join|redeem|leave|forget|revoke|destroy|shutdown)|"
    r"(?:create|init|invite|join|redeem|leave|forget|revoke|destroy|shutdown).*(?:personal|usercell|alt|alternate|legacy|shadow|v2)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Violation:
    """One structural divergence violation with exact path, line, rule, and detail."""

    path: str
    line: int
    rule: str
    symbol: str
    detail: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.symbol}: {self.detail}"


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _in_prefix(rel_path: str, prefix: Path) -> bool:
    pref = prefix.as_posix().rstrip("/")
    return rel_path == pref or rel_path.startswith(pref + "/")


def _call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            ids.add(id(body[0].value))
    return ids


def _annotation_mentions_binding(node: ast.AST | None) -> bool:
    if node is None:
        return False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id == "Binding":
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "Binding":
            return True
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and re.search(r"\bBinding\b", sub.value):
            return True
    return False


def _binding_typed_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    args = [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]
    if func.args.vararg is not None:
        args.append(func.args.vararg)
    if func.args.kwarg is not None:
        args.append(func.args.kwarg)
    for arg in args:
        if _annotation_mentions_binding(arg.annotation):
            names.add(arg.arg)
    for sub in ast.walk(func):
        if isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name) and _annotation_mentions_binding(sub.annotation):
            names.add(sub.target.id)
        if isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Call):
            if _call_name(sub.value) in {"Binding", "bind", "_bind_scope", "_resolve_leave_target", "_resolve_membership_target", "_resolve_join_target"}:
                for target in sub.targets:
                    if isinstance(target, ast.Name):
                        names.add(target.id)
    return names


def _is_binding_kind_attr(node: ast.Attribute, binding_names: set[str]) -> bool:
    if node.attr != "kind":
        return False
    if isinstance(node.value, ast.Name):
        return node.value.id in binding_names or node.value.id in BINDING_RECEIVER_NAMES
    if isinstance(node.value, ast.Attribute):
        return node.value.attr in {"target", "binding", "bound_target"}
    return False


def _type_field_receiver(node: ast.AST) -> ast.AST | None:
    if isinstance(node, ast.Attribute) and node.attr == "type":
        return node.value
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "type"
    ):
        return node.value
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if (
            name in {"get", "pop"}
            and isinstance(node.func, ast.Attribute)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "type"
        ):
            return node.func.value
        if (
            name == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "type"
        ):
            return node.args[0]
    return None


def _receiver_looks_like_registry(node: ast.AST) -> bool:
    text = ast.unparse(node).lower()
    return any(marker in text for marker in REGISTRY_TYPE_RECEIVER_MARKERS)


def _constants_in_expr(node: ast.AST) -> set[str]:
    values: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            values.add(sub.value)
    return values


def _match_case_strings(cases: list[ast.match_case]) -> set[str]:
    values: set[str] = set()
    for case in cases:
        for sub in ast.walk(case.pattern):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                values.add(sub.value)
    return values


def _expr_is_classification_check(
    expr: ast.AST,
    binding_names: set[str],
    *,
    rel_path: str,
    match_cases: list[ast.match_case] | None = None,
) -> str | None:
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute) and _is_binding_kind_attr(node, binding_names):
            return f"binding attribute `{ast.unparse(node)}`"
        if isinstance(node, ast.Attribute) and node.attr in CLASSIFICATION_BRANCH_IDENTIFIERS:
            return f"classification attribute `{node.attr}`"
        if isinstance(node, ast.Name) and node.id in CLASSIFICATION_BRANCH_IDENTIFIERS:
            return f"classification identifier `{node.id}`"
        if isinstance(node, ast.Name) and node.id in RETIRED_IDENTIFIERS:
            return f"retired scope/kind `{node.id}`"
        type_recv = _type_field_receiver(node)
        if type_recv is not None:
            if _receiver_looks_like_registry(type_recv):
                return f"registry type field `{ast.unparse(node)}`"
            if match_cases is not None:
                matched = _match_case_strings(match_cases) & REGISTRY_TYPE_VALUES
                if matched:
                    return f"registry type match `{ast.unparse(node)}` against {sorted(matched)}"
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "isinstance" and len(node.args) >= 2:
                for sub in ast.walk(node.args[1]):
                    if isinstance(sub, ast.Name) and sub.id in {"UserCell", "RootSpace", "SubSpace"}:
                        return f"isinstance check on `{sub.id}`"
            if name in {"get", "pop"} and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in CLASSIFICATION_DICT_KEYS:
                return f"classification lookup `{node.args[0].value}`"
            if name == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                attr = node.args[1].value
                if attr in CLASSIFICATION_BRANCH_IDENTIFIERS or (
                    attr == "kind"
                    and isinstance(node.args[0], ast.Name)
                    and (node.args[0].id in binding_names or node.args[0].id in BINDING_RECEIVER_NAMES)
                ):
                    return f"getattr classification `{attr}`"
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value in CLASSIFICATION_DICT_KEYS:
            return f"classification subscript `{node.slice.value}`"
        if isinstance(node, ast.Compare):
            values = [node.left, *node.comparators]
            if any(isinstance(v, ast.Constant) and v.value == "personal" for v in values):
                return 'comparison against `"personal"`'
            if any(_type_field_receiver(v) is not None for v in values):
                matched = set().union(*(_constants_in_expr(v) for v in values if _type_field_receiver(v) is None)) & REGISTRY_TYPE_VALUES
                if matched:
                    return f"registry type comparison `{ast.unparse(node)}` against {sorted(matched)}"
            if _in_prefix(rel_path, TAILNET_LIFECYCLE_ROOT) or _in_prefix(rel_path, TAILNET_PORT_ROOT):
                if any(isinstance(v, ast.Constant) and v.value in {"root", "sub"} for v in values):
                    if any(isinstance(v, (ast.Name, ast.Attribute)) and ("kind" in ast.unparse(v).lower() or "scope" in ast.unparse(v).lower()) for v in values):
                        return f"binding kind comparison `{ast.unparse(node)}`"
    return None


def _matching_lifecycle_verb(func_name: str) -> str | None:
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", func_name.lower()) if tok]
    for verb in LIFECYCLE_VERBS:
        if verb in tokens:
            return verb
    return None


def _is_forwarding_wrapper(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    stmts = [s for s in func.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))]
    if len(stmts) != 1:
        return False
    call_expr = stmts[0].value if isinstance(stmts[0], (ast.Return, ast.Expr)) else None
    if not isinstance(call_expr, ast.Call):
        return False
    callee = _call_name(call_expr)
    return callee not in SIDECAR_RPC_CALL_NAMES and callee not in DURABLE_MUTATION_CALL_NAMES


def _stmt_performs_mutation(nodes: list[ast.stmt]) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for stmt in nodes:
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Call):
                name = _call_name(sub)
                if name in SIDECAR_RPC_CALL_NAMES:
                    op_arg = sub.args[0].value if sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str) else ""
                    if op_arg in CANONICAL_SIDECAR_MUTATION_OPS or name == "initialize_once":
                        hits.append((sub.lineno, f"{name}({op_arg or '...'})"))
                elif name in DURABLE_MUTATION_CALL_NAMES:
                    hits.append((sub.lineno, name))
    return hits


def _is_refusal_or_noop_branch(stmts: list[ast.stmt]) -> bool:
    return not stmts or (not _stmt_performs_mutation(stmts) and isinstance(stmts[-1], (ast.Raise, ast.Return)))


def _scan_python_file(path: Path, root: Path) -> list[Violation]:
    rel = _rel_posix(path, root)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    doc_ids = _docstring_nodes(tree)
    violations: list[Violation] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in RETIRED_IDENTIFIERS:
                    violations.append(Violation(rel, node.lineno, "retired-symbol-import", alias.name, f"retired symbol imported from {node.module}"))
        elif isinstance(node, ast.ClassDef):
            if node.name in RETIRED_IDENTIFIERS:
                violations.append(Violation(rel, node.lineno, "retired-symbol-def", node.name, "retired class definition must not exist"))
            if node.name == "Binding" and _in_prefix(rel, TAILNET_PORT_ROOT):
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.target.id == "kind":
                        violations.append(Violation(rel, item.lineno, "binding-kind-field", "Binding.kind", "Binding must not declare a kind field"))
                    if isinstance(item, ast.FunctionDef) and item.name == "to_dict":
                        for sub in ast.walk(item):
                            if isinstance(sub, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "kind" for k in sub.keys):
                                violations.append(Violation(rel, sub.lineno, "binding-kind-serialization", 'Binding.to_dict["kind"]', 'Binding.to_dict must not serialize "kind"'))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in RETIRED_IDENTIFIERS:
            violations.append(Violation(rel, node.lineno, "retired-symbol-def", node.name, "retired function definition must not exist"))
        elif isinstance(node, ast.Name) and node.id in RETIRED_IDENTIFIERS:
            violations.append(Violation(rel, node.lineno, "retired-symbol-ref", node.id, "reference to retired personal/binding-kind/legacy-scope symbol"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids and node.value in RETIRED_STRING_LITERALS:
            violations.append(Violation(rel, node.lineno, "retired-literal", repr(node.value), "retired personal or binding-kind literal in executable code"))
        elif isinstance(node, ast.Call):
            callee = _call_name(node)
            if callee == "Binding" and any(kw.arg == "kind" for kw in node.keywords):
                violations.append(Violation(rel, node.lineno, "binding-kind-kwarg", "Binding(kind=...)", "Binding must not accept a kind keyword"))
            if callee in SIDECAR_RPC_CALL_NAMES and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                op_name = node.args[0].value
                if op_name in CANONICAL_SIDECAR_MUTATION_OPS:
                    verb, allowed_paths = CANONICAL_SIDECAR_MUTATION_OPS[op_name]
                    if rel not in allowed_paths:
                        violations.append(Violation(rel, node.lineno, "alternate-lifecycle-rpc", f"{callee}({op_name!r})", f"sidecar mutation op {op_name!r} ({verb}) dispatched outside canonical owner {sorted(allowed_paths)}"))
        elif isinstance(node, ast.Dict):
            for key, val in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "targetKind" and not (isinstance(val, ast.Constant) and val.value in {"agent", "user", "candidate"}):
                    violations.append(Violation(rel, node.lineno, "binding-kind-serialization", '"targetKind"', "non-directory targetKind binding field is retired"))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _scan_function(node, rel, violations)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _scan_function(item, rel, violations, cls_name=node.name)
    return violations


def _scan_function(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    rel: str,
    violations: list[Violation],
    *,
    cls_name: str | None = None,
) -> None:
    binding_names = _binding_typed_names(func)
    qualname = f"{cls_name}.{func.name}" if cls_name else func.name

    is_legacy_journal_boundary = (rel, qualname) == LEGACY_LEAVE_JOURNAL_BOUNDARY
    for node in ast.walk(func):
        if isinstance(node, ast.Attribute) and _is_binding_kind_attr(node, binding_names):
            violations.append(Violation(rel, node.lineno, "binding-kind-access", ast.unparse(node), f"access to retired Binding.kind in {qualname}"))
        if (
            not is_legacy_journal_boundary
            and isinstance(node, ast.Call)
            and _call_name(node) in {"get", "pop"}
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "targetKind"
        ):
            violations.append(Violation(rel, node.lineno, "binding-kind-access", 'get("targetKind")', f"retired targetKind lookup in {qualname}"))
        if (
            not is_legacy_journal_boundary
            and isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == "targetKind"
        ):
            violations.append(Violation(rel, node.lineno, "binding-kind-access", '["targetKind"]', f"retired targetKind subscript in {qualname}"))
        if isinstance(node, ast.Compare):
            if any(isinstance(v, ast.Constant) and v.value == "personal" for v in (node.left, *node.comparators)):
                violations.append(Violation(rel, node.lineno, "business-classification-branch", qualname, 'comparison against `"personal"`'))
        if isinstance(node, ast.If):
            reason = _expr_is_classification_check(node.test, binding_names, rel_path=rel)
            if reason is not None:
                violations.append(Violation(rel, node.lineno, "business-classification-branch", qualname, f"branch on {reason}"))
        elif isinstance(node, ast.IfExp):
            reason = _expr_is_classification_check(node.test, binding_names, rel_path=rel)
            if reason is not None:
                violations.append(Violation(rel, node.lineno, "business-classification-branch", qualname, f"conditional expression on {reason}"))
        elif isinstance(node, ast.Match):
            reason = _expr_is_classification_check(node.subject, binding_names, rel_path=rel, match_cases=node.cases)
            if reason is not None:
                violations.append(Violation(rel, node.lineno, "business-classification-branch", qualname, f"match dispatch on {reason}"))
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Dict):
            dict_vals = node.value.values
            if len(dict_vals) >= 2 and all(isinstance(v, (ast.Name, ast.Attribute, ast.Lambda)) for v in dict_vals):
                reason = _expr_is_classification_check(node.slice, binding_names, rel_path=rel)
                if reason is not None:
                    violations.append(Violation(rel, node.lineno, "alternate-lifecycle-dispatch", qualname, f"dict callable dispatch keyed on {reason}"))
                elif _in_prefix(rel, TAILNET_LIFECYCLE_ROOT):
                    keys = [k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                    if any(k in {"personal", "org", "work", "root", "sub", "user"} for k in keys):
                        violations.append(Violation(rel, node.lineno, "alternate-lifecycle-dispatch", qualname, f"dict callable dispatch on scope/business keys {keys}"))

    if _in_prefix(rel, TAILNET_LIFECYCLE_ROOT):
        verb = _matching_lifecycle_verb(func.name)
        if verb is not None:
            if any(marker in func.name.lower() for marker in ALTERNATE_FUNC_MARKERS):
                violations.append(Violation(rel, func.lineno, "alternate-lifecycle-impl", qualname, f"alternate lifecycle entry point for {verb}"))
            elif not _is_forwarding_wrapper(func):
                mutations = _stmt_performs_mutation(func.body)
                if mutations and (rel, func.name) not in CANONICAL_LIFECYCLE_MUTATORS[verb]:
                    violations.append(Violation(rel, func.lineno, "alternate-lifecycle-impl", qualname, f"non-canonical {verb} mutation path performing {[m for _, m in mutations]}"))
            for node in ast.walk(func):
                if isinstance(node, ast.If) and node.orelse:
                    if _is_refusal_or_noop_branch(node.body) or _is_refusal_or_noop_branch(node.orelse):
                        continue
                    body_ops = {op for _, op in _stmt_performs_mutation(node.body)}
                    else_ops = {op for _, op in _stmt_performs_mutation(node.orelse)}
                    if body_ops and else_ops and body_ops != else_ops:
                        violations.append(Violation(rel, node.lineno, "alternate-lifecycle-branch", qualname, f"dual mutation branch inside {verb}: {sorted(body_ops)} vs {sorted(else_ops)}"))


def _strip_go_comments(source: str) -> str:
    out: list[str] = []
    i, n = 0, len(source)
    in_dq = in_raw = False
    while i < n:
        ch = source[i]
        if in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(source[i + 1])
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
        elif in_raw:
            out.append(ch)
            if ch == "`":
                in_raw = False
            i += 1
        elif ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
        elif ch == "`":
            in_raw = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and source[i + 1] == "/":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and i + 1 < n and source[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (source[i] == "*" and i + 1 < n and source[i + 1] == "/"):
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            if i + 1 < n:
                out.append("  ")
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _match_brace_block(code: str, brace_start: int) -> int:
    depth = 0
    pos = brace_start
    in_dq = in_raw = False
    while pos < len(code):
        c = code[pos]
        if in_dq:
            if c == "\\" and pos + 1 < len(code):
                pos += 2
                continue
            if c == '"':
                in_dq = False
        elif in_raw:
            if c == "`":
                in_raw = False
        else:
            if c == '"':
                in_dq = True
            elif c == "`":
                in_raw = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return pos
        pos += 1
    return -1


def _extract_go_blocks(code: str, header_re: re.Pattern[str]) -> list[tuple[str, int, str]]:
    blocks: list[tuple[str, int, str]] = []
    for match in header_re.finditer(code):
        name = match.group(1) if match.lastindex else match.group(0)
        start_line = code.count("\n", 0, match.start()) + 1
        brace_start = code.find("{", match.end() - 1)
        if brace_start < 0:
            continue
        brace_end = _match_brace_block(code, brace_start)
        if brace_end >= 0:
            blocks.append((name, start_line, code[brace_start : brace_end + 1]))
    return blocks


def _scan_go_file(path: Path, root: Path) -> list[Violation]:
    rel = _rel_posix(path, root)
    code = _strip_go_comments(path.read_text(encoding="utf-8"))
    violations: list[Violation] = []

    for lineno, line in enumerate(code.splitlines(), start=1):
        for match in GO_FORBIDDEN_TOKEN_RE.finditer(line):
            violations.append(Violation(rel, lineno, "go-business-divergence-token", match.group(0), "forbidden personal/binding-kind/registry-classification token in Go membership package"))

    func_re = re.compile(r"(?m)^func\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\(")
    switch_re = re.compile(r"switch\s+([^{;\n]+)\s*\{")

    for func_name, start_line, body in _extract_go_blocks(code, func_re):
        if GO_ALT_LIFECYCLE_FUNC_RE.search(func_name):
            violations.append(Violation(rel, start_line, "go-alternate-lifecycle-func", func_name, "alternate lifecycle handler function in Go membership package"))
        if func_name == "IsOp":
            case_literals = set(re.findall(r'"([a-z0-9-]+)"', body))
            if "dmRosterOp" in body:
                case_literals.add("dm-roster")
            unexpected = sorted(case_literals - EXPECTED_GO_WIRE_OPS)
            if unexpected:
                violations.append(Violation(rel, start_line, "go-unexpected-wire-op", "IsOp", f"unexpected wire operations in Go membership IsOp: {unexpected}"))
        if func_name in {"Execute", "localLocked"}:
            mutation_ops_seen: dict[str, int] = {}
            for _expr, sw_offset, sw_body in _extract_go_blocks(body, switch_re):
                sw_lines = sw_body.splitlines()
                case_blocks: list[tuple[int, list[str], list[str]]] = []
                cur_line = 0
                cur_ops: list[str] = []
                cur_stmts: list[str] = []
                for idx, raw_line in enumerate(sw_lines):
                    stripped = raw_line.strip()
                    if stripped.startswith("case ") or stripped.startswith("default:"):
                        if cur_ops:
                            case_blocks.append((cur_line, cur_ops, cur_stmts))
                        cur_line = start_line + sw_offset - 1 + idx
                        cur_ops = re.findall(r'"([a-z0-9-]+)"', stripped) if stripped.startswith("case ") else []
                        cur_stmts = []
                    elif cur_ops and stripped and stripped != "}":
                        cur_stmts.append(stripped)
                if cur_ops:
                    case_blocks.append((cur_line, cur_ops, cur_stmts))
                for case_line, ops, stmts in case_blocks:
                    for op in ops:
                        if op not in EXPECTED_GO_WIRE_OPS:
                            violations.append(Violation(rel, case_line, "go-unexpected-wire-op", f"{func_name} case {op!r}", "non-canonical lifecycle wire op dispatched in Go membership"))
                        if op in GO_LIFECYCLE_OPS and stmts:
                            if op in mutation_ops_seen:
                                violations.append(Violation(rel, case_line, "go-duplicate-lifecycle-case", f"{func_name} case {op!r}", f"duplicate mutation switch case for {op!r} (first at line {mutation_ops_seen[op]})"))
                            mutation_ops_seen[op] = case_line
    return violations


def scan_python_trees(root: Path = REPO_ROOT, scan_roots: tuple[Path, ...] = PYTHON_SCAN_ROOTS) -> list[Violation]:
    """Scan all Python files under the configured Tailnet and org trees."""
    violations: list[Violation] = []
    for rel_dir in scan_roots:
        base = root / rel_dir
        if not base.is_dir():
            violations.append(Violation(rel_dir.as_posix(), 1, "missing-scan-root", rel_dir.as_posix(), "configured Python scan root is missing"))
            continue
        py_files = sorted(base.rglob("*.py"))
        if not py_files:
            violations.append(Violation(rel_dir.as_posix(), 1, "empty-scan-root", rel_dir.as_posix(), "configured Python scan root contains no Python files"))
            continue
        for py_file in py_files:
            violations.extend(_scan_python_file(py_file, root))
    return violations


def scan_go_tree(root: Path = REPO_ROOT, go_root: Path = GO_MEMBERSHIP_ROOT) -> list[Violation]:
    """Scan production Go files under the sidecar membership package."""
    violations: list[Violation] = []
    base = root / go_root
    if not base.is_dir():
        violations.append(Violation(go_root.as_posix(), 1, "missing-scan-root", go_root.as_posix(), "configured Go scan root is missing"))
        return violations
    go_files = [go_file for go_file in sorted(base.rglob("*.go")) if not go_file.name.endswith("_test.go")]
    if not go_files:
        violations.append(Violation(go_root.as_posix(), 1, "empty-scan-root", go_root.as_posix(), "configured Go scan root contains no production Go files"))
        return violations
    for go_file in go_files:
        violations.extend(_scan_go_file(go_file, root))
    return violations


def scan_all(root: Path = REPO_ROOT) -> list[Violation]:
    """Run both Python and Go no-divergence source scans."""
    return scan_python_trees(root) + scan_go_tree(root)


def test_live_tailnet_org_and_go_sources_have_no_divergence() -> None:
    violations = scan_all(REPO_ROOT)
    assert not violations, "Tailnet no-divergence violations found:\n" + "\n".join(v.format() for v in violations)


def test_scanner_catches_retired_symbols_and_binding_kind_patterns(tmp_path: Path) -> None:
    port_file = tmp_path / TAILNET_PORT_ROOT / "types.py"
    port_file.parent.mkdir(parents=True)
    port_file.write_text(
        "from dataclasses import dataclass\nfrom typing import Literal\n"
        'BindingKind = Literal["root", "sub", "personal"]\n'
        "@dataclass(frozen=True)\nclass UserCell:\n    uid: str\n"
        "@dataclass(frozen=True)\nclass Binding:\n    kind: BindingKind\n    local_scope_id: str\n"
        '    def to_dict(self):\n        return {"kind": self.kind, "localScopeId": self.local_scope_id}\n',
        encoding="utf-8",
    )
    hits = scan_python_trees(tmp_path, (TAILNET_PORT_ROOT,))
    assert {"retired-symbol-def", "binding-kind-field", "binding-kind-serialization"} <= {h.rule for h in hits}
    assert {"BindingKind", "UserCell"} <= {h.symbol for h in hits}


def test_scanner_catches_business_binding_and_registry_classification_branches(tmp_path: Path) -> None:
    svc_file = tmp_path / TAILNET_LIFECYCLE_ROOT / "departure" / "destroy.py"
    svc_file.parent.mkdir(parents=True)
    svc_file.write_text('def destroy_tailnet(target: Binding):\n    if target.kind == "personal":\n        raise RuntimeError("nope")\n', encoding="utf-8")
    org_file = tmp_path / ORG_DOMAIN_ROOT / "network" / "sample.py"
    org_file.parent.mkdir(parents=True)
    org_file.write_text(
        'def dispatch(entry, registry_kind):\n    if registry_kind == "personal":\n        return 1\n'
        '    if entry.get("targetKind") == "sub":\n        return 2\n    return 0\n',
        encoding="utf-8",
    )
    hits = scan_python_trees(tmp_path, (TAILNET_SERVICE_ROOT, ORG_DOMAIN_ROOT))
    assert {"binding-kind-access", "business-classification-branch"} <= {h.rule for h in hits}


def test_scanner_catches_alternate_lifecycle_implementations_and_dispatch(tmp_path: Path) -> None:
    alt_file = tmp_path / TAILNET_LIFECYCLE_ROOT / "personal_create.py"
    alt_file.parent.mkdir(parents=True)
    alt_file.write_text(
        'def create_tailnet_alt(rpc, target):\n    return rpc.request("membership-init", {"tailnetId": target.tailnet_id})\n'
        'def invite_dispatch(mode, rpc, target):\n    return {"personal": _a, "org": _b}[mode](rpc, target)\n',
        encoding="utf-8",
    )
    org_bypass = tmp_path / ORG_DOMAIN_ROOT / "network" / "bypass.py"
    org_bypass.parent.mkdir(parents=True)
    org_bypass.write_text('def raw_revoke(rpc, tid):\n    return rpc.request("member-revoke", {"tailnetId": tid})\n', encoding="utf-8")
    go_file = tmp_path / GO_MEMBERSHIP_ROOT / "operations.go"
    go_file.parent.mkdir(parents=True)
    go_file.write_text(
        'package membership\nfunc IsOp(op string) bool {\n    switch op {\n    case "membership-init", "personal-init":\n        return true\n    }\n    return false\n}\n'
        'func (m *Manager) localLocked(op string) error {\n    switch op {\n    case "member-revoke":\n        return nil\n    case "member-revoke":\n        return nil\n    }\n    return nil\n}\n'
        'func (m *Manager) CreatePersonalTailnet(bindingKind string) error { return nil }\n',
        encoding="utf-8",
    )
    py_rules = {h.rule for h in scan_python_trees(tmp_path, (TAILNET_SERVICE_ROOT, ORG_DOMAIN_ROOT))}
    assert {"alternate-lifecycle-rpc", "alternate-lifecycle-impl", "alternate-lifecycle-dispatch"} <= py_rules
    go_rules = {h.rule for h in scan_go_tree(tmp_path, GO_MEMBERSHIP_ROOT)}
    assert {"go-unexpected-wire-op", "go-duplicate-lifecycle-case", "go-alternate-lifecycle-func", "go-business-divergence-token"} <= go_rules


def test_scanner_fails_when_configured_source_root_disappears(tmp_path: Path) -> None:
    for rel_dir in (TAILNET_PORT_ROOT, TAILNET_SERVICE_ROOT):
        stub = tmp_path / rel_dir / "__init__.py"
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text("", encoding="utf-8")
    missing_org = scan_python_trees(tmp_path)
    assert [(v.rule, v.path) for v in missing_org] == [("missing-scan-root", ORG_DOMAIN_ROOT.as_posix())]

    (tmp_path / ORG_DOMAIN_ROOT).mkdir(parents=True, exist_ok=True)
    empty_org = scan_python_trees(tmp_path)
    assert [(v.rule, v.path) for v in empty_org] == [("empty-scan-root", ORG_DOMAIN_ROOT.as_posix())]

    missing_go = scan_go_tree(tmp_path)
    assert [(v.rule, v.path) for v in missing_go] == [("missing-scan-root", GO_MEMBERSHIP_ROOT.as_posix())]

    (tmp_path / GO_MEMBERSHIP_ROOT).mkdir(parents=True, exist_ok=True)
    empty_go = scan_go_tree(tmp_path)
    assert [(v.rule, v.path) for v in empty_go] == [("empty-scan-root", GO_MEMBERSHIP_ROOT.as_posix())]


def test_scanner_catches_org_domain_registry_type_classification_without_flagging_neutral_kinds(
    tmp_path: Path,
) -> None:
    org_file = tmp_path / ORG_DOMAIN_ROOT / "network" / "classification.py"
    org_file.parent.mkdir(parents=True)
    org_file.write_text(
        'def decide(registry_entry, record, org_record):\n'
        '    if registry_entry.get("type") == "organization":\n'
        '        return "org"\n'
        '    if record["type"] in ("personal", "team"):\n'
        '        return "special"\n'
        '    match org_record.type:\n'
        '        case "enterprise":\n'
        '            return "ent"\n'
        '        case _:\n'
        '            return "other"\n',
        encoding="utf-8",
    )
    hits = scan_python_trees(tmp_path, (ORG_DOMAIN_ROOT,))
    branch_lines = {h.line for h in hits if h.rule == "business-classification-branch"}
    assert {2, 4, 6} <= branch_lines


@pytest.mark.parametrize(
    ("rel_path", "snippet"),
    [
        ("src/mobe/core/edge/services/tailnet/credentials/workflow.py", 'def run(op):\n    if op.kind == "enroll":\n        return "ok"\n    if op.kind == "retire":\n        return "done"\n'),
        ("src/mobe/core/edge/services/tailnet/sidecar/rpc.py", "import inspect\ndef accepts(param):\n    return param.kind == inspect.Parameter.VAR_KEYWORD\n"),
        ("src/mobe/core/edge/services/tailnet/maintenance/store.py", 'def read(entry):\n    if entry.kind != "doc":\n        return None\n    return entry.name\n'),
        ("src/mobe/core/domain/cells/kinds/org/network/join/steps.py", 'def exec_step(step):\n    if step.kind == "join-org":\n        return {"kind": step.kind}\n    return None\n'),
        ("src/mobe/core/domain/cells/kinds/org/mesh.py", 'ORG_WIRE_TYPE = "orgfs-sync"\ndef accept(raw, msg):\n    if raw.get("type") != ORG_WIRE_TYPE:\n        return False\n    return msg.get("type") == "orgfs-announce"\n'),
        ("src/mobe/core/edge/services/tailnet/lifecycle/service.py", "class TailnetService:\n    def create(self, target, seed, op):\n        return create_tailnet(target=target, seed=seed, op=op)\n"),
        ("src/mobe/core/edge/services/tailnet/lifecycle/create.py", 'def create_tailnet(target, seed, op, rpc):\n    if not op.operation_id:\n        raise ValueError("missing")\n    if not target.owns_network:\n        return None\n    return rpc.request("membership-init", {"tailnetId": target.tailnet_id})\n'),
        ("src/mobe/core/domain/cells/kinds/org/network/orchestrate.py", 'def authorize(role, target, parent_org):\n    if role != "owner":\n        raise PermissionError("owner required")\n    if not target.owns_network or parent_org is not None:\n        return False\n    return True\n'),
    ],
)
def test_scanner_negative_controls_allow_neutral_kinds_and_ordinary_wrappers(
    tmp_path: Path, rel_path: str, snippet: str
) -> None:
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(snippet, encoding="utf-8")
    assert scan_python_trees(tmp_path, (Path(rel_path).parent,)) == []


@pytest.mark.parametrize("operation", sorted(AUTHORITY_OPS))
def test_authority_operations_cannot_be_dispatched_outside_the_tailnet_service(tmp_path, operation):
    path = tmp_path / ORG_DOMAIN_ROOT / "alternative.py"
    path.parent.mkdir(parents=True)
    path.write_text(f"def run(rpc):\n    return rpc.request({operation!r}, {{}})\n", encoding="utf-8")
    hits = scan_python_trees(tmp_path, (ORG_DOMAIN_ROOT,))
    assert any(hit.rule == "alternate-lifecycle-rpc" and operation in hit.symbol for hit in hits)
