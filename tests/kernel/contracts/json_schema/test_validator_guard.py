"""AST guard ensuring JSON Schema validators are built only via the one definition.

Decision record (schema-pattern-end-anchor, 2026-12-11):
- Every product module under ``src/mobe`` must validate JSON Schema instances
  through ``mobe.kernel.SchemaValidator`` so ECMA-262 ``$`` end-anchor
  semantics cannot drift across call sites.
- Meta-schema checks (``Draft202012Validator.check_schema``), keyword table
  inspection (``Draft202012Validator.VALIDATORS``), ``FormatChecker()``, and
  exception imports remain permitted; constructing any ``jsonschema`` validator
  class or calling ``jsonschema.validate`` / ``validator_for`` / ``extend`` /
  ``create`` is allowed only in ``src/mobe/kernel/impl/contracts/json_schema.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC_ROOT = ROOT / "src" / "mobe"
ALLOWED_DEFINITION_MODULE = "src/mobe/kernel/impl/contracts/json_schema.py"

VALIDATOR_CLASSES = frozenset(
    {
        "Draft3Validator",
        "Draft4Validator",
        "Draft6Validator",
        "Draft7Validator",
        "Draft201909Validator",
        "Draft202012Validator",
    }
)
FORBIDDEN_FUNCTIONS = frozenset({"validate", "validator_for", "extend", "create"})


def scan_source(source: str, relative_path: str) -> list[str]:
    """Return AST findings where ``source`` builds or calls a raw jsonschema validator."""

    tree = ast.parse(source, filename=relative_path)
    jsonschema_modules: set[str] = set()
    validators_modules: set[str] = set()
    direct_forbidden: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                if alias.name == "jsonschema":
                    jsonschema_modules.add(local)
                elif alias.name == "jsonschema.validators":
                    if alias.asname:
                        validators_modules.add(alias.asname)
                    else:
                        jsonschema_modules.add("jsonschema")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "jsonschema":
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name == "validators":
                        validators_modules.add(local)
                    elif alias.name in VALIDATOR_CLASSES | FORBIDDEN_FUNCTIONS:
                        direct_forbidden[local] = f"jsonschema.{alias.name}"
            elif module == "jsonschema.validators":
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in VALIDATOR_CLASSES | FORBIDDEN_FUNCTIONS:
                        direct_forbidden[local] = f"jsonschema.validators.{alias.name}"

    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in direct_forbidden:
            findings.append(
                f"{relative_path}:{node.lineno}: calls {direct_forbidden[func.id]}"
            )
            continue
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            owner = func.value.id
            if owner in jsonschema_modules and func.attr in VALIDATOR_CLASSES | FORBIDDEN_FUNCTIONS:
                findings.append(
                    f"{relative_path}:{node.lineno}: calls jsonschema.{func.attr}"
                )
            elif owner in validators_modules and func.attr in VALIDATOR_CLASSES | FORBIDDEN_FUNCTIONS:
                findings.append(
                    f"{relative_path}:{node.lineno}: calls jsonschema.validators.{func.attr}"
                )
            continue
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id in jsonschema_modules
            and func.value.attr == "validators"
            and func.attr in VALIDATOR_CLASSES | FORBIDDEN_FUNCTIONS
        ):
            findings.append(
                f"{relative_path}:{node.lineno}: calls jsonschema.validators.{func.attr}"
            )
    return findings


def test_no_raw_jsonschema_validator_construction_outside_definition_module() -> None:
    offenders: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative == ALLOWED_DEFINITION_MODULE:
            continue
        offenders.extend(scan_source(path.read_text(encoding="utf-8"), relative))
    assert offenders == [], "\n".join(offenders)


def test_guard_scanner_catches_raw_constructions_and_allows_metaschema_checks() -> None:
    forbidden_samples = (
        "from jsonschema import Draft202012Validator\nDraft202012Validator({})\n",
        "from jsonschema import Draft7Validator as V\nV({})\n",
        "import jsonschema\njsonschema.validate({}, {})\n",
        "import jsonschema as js\njs.Draft202012Validator({})\n",
        "from jsonschema import validators\nvalidators.validator_for({})\n",
        "import jsonschema.validators\njsonschema.validators.extend(object)\n",
        "from jsonschema.validators import create\ncreate({})\n",
    )
    for snippet in forbidden_samples:
        assert scan_source(snippet, "synthetic.py"), snippet

    allowed_samples = (
        "from jsonschema import Draft202012Validator, FormatChecker\n"
        "Draft202012Validator.check_schema({})\n"
        "_ = Draft202012Validator.VALIDATORS\n"
        "_ = FormatChecker()\n",
        "from mobe.kernel import SchemaValidator\nSchemaValidator({})\n",
    )
    for snippet in allowed_samples:
        assert scan_source(snippet, "synthetic.py") == [], snippet
