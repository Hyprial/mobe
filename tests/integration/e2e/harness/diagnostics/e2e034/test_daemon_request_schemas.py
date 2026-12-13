"""AST and runtime validation of E2E-034 daemon request calls against declared schemas.

Decision record (E2E-034 daemon request schema guard, 2026-12-11):
- Dynamically scans contract/e2e/run-org-network-membership.py plus every
  contract/e2e/_org_network_membership_*.py file against
  mobe.kernel.daemon_request_declarations() so no hand-written method or
  call-site list can drift from the runner.
- Builds the transitive request-wrapper set starting from daemon_request_once
  (following functions that forward method and params parameters straight
  through plus module/local aliases such as _daemon_request = daemon_request
  and call = request_fn or daemon_request) so non-literal method arguments
  cannot escape detection.
- Validates every request call site's dict-literal keys (no variables,
  **spread, computed keys, missing required keys, or undeclared keys) and
  every literal constant value using jsonschema from the locked environment.
- Exports one shared runtime helper assert_valid_daemon_request_params for
  E2E-034 test fakes so non-constant runtime values are validated when tests
  drive those paths.
- Not covered: CLI invocations (daemon.command(...), mobe org ...) and the
  shape of daemon responses/results.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from mobe.kernel import daemon_request_declarations

ROOT = Path(__file__).resolve().parents[6]
E2E_DIR = ROOT / "contract/e2e"


@dataclass(frozen=True, slots=True)
class WrapperSpec:
    """Positional and keyword parameter locations for a request wrapper."""

    method_idx: int
    params_idx: int
    method_kw: str
    params_kw: str


@dataclass(frozen=True, slots=True)
class CallSite:
    """One statically discovered daemon request call site."""

    stem: str
    lineno: int
    method: str


@dataclass(frozen=True, slots=True)
class ScanReport:
    """All discovered call sites and every static violation across scanned sources."""

    sites: tuple[CallSite, ...]
    errors: tuple[str, ...]


@cache
def declared_params_schemas() -> dict[str, dict[str, Any]]:
    """Return {method_name: paramsSchema} from mobe.kernel.daemon_request_declarations."""

    return {
        entry["name"]: entry["paramsSchema"]
        for entry in daemon_request_declarations()
    }


def assert_valid_daemon_request_params(method: str, params: Any) -> None:
    """Validate runtime daemon request params against the declared paramsSchema."""

    schemas = declared_params_schemas()
    if method not in schemas:
        raise AssertionError(f"undeclared daemon request method: {method}")
    try:
        jsonschema.validate(instance=params, schema=schemas[method])
    except jsonschema.ValidationError as error:
        raise AssertionError(
            f"daemon request {method} params failed declared schema: {error.message}"
        ) from None


def _e2e034_source_files() -> list[Path]:
    return [
        E2E_DIR / "run-org-network-membership.py",
        *sorted(E2E_DIR.glob("_org_network_membership_*.py")),
    ]


def _callee_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return None


def _call_arg(call: ast.Call, pos_idx: int, kw_name: str) -> ast.AST | None:
    if pos_idx < len(call.args):
        return call.args[pos_idx]
    for kw in call.keywords:
        if kw.arg == kw_name:
            return kw.value
    return None


def _alias_targets(assign: ast.Assign, wrappers: Mapping[str, WrapperSpec]) -> list[tuple[str, WrapperSpec]]:
    spec: WrapperSpec | None = None
    if isinstance(assign.value, ast.Name) and assign.value.id in wrappers:
        spec = wrappers[assign.value.id]
    elif isinstance(assign.value, ast.BoolOp) and isinstance(assign.value.op, ast.Or):
        for option in assign.value.values:
            if isinstance(option, ast.Name) and option.id in wrappers:
                spec = wrappers[option.id]
                break
    if spec is None:
        return []
    found: list[tuple[str, WrapperSpec]] = []
    for target in assign.targets:
        if isinstance(target, ast.Name):
            found.append((target.id, spec))
    return found


def _discover_wrappers(
    trees: Mapping[str, ast.AST],
) -> tuple[dict[str, WrapperSpec], set[tuple[str, int]], dict[tuple[str, int], dict[str, WrapperSpec]]]:
    wrappers: dict[str, WrapperSpec] = {
        "daemon_request_once": WrapperSpec(0, 1, "method", "params"),
    }
    passthrough_calls: set[tuple[str, int]] = set()
    changed = True
    while changed:
        changed = False
        for stem, tree in trees.items():
            if isinstance(tree, ast.Module):
                for stmt in tree.body:
                    if isinstance(stmt, ast.Assign):
                        for alias_name, spec in _alias_targets(stmt, wrappers):
                            if alias_name not in wrappers:
                                wrappers[alias_name] = spec
                                changed = True
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                pos_params = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args)]
                param_index = {name: idx for idx, name in enumerate(pos_params)}
                for sub in ast.walk(node):
                    if not isinstance(sub, ast.Call):
                        continue
                    callee = _callee_name(sub.func)
                    if callee not in wrappers:
                        continue
                    target_spec = wrappers[callee]
                    m_arg = _call_arg(sub, target_spec.method_idx, target_spec.method_kw)
                    p_arg = _call_arg(sub, target_spec.params_idx, target_spec.params_kw)
                    if (
                        isinstance(m_arg, ast.Name)
                        and isinstance(p_arg, ast.Name)
                        and m_arg.id in param_index
                        and p_arg.id in param_index
                    ):
                        passthrough_calls.add((stem, id(sub)))
                        new_spec = WrapperSpec(
                            param_index[m_arg.id],
                            param_index[p_arg.id],
                            m_arg.id,
                            p_arg.id,
                        )
                        if node.name not in wrappers:
                            wrappers[node.name] = new_spec
                            changed = True

    local_aliases: dict[tuple[str, int], dict[str, WrapperSpec]] = {}
    for stem, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            scoped: dict[str, WrapperSpec] = {}
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign):
                    for alias_name, spec in _alias_targets(sub, wrappers):
                        scoped[alias_name] = spec
            if scoped:
                local_aliases[(stem, id(node))] = scoped
    return wrappers, passthrough_calls, local_aliases


def _extract_literal_constant(node: ast.AST) -> tuple[bool, Any]:
    if isinstance(node, ast.Constant):
        return True, node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        val = node.operand.value
        return True, (-val if isinstance(node.op, ast.USub) else +val)
    return False, None


def _validate_params_ast(
    stem: str,
    lineno: int,
    method: str,
    params_node: ast.AST | None,
    schema: Mapping[str, Any],
) -> list[str]:
    errors: list[str] = []
    required = list(schema.get("required", ()))
    properties = schema.get("properties")
    prop_map = properties if isinstance(properties, Mapping) else {}
    additional = schema.get("additionalProperties", True)

    if params_node is None:
        if required:
            errors.append(
                f"{stem}:{lineno} {method}: missing params (required keys: {', '.join(required)})"
            )
        return errors

    if not isinstance(params_node, ast.Dict):
        errors.append(f"{stem}:{lineno} {method}: params must be a dict literal")
        return errors

    seen_keys: set[str] = set()
    for key_node, val_node in zip(params_node.keys, params_node.values, strict=True):
        if key_node is None:
            errors.append(f"{stem}:{lineno} {method}: params dict must not use **spread")
            continue
        if not (isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)):
            errors.append(f"{stem}:{lineno} {method}: params dict key must be a string constant")
            continue
        key = key_node.value
        seen_keys.add(key)
        if key not in prop_map:
            if additional is False:
                errors.append(
                    f"{stem}:{lineno} {method}: unexpected key {key!r} (additionalProperties is false)"
                )
            else:
                errors.append(f"{stem}:{lineno} {method}: undeclared key {key!r}")
            continue
        is_const, const_val = _extract_literal_constant(val_node)
        if is_const:
            try:
                jsonschema.validate(instance=const_val, schema=prop_map[key])
            except jsonschema.ValidationError as exc:
                errors.append(
                    f"{stem}:{lineno} {method}: literal value for {key!r} failed schema ({exc.message})"
                )

    missing = [key for key in required if key not in seen_keys]
    if missing:
        errors.append(f"{stem}:{lineno} {method}: missing required key(s) {', '.join(missing)}")
    return errors


def _call_params_for_positional_method(call: ast.Call, method_idx: int) -> ast.AST | None:
    if method_idx + 1 < len(call.args):
        return call.args[method_idx + 1]
    for kw in call.keywords:
        if kw.arg == "params":
            return kw.value
    return None


def scan_sources(
    sources: Mapping[str, str],
    schemas: Mapping[str, Mapping[str, Any]] | None = None,
) -> ScanReport:
    """Scan Python source strings for daemon request call sites and schema mismatches."""

    schema_map = declared_params_schemas() if schemas is None else schemas
    trees = {
        stem: ast.parse(text, filename=f"{stem}.py")
        for stem, text in sources.items()
    }
    wrappers, passthrough_calls, local_aliases = _discover_wrappers(trees)

    sites: list[CallSite] = []
    errors: list[str] = []

    for stem, tree in trees.items():
        parent_fn: dict[int, int] = {}

        def _index_parents(node: ast.AST, current_fn: int | None) -> None:
            next_fn = id(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else current_fn
            if isinstance(node, ast.Call) and next_fn is not None:
                parent_fn[id(node)] = next_fn
            for child in ast.iter_child_nodes(node):
                _index_parents(child, next_fn)

        _index_parents(tree, None)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if (stem, id(node)) in passthrough_calls:
                continue

            callee = _callee_name(node.func)
            scoped_wrappers = dict(wrappers)
            fn_id = parent_fn.get(id(node))
            if fn_id is not None and (stem, fn_id) in local_aliases:
                scoped_wrappers.update(local_aliases[(stem, fn_id)])

            if callee is not None and callee in scoped_wrappers:
                spec = scoped_wrappers[callee]
                method_node = _call_arg(node, spec.method_idx, spec.method_kw)
                if not (isinstance(method_node, ast.Constant) and isinstance(method_node.value, str)):
                    errors.append(f"{stem}:{node.lineno} non-literal method in call to {callee}")
                    continue
                method = method_node.value
                sites.append(CallSite(stem=stem, lineno=node.lineno, method=method))
                if method not in schema_map:
                    errors.append(f"{stem}:{node.lineno} {method}: undeclared daemon request method")
                    continue
                params_node = _call_arg(node, spec.params_idx, spec.params_kw)
                errors.extend(
                    _validate_params_ast(stem, node.lineno, method, params_node, schema_map[method])
                )
                continue

            for idx, arg in enumerate(node.args):
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value in schema_map:
                    params_node = _call_params_for_positional_method(node, idx)
                    if params_node is None:
                        continue
                    method = arg.value
                    sites.append(CallSite(stem=stem, lineno=node.lineno, method=method))
                    errors.extend(
                        _validate_params_ast(stem, node.lineno, method, params_node, schema_map[method])
                    )
                    break

    sites.sort(key=lambda item: (item.stem, item.lineno, item.method))
    return ScanReport(sites=tuple(sites), errors=tuple(errors))


def check_source_text(
    stem: str,
    source: str,
    schemas: Mapping[str, Mapping[str, Any]] | None = None,
) -> ScanReport:
    """Run the static request-schema checker on one source string."""

    return scan_sources({stem: source}, schemas=schemas)


def test_e2e034_daemon_request_call_sites_match_declared_schemas() -> None:
    sources = {
        path.stem: path.read_text(encoding="utf-8")
        for path in _e2e034_source_files()
    }
    report = scan_sources(sources)
    discovered_methods = {site.method for site in report.sites}
    assert "service.grant" in discovered_methods
    assert "network.expose" in discovered_methods
    assert not report.errors, "daemon request schema mismatches:\n" + "\n".join(report.errors)


def test_static_checker_rejects_wrong_service_grant_non_literal_method_and_dynamic_params() -> None:
    wrong_service_grant = (
        "def bad_grant(server, org, port, target, name):\n"
        "    return daemon_request_once(\n"
        "        'service.grant',\n"
        "        {'org': org, 'port': port, 'target': target, 'serviceName': name, 'protocol': 'tcp'},\n"
        "    )\n"
    )
    bad_report = check_source_text("sample_wrong_grant", wrong_service_grant)
    assert any("sample_wrong_grant:2 service.grant" in err and "serviceName" in err for err in bad_report.errors)
    assert any("sample_wrong_grant:2 service.grant" in err and "device" in err for err in bad_report.errors)

    non_literal_via_wrapper = (
        "def send_rpc(daemon, meth, body):\n"
        "    return daemon_request_once(meth, body)\n"
        "\n"
        "def caller(daemon, dyn_method):\n"
        "    return send_rpc(daemon, dyn_method, {})\n"
    )
    dyn_report = check_source_text("sample_non_literal", non_literal_via_wrapper)
    assert any("sample_non_literal:5" in err for err in dyn_report.errors)

    bad_params_shapes = (
        "def cases(d, payload, key_var):\n"
        "    daemon_request_once('service.grant')\n"
        "    daemon_request_once('service.grant', payload)\n"
        "    daemon_request_once('service.grant', {**payload})\n"
        "    daemon_request_once('service.grant', {key_var: 'x'})\n"
        "    daemon_request_once('service.grant', {'org': 'o', 'port': 0, 'device': 'd', 'protocol': 'udp'})\n"
    )
    shapes_report = check_source_text("sample_shapes", bad_params_shapes)
    assert any("sample_shapes:2 service.grant" in err for err in shapes_report.errors)
    assert any("sample_shapes:3 service.grant" in err for err in shapes_report.errors)
    assert any("sample_shapes:4 service.grant" in err for err in shapes_report.errors)
    assert any("sample_shapes:5 service.grant" in err for err in shapes_report.errors)
    assert any("sample_shapes:6 service.grant" in err and "port" in err for err in shapes_report.errors)
    assert any("sample_shapes:6 service.grant" in err and "protocol" in err for err in shapes_report.errors)


def test_runtime_schema_helper_accepts_valid_and_rejects_mismatched_params() -> None:
    assert_valid_daemon_request_params(
        "service.grant",
        {"org": "group-a", "port": 9000, "device": "owner/dev-1", "name": "probe", "protocol": "tcp"},
    )
    with pytest.raises(AssertionError, match="service.grant"):
        assert_valid_daemon_request_params(
            "service.grant",
            {"org": "group-a", "port": 9000, "target": "owner/dev-1", "serviceName": "probe", "protocol": "tcp"},
        )
