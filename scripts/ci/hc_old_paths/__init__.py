"""Offline guard for retired agent entry points and their replacements."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
from collections import Counter
from pathlib import Path, PurePosixPath

from .compatibility import FACTORY_TRANSITIONS, TRANSITIONS
from .python import parse_python, python_file
from .rules import (
    CLIENT, CRITICAL, DECLARATIONS, GUARD, LIFECYCLE, MACHINE, MOCK, OLD_FIELDS, OPENAPI, PI_ENTRY, PI_FILES,
    PROTECTED_SIGNATURES, REQUEST_ENTRY, REQUESTS, RETIRED_METHODS, SCAN_ROOTS, SKIP_DIRS, SKIP_PATHS, TYPES, Finding,
)
from .rules import line_at, source_tokens, ts_parts
from .typescript import pi_dependencies, ts_constant, typescript_file

ROOT = Path(__file__).resolve().parents[3]

def go_file(path: str, text: str, findings: list[Finding]) -> None:
    for case in re.finditer(r'(?m)^\s*case ([^\n]+):', text):
        for part in ts_parts([token for token, _ in source_tokens(case[1])], ','):
            value = ts_constant(part, {})
            if value in RETIRED_METHODS:
                findings.append(Finding(path, line_at(text, case.start(1)), f'retired Go dispatch {value}', REQUEST_ENTRY))


JsonPath = tuple[str | int, ...]
JSON_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\]:,]|[^{}\[\]:,\s"]+')


def json_locations(text: str) -> dict[JsonPath, int]:
    """Index object keys and array entries in a validated JSON document."""
    tokens = iter(JSON_TOKEN.finditer(text))
    locations: dict[JsonPath, int] = {}

    def walk(token: re.Match[str], location: JsonPath, offset: int) -> None:
        locations[location] = offset
        if token[0] == '{':
            key = next(tokens)
            while key[0] != '}':
                next(tokens)
                walk(next(tokens), (*location, json.loads(key[0])), key.start())
                separator = next(tokens)
                key = next(tokens) if separator[0] == ',' else separator
        elif token[0] == '[':
            index = 0
            item = next(tokens)
            while item[0] != ']':
                walk(item, (*location, index), item.start())
                index += 1
                separator = next(tokens)
                item = next(tokens) if separator[0] == ',' else separator

    start = next(tokens)
    walk(start, (), start.start())
    return locations


def json_contract(path: str, text: str, findings: list[Finding]) -> None:
    def report(location: JsonPath, problem: str) -> None:
        while location not in locations:
            location = location[:-1]
        offset = locations[location]
        findings.append(Finding(path, line_at(text, offset), problem, REQUEST_ENTRY, offset))

    def check_schema(method: str, location: JsonPath, schema: dict) -> None:
        if schema.get('additionalProperties') is not False:
            report((*location, 'additionalProperties'), f'{method} parameters must be closed')
        for name in sorted(OLD_FIELDS & schema['properties'].keys()):
            report((*location, 'properties', name), f'legacy {method} parameter {name}')

    def check_parameters(method: str, location: JsonPath, schema: dict) -> None:
        check_schema(method, location, schema)
        if method == 'agent.model.configure':
            check_schema(method, (*location, 'properties', 'configuration'), schema['properties']['configuration'])

    try:
        doc = json.loads(text)
        locations = json_locations(text)
        section = 'x-mobe-methods' if path == OPENAPI else 'methods'
        rows = doc[section]
        if path == MOCK:
            methods = {name: (row, (section, name)) for name, row in rows.items()}
        else:
            methods = {row['name']: (row, (section, index)) for index, row in enumerate(rows)}
            if len(methods) != len(rows):
                raise ValueError('duplicate methods')
        for method in sorted(RETIRED_METHODS & methods.keys()):
            _, location = methods[method]
            report(location if path == MOCK else (*location, 'name'), f'retired RPC {method} is declared')
        for method in REQUESTS:
            row, location = methods[method]
            check_parameters(method, (*location, 'paramsSchema'), row['paramsSchema'])
        if path == OPENAPI:
            paths = doc['paths']
            for route, verbs in paths.items():
                for verb, op in verbs.items():
                    if not isinstance(op, dict):
                        continue
                    route_method = route.removeprefix('/daemon/request/')
                    operation = op.get('operationId')
                    for method in {route_method, operation} & RETIRED_METHODS:
                        location = ('paths', route, verb, 'operationId') if method == operation else ('paths', route, verb)
                        report(location, f'retired RPC {method} is exposed by HTTP')
            for method in REQUESTS:
                route = '/daemon/request/' + method
                op = paths[route]['post']
                location = ('paths', route, 'post')
                if op['operationId'] != method:
                    report((*location, 'operationId'), f'wrong HTTP operation for {method}')
                check_parameters(method, (*location, 'requestBody', 'content', 'application/json', 'schema'),
                                 op['requestBody']['content']['application/json']['schema'])
        if path == MOCK:
            for row, location in methods.values():
                method = row['path'].removeprefix('/daemon/request/')
                if method in RETIRED_METHODS:
                    report((*location, 'path'), f'retired RPC {method} is exposed by mock path')
    except json.JSONDecodeError as error:
        findings.append(Finding(path, error.lineno, 'invalid JSON contract', 'regenerate the request contract'))
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        findings.append(Finding(path, 1, 'incomplete request contract', 'regenerate the request contract'))


def client_shape(path: str, text: str, findings: list[Finding]) -> None:
    for method, shape in REQUESTS.items():
        if path == CLIENT:
            binding = re.search(
                rf"\(\s*params\s*:\s*{shape}\b[^{{]*{{\s*return\s+[\w.]+\s*<\s*\w+\s*>\s*\(\s*['\"]{re.escape(method)}['\"]", text,
            )
            if not binding:
                findings.append(Finding(path, 1, f'missing generated client binding for {method}', REQUEST_ENTRY))
            continue
        declaration = re.search(rf'^export\s+interface\s+{shape}\s*\{{([\s\S]*?)^\}}', text, re.MULTILINE)
        if not declaration:
            findings.append(Finding(path, 1, f'missing generated {shape}', REQUEST_ENTRY))
            continue
        for field in re.finditer(r'\b(mode|headless|replaceInteractive|replace_interactive)\??\s*:', declaration[1]):
            line = line_at(text, declaration.start(1) + field.start())
            findings.append(Finding(path, line, f'legacy generated {shape} parameter {field[1]}', REQUEST_ENTRY))


def check_agent_start(text: str, findings: list[Finding]) -> None:
    try:
        tree = parse_python(LIFECYCLE, text)
    except SyntaxError:
        return
    name = 'AGENT_START'
    writes = [node for node in ast.walk(tree) if
              isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del))
              or isinstance(node, ast.alias) and (node.asname or node.name) == name]
    assignments = [node for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign)) and
                   any(isinstance(target, ast.Name) and target.id == name for target in
                       (node.targets if isinstance(node, ast.Assign) else [node.target]))]
    if len(writes) != 1 or len(assignments) != 1 or not (isinstance(assignments[0].value, ast.Constant)
                                                       and assignments[0].value.value == 'agent.start'):
        findings.append(Finding(LIFECYCLE, getattr(writes[0], 'lineno', 1) if writes else 1,
                                'AGENT_START must resolve to agent.start', 'restore the literal lifecycle constant'))


def scan(root: Path) -> tuple[list[Finding], Counter[str]]:
    findings: list[Finding] = []
    counts: Counter[str] = Counter()
    files: set[str] = set()
    typescript: dict[str, str] = {}
    required = {*CRITICAL, *(path for path, _ in PROTECTED_SIGNATURES), *(path for path, _ in TRANSITIONS),
                *(row[0] for row in FACTORY_TRANSITIONS), OPENAPI, DECLARATIONS, MOCK, CLIENT, TYPES, MACHINE, LIFECYCLE}

    def walk_error(error: OSError) -> None:
        path = Path(error.filename or root).relative_to(root).as_posix()
        findings.append(Finding(path, 1, f'cannot traverse scan root ({type(error).__name__})', 'restore readable source'))

    for directory in SCAN_ROOTS:
        if not (root / directory).is_dir():
            findings.append(Finding(directory, 1, 'missing scan root', 'scan a complete repository tree'))
            continue
        for base, dirs, names in os.walk(root / directory, onerror=walk_error):
            relative = Path(base).relative_to(root)
            dirs[:] = [name for name in dirs if name not in SKIP_DIRS and (relative / name).as_posix() not in SKIP_PATHS]
            for name in names:
                path = (relative / name).as_posix()
                if path == GUARD:
                    continue
                if name in PI_FILES:
                    findings.append(Finding(path, 1, f'retired Pi resource {name} exists', PI_ENTRY))
                    continue
                if Path(name).suffix in {'.py', '.ts', '.tsx', '.mjs', '.js', '.go'}:
                    files.add(path)
    files.update((OPENAPI, DECLARATIONS, MOCK))
    for path in sorted(files | required):
        try:
            text = (root / path).read_text(encoding='utf-8')
        except (OSError, UnicodeError) as error:
            findings.append(Finding(path, 1, f'cannot read required source ({type(error).__name__})', 'restore the source file'))
            continue
        suffix = PurePosixPath(path).suffix
        counts[suffix] += 1
        if path in required and not text.strip():
            findings.append(Finding(path, 1, 'empty required source', 'restore the current entry point'))
            continue
        if suffix == '.py':
            python_file(path, text, findings)
            if path == LIFECYCLE:
                check_agent_start(text, findings)
        elif suffix == '.go':
            go_file(path, text, findings)
        elif suffix == '.json':
            json_contract(path, text, findings)
        else:
            typescript[path] = text
            if path in {CLIENT, TYPES}:
                client_shape(path, text, findings)
    reachable = pi_dependencies(typescript, findings)
    for path, text in typescript.items():
        typescript_file(path, text, findings, pi_dependency=path in reachable)
    if not counts['.py'] or not counts['.ts'] or not counts['.go'] or counts['.json'] != 3:
        findings.append(Finding('.', 1, 'scan coverage incomplete', 'supply Python, TypeScript, Go and all three contracts'))
    return sorted(set(findings)), counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='repository or isolated test mirror')
    findings, counts = scan(parser.parse_args().root)
    for finding in findings:
        print(finding)
    verdict = 'FAIL' if findings else 'PASS'
    print(f'hc-old-paths {verdict} ({sum(counts.values())} files checked, {len(findings)} findings)')
    return int(bool(findings))
