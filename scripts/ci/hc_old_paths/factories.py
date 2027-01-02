"""Resolve request targets from literal factory callers and comprehensions."""

from __future__ import annotations

import ast
from itertools import islice
from typing import TYPE_CHECKING

from .compatibility import FACTORY_TRANSITIONS
from .rules import API_START_CONSTANT, REQUEST_ENTRY, RETIRED_METHODS, Finding, argument, bindings, dotted, fingerprint, literal, local_nodes

if TYPE_CHECKING:
    from .python import PythonSurface

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)
DECLARED_FACTORY = 'mobe.core.edge.api.request_catalog.daemon.declared.declared_spec'
REVIEW = 'unresolved MethodSpec target'
ALTERNATIVE = 'use an explicit request catalog declaration'


def enclosing(node, parents):
    while node in parents:
        node = parents[node]
        yield node


READ_ONLY_CALLS = {'tuple', 'frozenset', 'sorted', 'len', 'set', 'list', 'dict', 'iter', 'enumerate'}
READ_ONLY_METHODS = {'keys', 'items', 'values', 'get', 'copy', 'count', 'index'}


def mutable_source(value):
    return isinstance(value, (ast.List, ast.Set, ast.Dict)) or (
        isinstance(value, ast.Call) and dotted(value.func) == 'sorted'
    )


def effects(statement, aliases):
    """Track possible container origins separately from provable literal values."""
    writes, mutated = set(), set()

    def walk(node, origins, optional=False):
        def mutate(target):
            mutated.update(origins.get(dotted(target), ()))

        if isinstance(node, (*FUNCTIONS, ast.ClassDef, ast.Lambda)):
            return
        if isinstance(node, ast.If):
            walk(node.test, origins, optional)
            taken, skipped = origins.copy(), origins.copy()
            for branch, state in ((node.body, taken), (node.orelse, skipped)):
                for item in branch:
                    walk(item, state, optional)
            for name in taken.keys() | skipped.keys():
                origins[name] = taken.get(name, set()) | skipped.get(name, set())
            return

        children = (node.iter, *node.ifs) if isinstance(node, ast.comprehension) else ast.iter_child_nodes(node)
        conditional = optional or isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.Match))
        for child in children:
            walk(child, origins, conditional)
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            writes.add(node.id)
        elif isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
            mutate(node.value)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr not in READ_ONLY_METHODS:
                mutate(node.func.value)
            if dotted(node.func) not in READ_ONLY_CALLS:
                for value in (*node.args, *(kw.value for kw in node.keywords)):
                    mutate(value.value if isinstance(value, ast.Starred) else value)
        elif isinstance(node, ast.AugAssign):
            mutate(node.target)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            value = node.value
            sources = {value} if mutable_source(value) else origins.get(dotted(value), set())
            for target in targets:
                if isinstance(target, ast.Name):
                    origins[target.id] = sources | origins.get(target.id, set()) if optional else sources
                elif isinstance(target, (ast.Attribute, ast.Subscript)):
                    mutated.update(sources)

    walk(statement, aliases)
    return writes, mutated


def assigned(body, before, inherited=None):
    frame = {} if inherited is None else inherited.copy()
    aliases = {name: {value} for name, value in frame.items() if mutable_source(value)}
    for statement in body:
        if statement.lineno >= before:
            break
        writes, mutated = effects(statement, aliases)
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else (statement.target,)
            value = statement.value
            if isinstance(value, ast.Name):
                value = frame.get(value.id)
            value = value or ast.Constant(None)
            for target in targets:
                if isinstance(target, ast.Name):
                    frame[target.id] = value
                    writes.discard(target.id)
        for name in writes | {name for name, value in frame.items() if value in mutated}:
            frame[name] = ast.Constant(None)
    return frame


def iterable(node, bindings, depth=0):
    if depth > 12:
        return None
    if isinstance(node, ast.Name) and node.id in bindings:
        return iterable(bindings[node.id], bindings, depth + 1)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return node.elts if not any(isinstance(item, ast.Starred) for item in node.elts) else None
    if isinstance(node, ast.Dict):
        return node.keys if all(key is not None for key in node.keys) else None
    if isinstance(node, ast.Call) and not node.keywords:
        if dotted(node.func) in {'tuple', 'frozenset', 'sorted'} and len(node.args) == 1:
            return iterable(node.args[0], bindings, depth + 1)
        if isinstance(node.func, ast.Attribute) and node.func.attr in {'items', 'keys'} and not node.args:
            base = node.func.value
            data = bindings.get(dotted(base), base)
            if isinstance(data, ast.Dict):
                keys = [key for key in data.keys if key is not None]
                if len(keys) == len(data.keys):
                    if node.func.attr == 'keys':
                        return keys
                    return [ast.Tuple(elts=[key, value]) for key, value in zip(keys, data.values, strict=True)]
    return None


def unpack(target, value, bindings):
    if isinstance(target, ast.Name):
        bindings[target.id] = value
    elif isinstance(target, (ast.Tuple, ast.List)):
        items = iterable(value, bindings)
        if items is None or len(items) != len(target.elts):
            items = [ast.Constant(None)] * len(target.elts)
        for name, item in zip(target.elts, items, strict=True):
            unpack(name, item, bindings)


def comprehension_frames(generators, bindings):
    if not generators:
        yield bindings
        return
    head, *rest = generators
    items = iterable(head.iter, bindings)
    for item in items if items is not None else (ast.Constant(None),):
        frame = bindings.copy()
        unpack(head.target, item, frame)
        yield from comprehension_frames(rest, frame)


def context_frames(node, ancestors, parameters):
    frames = [parameters]
    for owner in reversed(ancestors):
        if isinstance(owner, ast.Module):
            end = float('inf') if any(isinstance(part, FUNCTIONS) for part in ancestors) else node.lineno
            frames = [assigned(owner.body, end) | frame for frame in frames]
        elif isinstance(owner, FUNCTIONS):
            inputs = {arg.arg: ast.Constant(None) for arg in (*owner.args.posonlyargs, *owner.args.args,
                                                              *owner.args.kwonlyargs)}
            frames = [assigned(owner.body, node.lineno, frame | inputs | parameters) for frame in frames]
        elif isinstance(owner, COMPREHENSIONS):
            frames = list(islice((result for frame in frames
                                  for result in comprehension_frames(owner.generators, frame)), 257))
            if len(frames) > 256:
                return [{}]
    return frames


def call_parameters(call, function, frame):
    args = (*function.args.posonlyargs, *function.args.args)
    defaults = [None] * (len(args) - len(function.args.defaults)) + list(function.args.defaults)
    defaults += function.args.kw_defaults
    values = {}
    for index, (arg, default) in enumerate(zip((*args, *function.args.kwonlyargs), defaults, strict=True)):
        node = argument(call, index, arg.arg)
        if node is None:
            node = default
        value = literal(node, frame)
        values[arg.arg] = ast.Constant(value if isinstance(value, (str, bool, int, float)) else None)
    return values


def resolve_methods(target, frames):
    return {literal(target, frame) for frame in frames}


def check_names(visitor, node, values):
    for method in sorted(RETIRED_METHODS.intersection(values)):
        visitor.findings.append(Finding(visitor.path, node.lineno, f'retired RPC {method}', REQUEST_ENTRY))
    return all(isinstance(value, str) and value for value in values)


def forwards_original_name(fn, statement, target):
    if fn is None or not isinstance(statement, ast.Return) or statement not in fn.body or dotted(target) != 'name':
        return False
    prior = fn.body[:fn.body.index(statement)]
    return not bindings(prior, 'name') and not any(isinstance(node, ast.Return) for node in local_nodes(prior))


def check_factories(visitor: PythonSurface) -> None:
    parents = visitor.parents
    consumed = set()
    for node, target, origin, owner, signature in visitor.method_sites:
        if origin == API_START_CONSTANT:
            continue
        ancestors = tuple(enclosing(node, parents))
        fn = next((parent for parent in ancestors if isinstance(parent, FUNCTIONS)), None)
        values = resolve_methods(target, context_frames(node, ancestors, {}))
        if check_names(visitor, node, values):
            continue
        calls = visitor.local_calls[fn.name] if fn else ()
        statement = next(parent for parent in ancestors if isinstance(parent, ast.stmt))
        for site in calls or (node,):
            site_ancestors = tuple(enclosing(site, parents))
            if site is not node:
                values = {method for frame in context_frames(site, site_ancestors, {})
                          for method in resolve_methods(target, context_frames(node, ancestors,
                                                                               call_parameters(site, fn, frame)))}
                if check_names(visitor, site, values):
                    continue
            source = next(parent for parent in site_ancestors if isinstance(parent, ast.stmt))
            scope = '.'.join(part.name for part in reversed(site_ancestors)
                             if isinstance(part, (*FUNCTIONS, ast.ClassDef))) or '<module>'
            key = (visitor.path, owner, signature, fingerprint(statement), REVIEW,
                   scope, fingerprint(source), fingerprint(site))
            if key in FACTORY_TRANSITIONS and key not in consumed and forwards_original_name(fn, statement, target):
                consumed.add(key)
            else:
                visitor.findings.append(Finding(visitor.path, site.lineno, REVIEW, ALTERNATIVE))
    for key in set(FACTORY_TRANSITIONS) - consumed:
        if key[0] == visitor.path:
            visitor.findings.append(Finding(visitor.path, 1, f'unused factory compatibility allowance in {key[1]}',
                                            'remove the unused factory allowance'))
