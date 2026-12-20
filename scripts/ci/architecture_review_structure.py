"""Declarative replay parameters and AST facts for architecture review."""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from scripts.refactor.transforms.common import ModuleIndex, STAGES
from scripts.refactor.validate_manifest import validate_manifest

COMMON = {'rule_id', 'kind', 'stage', 'status', 'expected_matches', 'reason'}
FIELDS = {
    'import_module': {'old_module', 'new_module', 'old_symbol', 'new_symbol'},
    'import_symbol': {'old_module', 'new_module', 'old_symbol', 'new_symbol'},
    'layout_move': {'moves', 'sync_imports'},
    'symbol_extract': {'source_path', 'source_sha256', 'symbols', 'target_path', 'target_mode', 'dependencies'},
    'facade_export': {'facade_path', 'facade_module', 'provider_module', 'symbol'},
    'member_rename': {'class_path', 'class_name', 'old_name', 'new_name', 'paths'},
}


def safe_path(path):
    if (not isinstance(path, str) or not path or path.startswith('/') or '\\' in path or
            any(part in {'', '.', '..', '.git'} for part in path.split('/')) or
            any(ord(character) < 32 for character in path)):
        raise ValueError('Replay requires canonical repository-relative paths')
    return path


def identifier(value, *, dotted=False):
    return isinstance(value, str) and len(value) <= 240 and all(
        part.isidentifier() for part in (value.split('.') if dotted else [value]))


def valid_import(rule):
    return all(identifier(rule.get(key), dotted=True) for key in ('old_module', 'new_module'))


def validate_replay(manifest, base):
    try:
        invalid = validate_manifest(manifest)
    except (TypeError, ValueError, AttributeError):
        invalid = True
    if invalid:
        raise ValueError('Invalid LibCST manifest')
    if manifest['baseline_commit'] != base:
        raise ValueError('LibCST manifest baseline must equal the exact PR base')
    for rule in manifest['rules']:
        kind = rule['kind']
        if kind not in FIELDS or set(rule) - COMMON - FIELDS[kind]:
            raise ValueError('Replay rule contains unsupported parameters or handwritten code')
        if kind in ('import_module', 'import_symbol') and not valid_import(rule):
            raise ValueError('Replay import paths must be module names')
        if kind == 'import_symbol' and not all(identifier(rule[key]) for key in ('old_symbol', 'new_symbol')):
            raise ValueError('Replay import symbols must be identifiers')
        if kind == 'layout_move':
            for move in rule['moves']:
                if set(move) - {'from', 'to', 'from_sha256'}:
                    raise ValueError('Unsupported layout move parameters')
                safe_path(move['from'])
                safe_path(move['to'])
            for sync in rule.get('sync_imports', []):
                if (set(sync) != {'old_module', 'new_module', 'expected_matches'} or not valid_import(sync) or
                        type(sync['expected_matches']) is not int or sync['expected_matches'] < 1):
                    raise ValueError('Replay consumer sync requires module names and a positive match count')
        if kind == 'symbol_extract':
            for key in ('source_path', 'target_path'):
                path = safe_path(rule[key])
                if not path.endswith('.py') or not all(identifier(part) for part in PurePosixPath(path).with_suffix('').parts):
                    raise ValueError('Replay extraction paths must name Python modules')
            if rule.get('target_mode', 'create') not in {'create', 'append'} or not all(map(identifier, rule['symbols'])):
                raise ValueError('Invalid extraction mode or symbol name')
            for dep in rule['dependencies']:
                if (set(dep) - {'name', 'provision', 'module', 'symbol', 'asname'} or
                        dep['provision'] not in {'import', 'companion'} or
                        any(not identifier(value, dotted=key == 'module') for key, value in dep.items() if key != 'provision')):
                    raise ValueError('Replay extraction dependencies must be static names')
        if kind == 'facade_export':
            safe_path(rule['facade_path'])
            if not all(identifier(rule[key], dotted=True) for key in ('facade_module', 'provider_module')) or not identifier(rule['symbol']):
                raise ValueError('Replay facade parameters must be static names')
        if kind == 'member_rename':
            class_path = safe_path(rule['class_path'])
            if not class_path.endswith('.py'):
                raise ValueError('Replay member_rename class_path must be a Python file')
            if not all(identifier(rule[key]) for key in ('class_name', 'old_name', 'new_name')) or rule['old_name'] == rule['new_name']:
                raise ValueError('Replay member_rename requires distinct identifier names')
            paths = rule['paths']
            if not isinstance(paths, list) or not paths or len(paths) > 500 or len(set(paths)) != len(paths):
                raise ValueError('Replay member_rename paths must be a unique non-empty list of at most 500 files')
            for path in paths:
                if not safe_path(path).endswith('.py'):
                    raise ValueError('Replay member_rename paths must be Python files')
    return [stage for stage in STAGES if any(rule['stage'] == stage for rule in manifest['rules'])]


def module_names(paths):
    return ModuleIndex([path for path in paths if path.endswith('.py')])


def ast_facts(path, data, index):
    module = index.module_of(path) if path.endswith('.py') else None
    if not module or data is None:
        return set(), set(), set()
    tree = ast.parse(data, filename=path)
    package = index.package_of_module(module, path.endswith('__init__.py'))
    symbols, imports, bindings = set(), set(), {}
    explicit_exports = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            names = {target.id for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                     if isinstance(target, ast.Name)}
            symbols.update(names)
            if '__all__' in names and isinstance(node.value, (ast.List, ast.Tuple)):
                explicit_exports = {value.value for value in node.value.elts
                                    if isinstance(value, ast.Constant) and identifier(value.value)}
            if '_FACADE_EXPORTS' in names and isinstance(node.value, ast.Dict):
                for name, provider in zip(node.value.keys, node.value.values, strict=True):
                    if (isinstance(name, ast.Constant) and identifier(name.value) and
                            isinstance(provider, ast.Constant) and identifier(provider.value, dotted=True)):
                        bindings[name.value] = f'{provider.value}.{name.value}'
        elif isinstance(node, ast.Import):
            bindings.update((alias.asname or alias.name.partition('.')[0], alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = index.resolve_relative(package, node.level, node.module)
            if target and target != '__future__':
                bindings.update((alias.asname or alias.name, f'{target}.{alias.name}') for alias in node.names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = index.resolve_relative(package, node.level, node.module)
            if target:
                imports.add(target)
                imports.update(candidate for alias in node.names if index.is_module(candidate := f'{target}.{alias.name}'))
    if explicit_exports is None:
        explicit_exports = ({name for name in symbols | bindings.keys() if not name.startswith('_')}
                            if path.endswith(('__init__.py', '/interface.py')) else set())
    exported = {(module, name, bindings.get(name, f'{module}.{name}')) for name in explicit_exports}
    return symbols, {(module, target) for target in imports}, exported


def structural_summary(manifest, outcomes, moves, before, after, base_index, replay_index):
    facts_before = {path: ast_facts(path, data, base_index) for path, data in before.items()}
    facts_after = {path: ast_facts(path, data, replay_index) for path, data in after.items()}
    rules = {rule['rule_id']: rule for rule in manifest['rules']}
    mappings, rewrites, relative_rewrites, member_renames = [], [], [], []
    for outcome in outcomes:
        rule = rules[outcome['rule_id']]
        kind = rule['kind']
        if kind in ('import_module', 'import_symbol'):
            source, target = rule['old_module'], rule['new_module']
            if kind == 'import_symbol':
                source += '.' + rule['old_symbol']
                target += '.' + rule['new_symbol']
                mappings.append({'from': source, 'to': target})
            rewrites.append({'from': source, 'to': target, 'matches': outcome['matches']})
        if kind == 'layout_move':
            rewrites.extend(outcome['detail']['import_rewrites'])
            relative_rewrites.extend(outcome['detail']['relative_import_rewrites'])
        if kind == 'symbol_extract':
            source, target = rule['source_path'], rule['target_path']
            for symbol in rule['symbols']:
                mappings.append({'from': f'{base_index.module_of(source)}.{symbol}',
                                 'to': f'{replay_index.module_of(target)}.{symbol}'})
        if kind == 'member_rename':
            module = base_index.module_of(rule['class_path']) or replay_index.module_of(rule['class_path'])
            owner = f'{module}.{rule["class_name"]}' if module else rule['class_name']
            mappings.append({'from': f'{owner}.{rule["old_name"]}', 'to': f'{owner}.{rule["new_name"]}'})
            member_renames.append({
                'class': owner,
                'from': rule['old_name'],
                'to': rule['new_name'],
                'matches': outcome['matches'],
            })
    origins = {}
    for source, target in moves:
        origins[target] = origins.pop(source, source)
    for target, source in sorted(origins.items()):
        old_module, new_module = base_index.module_of(source), replay_index.module_of(target)
        if not old_module or not new_module:
            continue
        for symbol in sorted(facts_before[source][0] & facts_after[target][0]):
            mappings.append({'from': f'{old_module}.{symbol}', 'to': f'{new_module}.{symbol}'})

    def delta(position):
        old = {entry for facts in facts_before.values() for entry in facts[position]}
        new = {entry for facts in facts_after.values() for entry in facts[position]}
        return [{'change': action, 'binding': entry} for action, entries in
                [('removed', old - new), ('added', new - old)] for entry in sorted(entries)]

    return {'tool': 'LibCST', 'file_moves': [{'from': old, 'to': new} for old, new in moves],
            'symbol_mappings': mappings, 'import_rewrites': rewrites, 'relative_import_rewrites': relative_rewrites,
            'member_renames': member_renames, 'module_boundaries': delta(1), 'public_surface': delta(2)}
