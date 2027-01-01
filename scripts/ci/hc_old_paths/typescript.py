"""Token-based checks for Pi and GUI request entry points.

An unshared merge result can reuse its field dictionary. Its known fields and
incoming keys are the only entries that can change in the next merge. Preserve
all other keys for spread and presence checks. Discard the reuse index when the
object can be aliased, mutated through a property, or restored on block exit.
"""

from __future__ import annotations

import ast
import posixpath
import re
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .rules import (
    MEMBER_CONFIG, OLD_FIELDS, PI, PI_ENTRY, PI_EXTENSION, PI_FILES, REQUEST_ENTRY, REQUESTS, RETIRED_METHODS, TOKEN,
    Finding, check_entry_counts, line_at, source_tokens, ts_argument_lists, ts_parts,
)

TEMPLATE_BOUNDARY = re.compile(r'\\[\s\S]|\$\{|`')
REGEX_LITERAL = re.compile(r'/(?:\\[^\r\n]|\[(?:\\[^\r\n]|[^\]\\\r\n])*\]|[^/\\[\r\n])+/[\w$]*')
REGEX_PREFIX = set('( [ { , ; : ? = ! ~ + - * / % & | ^ < >'.split()) | {
    'return', 'throw', 'yield', 'await', 'case', 'void', 'typeof', 'delete', 'in', 'instanceof',
}
CONTROL_HEADS = {'if', 'for', 'while', 'with', 'switch', 'catch'}


def typescript_tokens(text: str):
    """Group template segments and interpolation code without exposing text as code."""
    position = 0
    modes: list[int | None] = [0]
    controls: list[bool] = []
    previous, regex_allowed = '', True
    while position < len(text):
        depth = modes[-1]
        if depth is None:
            start = position
            while (match := TEMPLATE_BOUNDARY.search(text, position)) and match[0].startswith('\\'):
                position = match.end()
            if match is None:
                return
            position = match.end()
            yield repr(text[start:match.start()]), start
            if match[0] == '`':
                modes.pop()
                previous, regex_allowed = ')', False
                yield ')', match.start()
            else:
                modes.append(0)
                previous, regex_allowed = '(', True
                yield ',', match.start()
                yield '(', match.start()
            continue
        match = TOKEN.search(text, position)
        if match is None:
            return
        token, offset = match[0], match.start()
        position = match.end()
        if token.startswith(('//', '/*')):
            continue
        if token == '/' and len(modes) > 1 and regex_allowed and (match := REGEX_LITERAL.match(text, offset)):
            position = match.end()
            previous, regex_allowed = match[0], False
            yield previous, offset
            continue
        if token.startswith('`'):
            modes.append(None)
            position = offset + 1
            yield '(', offset
            yield '${', offset
        elif token == '}' and len(modes) > 1 and depth == 0:
            modes.pop()
            yield ')', offset
            yield ',', offset
        else:
            if len(modes) > 1:
                modes[-1] = depth + (token == '{') - (token == '}')
            postfix = previous == token and token in {'+', '-'} and text[offset - 1:offset] == token
            regex_allowed = token in REGEX_PREFIX and previous != '.' and not postfix
            if token == '(':
                controls.append(previous in CONTROL_HEADS)
            elif token == ')' and controls:
                regex_allowed = controls.pop()
            previous = token
            yield token, offset


def ts_constant(tokens: list[str], bindings: dict[str, list[str]], depth: int = 0) -> str | None:
    if not tokens or depth > 12:
        return None
    parts = ts_parts(tokens, '+')
    if len(parts) > 1:
        values = [ts_constant(part, bindings, depth + 1) for part in parts]
        return ''.join(value for value in values if value is not None) if None not in values else None
    if tokens[0] == '(' and tokens[-1] == ')':
        if tokens[1:2] == ['${']:
            values = [ts_constant(part, bindings, depth + 1) for part in ts_parts(tokens[2:-1], ',')]
            return ''.join(value for value in values if value is not None) if None not in values else None
        return ts_constant(tokens[1:-1], bindings, depth + 1)
    if len(tokens) != 1:
        return None
    token = tokens[0]
    if token.startswith(('"', "'")):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', SyntaxWarning)
                return ast.literal_eval(token)
        except (ValueError, SyntaxError):
            return None
    return ts_constant(bindings.get(token, []), bindings, depth + 1)


@dataclass(eq=False)
class ObjectValue:
    fields: dict[str, str | ObjectValue | None] = field(default_factory=dict)
    unknown_keys: bool = False
    scope: int = 0
    known_fields: set[str] | None = None

    def obscure_fields(self) -> None:
        self.fields = dict.fromkeys(self.fields)
        self.unknown_keys = True


def merge_objects(before: str | ObjectValue | None, after: str | ObjectValue | None,
                  scope: int, depth: int = 0) -> ObjectValue | None:
    if before is after:
        return before if isinstance(before, ObjectValue) else None
    if depth > 12 or not any(isinstance(value, ObjectValue) for value in (before, after)):
        return None
    left, right = (value if isinstance(value, ObjectValue) else ObjectValue(unknown_keys=True)
                   for value in (before, after))
    if depth == 0 and left.known_fields is not None:
        fields, keys = left.fields, left.known_fields
    else:
        fields, keys = {}, left.fields.keys()
    known_fields = set()
    for key in keys | right.fields.keys():
        old, new = left.fields.get(key), right.fields.get(key)
        value = old if old == new else merge_objects(old, new, scope, depth + 1)
        fields[key] = value
        if value is not None:
            known_fields.add(key)
    return ObjectValue(fields, left.unknown_keys or right.unknown_keys, scope, known_fields)


def group_ends(tokens: list[str]) -> dict[int, int]:
    ends = {}
    stack: list[tuple[int, str]] = []
    close = {'(': ')', '[': ']', '{': '}'}
    for index, token in enumerate(tokens):
        if token in close:
            stack.append((index, close[token]))
        elif stack and token == stack[-1][1]:
            start, _ = stack.pop()
            ends[start] = index
    return ends


def property_path(tokens: list[str], start: int, ends: dict[int, int]) -> tuple[list[list[str]], int]:
    keys = []
    while start < len(tokens):
        if tokens[start] == '.' and start + 1 < len(tokens) and re.fullmatch(r'[\w$]+', tokens[start + 1]):
            keys.append([repr(tokens[start + 1])])
            start += 2
        elif tokens[start] == '[' and (end := ends.get(start)) is not None:
            keys.append(tokens[start + 1:end])
            start = end + 1
        else:
            break
    return keys, start


def assignment_at(tokens: list[str], index: int) -> str:
    tail = ''.join(tokens[index:index + 4])
    if tail.startswith(('==', '=>')):
        return ''
    return next((op for op in ('>>>=', '<<=', '>>=', '**=', '??=', '&&=', '||=', '+=', '-=', '*=', '/=',
                               '%=', '&=', '|=', '^=', '++', '--', '=') if tail.startswith(op)), '')


def generic_end(tokens: list[str], start: int) -> int:
    depth = 0
    for index in range(start, len(tokens)):
        token = tokens[index]
        if token == '>' and tokens[index - 1:index] == ['=']:
            continue
        depth += (token == '<') - (token == '>')
        if not depth:
            return index + 1
        if token == ';':
            break
    return start


def declaration_openings(tokens: list[str], statement_end) -> set[int]:
    openings = set()
    for index, token in enumerate(tokens[:-2]):
        if token not in {'interface', 'type'} or not re.fullmatch(r'[\w$]+', tokens[index + 1]):
            continue
        start = index + 2
        if tokens[start] == '<':
            start = generic_end(tokens, start)
        if token == 'type' and tokens[start:start + 1] == ['=']:
            openings.update(i for i in range(start + 1, statement_end(start + 1, type_expression=True)) if tokens[i] == '{')
        elif token == 'interface':
            if tokens[start:start + 1] == ['extends']:
                start += 1
                while start < len(tokens) and (re.fullmatch(r'[\w$]+', tokens[start]) or tokens[start] in {'.', ',', '<'}):
                    if tokens[start] == '<':
                        end = generic_end(tokens, start)
                        if end == start:
                            break
                        start = end
                    else:
                        start += 1
            if tokens[start:start + 1] == ['{']:
                openings.add(start)
    return openings


def ts_dependencies(path: str, tokens: list[str]) -> set[str]:
    return {
        posixpath.normpath(posixpath.join(posixpath.dirname(path), token[1:-1]))
        for index, token in enumerate(tokens) if index and (tokens[index - 1] in {'from', 'import'} or tokens[index - 2:index] == ['import', '('])
        and token.startswith(('".', "'."))
    }


def pi_ipc_imports(path: str, tokens: list[str]) -> tuple[set[str], set[str]]:
    functions, namespaces = set(), set()
    for index, token in enumerate(tokens[:-1]):
        if token != 'from' or not tokens[index + 1].startswith(('".', "'.")):
            continue
        module = posixpath.normpath(posixpath.join(posixpath.dirname(path), tokens[index + 1][1:-1]))
        if module.removesuffix('.ts').removesuffix('.js') != PI + 'pi_daemon_ipc':
            continue
        if tokens[index - 1] == '}':
            start = next((i for i in range(index - 2, -1, -1) if tokens[i] in {'{', ';'}), -1)
            if start > 0 and tokens[start - 1] == 'import':
                for item in ts_parts(tokens[start + 1:index - 1], ','):
                    if item == ['callDaemon'] or len(item) == 3 and item[:2] == ['callDaemon', 'as']:
                        functions.add(item[-1])
        elif tokens[index - 4:index - 1] == ['import', '*', 'as']:
            namespaces.add(tokens[index - 1])
    return functions, namespaces


@dataclass(eq=False)
class Binding:
    value: list[str] = field(default_factory=list)
    uncertain: bool = False
    reassigned: bool = False
    object_value: ObjectValue | None = None
    parameter: bool = False


@dataclass(frozen=True)
class PropertyWrite:
    site: int
    keys: list[list[str]]
    operator: str
    expression: list[str]
    conditional: bool


class Bindings:
    """Track ordered writes and restore outer values after scanning isolated code."""

    def __init__(self, tokens: list[str], lines: list[int]):
        self.tokens = tokens
        self.lines = lines
        self.scopes: list[dict[str, Binding]] = [{}]
        self.parent = [0]
        self.isolation_owner = [0]
        self.function_owner = [0]
        self.isolation_parent: dict[int, int] = {}
        self.suspensions: dict[int, int] = {}
        self.possible_awaits: dict[int, int] = {}
        self.execution: list[int] = []
        self.isolation_stack: list[int] = []
        self.object_changes: list[dict[ObjectValue, tuple[dict[str, str | ObjectValue | None], bool]]] = []
        self.binding_changes: list[dict[Binding, tuple[list[str], ObjectValue | None, bool]]] = []
        self.forwarders: set[int] = set()
        self.invoke_methods: set[int] = set()
        self.type_scopes: set[int] = set()
        self.conditional_scopes: set[int] = set()
        self.ordered_scopes: set[int] = set()
        self.closures: set[int] = set()
        ends = group_ends(tokens)
        branches = self.literal_branches(ends)
        type_openings = declaration_openings(tokens, self.statement_end)
        self.block: list[int] = []
        self.initializers: dict[int, tuple[Binding, int | None]] = {}
        self.writes: dict[int, tuple[Binding, int | None]] = {}
        self.outer_writes: set[int] = set()
        self.conditional_writes: dict[int, int] = {}
        self.property_writes: dict[int, list[PropertyWrite]] = defaultdict(list)
        openings = {end: start for start, end in ends.items()}
        scope = 0
        regions: list[tuple[int, int]] = []
        member_scopes: set[int] = set()
        class_scopes: set[int] = set()
        class_openings: set[int] = set()
        async_bodies, optional_blocks = set(), set()
        for index, token in enumerate(tokens):
            while regions and index >= regions[-1][0]:
                scope = self.parent[regions.pop()[1]]
            if (branch_end := branches.get(index)) is not None:
                scope = self.add_scope(scope, None, isolated=True)
                regions.append((branch_end, scope))
            if (token == 'await' and scope not in self.type_scopes
                    and tokens[index - 1] != '.' and tokens[index + 1:index + 2] != [':']):
                owner = self.function_owner[scope]
                if owner in async_bodies and self.execution_scope(scope) == self.isolation_owner[owner]:
                    start = index
                    while start and tokens[start - 1] == '(':
                        start -= 1
                    live = self.call_reachability(start, openings, branches)
                    block = scope
                    while block != owner and block not in optional_blocks:
                        block = self.parent[block]
                    if live is not False and (live is None or block != owner):
                        self.possible_awaits.setdefault(owner, index)
                    elif live:
                        self.suspensions[owner] = self.add_scope(scope, None, isolated=True)
            self.block.append(scope)
            self.execution.append(self.execution_scope(scope))
            call = None
            arrow = tokens[max(0, index - 1):index + 1] == ['=', '>']
            if arrow and scope not in self.type_scopes and tokens[index + 1:index + 2] != ['{']:
                end = self.statement_end(index + 1)
                names, _, start = self.parameters(index - 1, openings, type_openings, arrow=True)
                call = self.immediately_called(end, start if start is not None else index - 2, openings, branches, True)
                scope = self.call_scope(scope, names or set(), call, openings, branches)
                regions.append((end, scope))
            elif token == 'class' and tokens[index - 1:index] != ['.']:
                opening = self.class_opening(index + 1, ends)
                if opening is not None:
                    class_openings.add(opening)
                    self.invoke_methods.update(self.class_invokes(opening, ends, type_openings))
            elif token == '{':
                arrow_body = tokens[max(0, index - 2):index] == ['=', '>']
                is_type = index in type_openings or scope in self.type_scopes
                names, function, start = None, '', None
                if not is_type:
                    names, function, start = self.parameters(index - 2 if arrow_body else index, openings,
                                                             type_openings, arrow=arrow_body)
                if not arrow_body and scope in member_scopes and scope not in class_scopes and start is not None:
                    method = self.invoke_method(start)
                    if method is not None:
                        self.invoke_methods.add(method)
                class_body = index in class_openings
                members = class_body or self.object_start(index, scope in member_scopes)
                preceding = openings.get(index - 1, index) if tokens[index - 1:index] == [')'] else index
                end = ends.get(index, index)
                if start is None and arrow_body and names:
                    start = index - 3
                call = None if start is None else self.immediately_called(end + 1, start, openings, branches, arrow_body)
                scope = self.call_scope(scope, names, call, openings, branches)
                if index in branches:
                    self.ordered_scopes.add(scope)
                elif self.control_at(preceding - 1) or tokens[index - 1] in {'else', 'try', 'finally', 'do'}:
                    self.conditional_scopes.add(scope)
                    if tokens[index - 1] != 'try':
                        optional_blocks.add(scope)
                if is_type:
                    self.type_scopes.add(scope)
                if members:
                    member_scopes.add(scope)
                if class_body:
                    class_scopes.add(scope)
                if function == 'invoke':
                    self.forwarders.add(scope)
            elif token == '}':
                scope = self.parent[scope]
            if call is not None and call[1] and scope not in self.isolation_parent:
                async_bodies.add(scope)
        self.type_scopes.update(self.block[opening + 1] for opening in type_openings if opening + 1 < len(tokens))
        for index, token in enumerate(tokens):
            if token not in {'const', 'let', 'var'} or index + 1 >= len(tokens):
                continue
            name = tokens[index + 1]
            if not re.fullmatch(r'[\w$]+', name) or tokens[index - 1:index] == ['.']:
                continue
            scope = self.block[index]
            name_index = index + 1
            start = name_index + 1
            if tokens[start:start + 1] == [':']:
                end = self.statement_end(start + 1)
                start = next((i for i in range(start + 1, end) if tokens[i] == '='), end)
            if start < len(tokens) and tokens[start] == '=' and tokens[start + 1:start + 2] != ['>']:
                initializer = start + 1
            else:
                initializer = None
            binding = self.scopes[scope].setdefault(name, Binding())
            self.initializers[index] = binding, initializer
        for index, token in enumerate(tokens):
            if not re.fullmatch(r'[\w$]+', token):
                continue
            if index and tokens[index - 1] in {'.', 'const', 'let', 'var'}:
                continue
            found = self.lookup(index, token)
            if found is None:
                continue
            owner, binding = found
            keys, end = property_path(tokens, index + 1, ends)
            operator = assignment_at(tokens, end)
            previous = tokens[index - 1] if index else ';'
            site = index - (previous == 'delete')
            before = tokens[site - 1] if site else ';'
            conditional = site not in branches and before in {'else', ')', ':', '?', '&', '|'}
            if keys:
                if previous == 'delete':
                    self.property_writes[end].append(PropertyWrite(index, keys, 'delete', [], conditional))
                elif operator:
                    start = end + len(operator)
                    finish = start if operator in {'++', '--'} else self.statement_end(start)
                    self.property_writes[finish].append(PropertyWrite(index, keys, operator, tokens[start:finish], conditional))
            elif operator:
                scope = self.block[index]
                conditional |= self.within_conditional(index, owner)
                if self.execution[index] != self.isolation_owner[owner]:
                    self.outer_writes.add(index)
                else:
                    while scope != owner and (scope in self.ordered_scopes or scope in self.conditional_scopes):
                        scope = self.parent[scope]
                    if operator != '=' or scope != owner:
                        binding.uncertain = True
                        continue
                    binding.reassigned = True
                self.writes[index] = binding, end + 1 if operator == '=' else None
                if conditional:
                    self.conditional_writes[index] = owner

    def literal_branches(self, ends: dict[int, int]) -> dict[int, int | None]:
        tokens = self.tokens
        branches = {}

        def branch(start: int, live: bool) -> int:
            end = ends[start] + 1 if tokens[start:start + 1] == ['{'] and start in ends else self.statement_end(start)
            branches[start] = None if live else end
            return end + (tokens[end:end + 1] == [';'])

        for index, token in enumerate(tokens):
            if token != 'if' or tokens[index - 1:index] == ['.'] or ends.get(index + 1) != index + 3:
                continue
            condition = tokens[index + 2:index + 3]
            if tokens[index + 1] != '(' or condition not in (['true'], ['false']):
                continue
            live = condition == ['true']
            end = branch(index + 4, live)
            if tokens[end:end + 1] == ['else']:
                branch(end + 1, not live)
        return branches

    def control_at(self, index: int) -> bool:
        return index >= 0 and self.tokens[index] in CONTROL_HEADS

    def class_opening(self, start: int, ends: dict[int, int]) -> int | None:
        tokens = self.tokens
        if start >= len(tokens) or tokens[start] != '{' and not re.fullmatch(r'[\w$]+', tokens[start]):
            return None
        while start < len(tokens) and tokens[start] not in {';', '=', '}'}:
            token = tokens[start]
            if token == '{':
                return start
            if token == '<' and (end := generic_end(tokens, start)) > start:
                start = end
            else:
                start = ends.get(start, start) + 1
        return None

    def class_invokes(self, opening: int, ends: dict[int, int], type_openings: set[int]):
        tokens = self.tokens
        limit = ends.get(opening, opening)
        index = opening + 1
        modifiers = {'abstract', 'declare', 'async', 'static', 'public', 'protected', 'private', 'override',
                     'get', 'set', 'readonly', 'accessor', '*', '#'}
        continued = {'=', '.', ':', '?', '|', '&', '+', '-', '*', '/', '%', ',', '<', 'new', 'await', 'yield',
                     'as', 'satisfies', 'typeof', 'void', 'delete', '!', '~', 'instanceof', 'in'}
        while index < limit:
            name = index
            while name < limit and tokens[name] in modifiers:
                name += 1
            if tokens[name] == 'invoke':
                after = name + 1
                if tokens[after:after + 1] == ['?']:
                    after += 1
                if tokens[after:after + 1] == ['<']:
                    after = generic_end(tokens, after)
                if tokens[after:after + 1] == ['(']:
                    yield name
            initializer = annotation = False
            while index < limit:
                token, previous = tokens[index], tokens[index - 1]
                arrow_return = tokens[index - 2:index] == ['=', '>']
                if index > name and self.lines[index] > self.lines[index - 1] and re.fullmatch(r'[\w$]+|[#*]', token):
                    continues_field = previous in continued or arrow_return or initializer and previous == '>'
                    if not continues_field and token not in {'as', 'satisfies', 'instanceof', 'in'}:
                        break
                if token == '=' and tokens[index + 1:index + 2] != ['>']:
                    initializer = True
                if token == ':' and not initializer:
                    annotation = True
                if token == '<' and not initializer and (after_generic := generic_end(tokens, index)) > index:
                    if annotation:
                        type_openings.update(i for i in range(index, after_generic) if tokens[i] == '{')
                    index = after_generic
                    continue
                end = ends.get(index, index) + 1
                type_group = annotation and not initializer and (
                    token in {'(', '['} or token == '{' and (previous in {':', '|', '&'} or arrow_return)
                )
                if type_group:
                    type_openings.update(i for i in range(index, end) if tokens[i] == '{')
                index = end
                if token == ';' or token == '{' and not (initializer or type_group):
                    break

    def execution_scope(self, scope: int) -> int:
        return max(self.isolation_owner[scope], self.suspensions.get(self.function_owner[scope], 0))

    def add_scope(self, parent: int, parameters: set[str] | None, *, isolated: bool = False) -> int:
        scope = len(self.scopes)
        self.parent.append(parent)
        self.scopes.append({name: Binding(parameter=True) for name in parameters or ()})
        active = self.execution_scope(parent)
        self.isolation_owner.append(scope if isolated else active)
        self.function_owner.append(scope if parameters is not None else self.function_owner[parent])
        if isolated:
            self.isolation_parent[scope] = active
        return scope

    def call_scope(self, parent: int, names: set[str] | None, call: tuple[int, bool] | None,
                   openings: dict[int, int], branches: dict[int, int | None]) -> int:
        live = False if call is None else self.call_reachability(call[0], openings, branches)
        scope = self.add_scope(parent, names, isolated=names is not None and live is False)
        if call is not None:
            self.ordered_scopes.add(scope)
            if live is None:
                self.conditional_scopes.add(scope)
        elif names is not None:
            self.closures.add(scope)
        return scope

    def object_start(self, index: int, in_members: bool) -> bool:
        if not index:
            return False
        previous = self.tokens[index - 1]
        return (previous in {'=', '(', '[', ',', '?'} or previous == ':' and in_members
                or previous == 'return' and self.lines[index - 1] == self.lines[index])

    def invoke_method(self, start: int) -> int | None:
        if not start:
            return None
        name = start - 1
        if self.tokens[name] == '>':
            level = 1
            name -= 1
            while name >= 0 and level:
                token = self.tokens[name]
                level += (token == '>') - (token == '<')
                name -= 1
        modifiers = {'abstract', 'declare', 'async', 'static', 'public', 'protected', 'private', 'override', 'get', 'set', '*', '#'}
        prefix = name - 1
        while prefix >= 0 and self.tokens[prefix] in modifiers:
            prefix -= 1
        if prefix >= 0 and self.tokens[name] == 'invoke' and self.tokens[prefix] in {'{', ',', ';', '}'}:
            return name
        return None

    def parameters(self, end: int, openings: dict[int, int], type_openings: set[int], *, arrow: bool
                   ) -> tuple[set[str] | None, str, int | None]:
        tokens = self.tokens
        close = end - 1
        if tokens[close:close + 1] != [')']:
            if close < 0 or not re.fullmatch(r"[\w$]+|[}\]>]|[\"'][\s\S]*", tokens[close]):
                return None, '', None
            index, generic_depth = close, 0
            groups = []
            while index >= 0:
                token = tokens[index]
                start = openings.get(index)
                if not generic_depth and token == ':' and tokens[index - 1:index] == [')'] and index < close:
                    close = index - 1
                    type_openings.update(i for lo, hi in groups for i in range(lo, hi) if tokens[i] == '{')
                    break
                if token == '>' and tokens[index - 1:index] == ['=']:
                    index -= 2
                    continue
                generic_depth += (token == '>') - (token == '<')
                if start is not None and (token in {')', ']'} or token == '}' and (
                    generic_depth or tokens[start - 1] in {':', '|', '&'} or tokens[start - 2:start] == ['=', '>']
                )):
                    groups.append((start, index))
                    index = start - 1
                    continue
                if token in {'[', ';'} or not generic_depth and token in {'{', '}', '=', '(', ':', ',', '?'}:
                    break
                index -= 1
        start = openings.get(close) if tokens[close:close + 1] == [')'] else None
        if start is None:
            if arrow and close >= 0 and re.fullmatch(r'[\w$]+', tokens[close]):
                return {tokens[close]}, '', None
            return None, '', None
        if self.control_at(start - 1):
            return None, '', None
        names = set()
        for part in ts_parts(tokens[start + 1:close], ','):
            if part[:3] == ['.', '.', '.']:
                part = part[3:]
            if part and re.fullmatch(r'[\w$]+', part[0]):
                names.add(part[0])
            elif part[:1] in (['{'], ['[']):
                names.update(token for token in ts_parts(part, '=')[0] if re.fullmatch(r'[\w$]+', token))
        function = tokens[start - 1] if start >= 2 and tokens[start - 2] == 'function' else ''
        return names, function, start

    def immediately_called(self, after: int, start: int, openings: dict[int, int],
                           branches: dict[int, int | None], arrow: bool) -> tuple[int, bool] | None:
        tokens = self.tokens
        if not arrow:
            if tokens[start - 1:start] == ['function']:
                start -= 1
            elif tokens[start - 2:start - 1] == ['function']:
                start -= 2
            else:
                return None
        is_async = tokens[start - 1:start] == ['async']
        start -= is_async
        wrapper = start
        while wrapper > 0 and openings.get(after) == wrapper - 1 and tokens[after:after + 1] == [')']:
            wrapper -= 1
            after += 1
        if wrapper == start or tokens[after:after + 1] != ['(']:
            return None
        previous = tokens[wrapper - 1] if wrapper else ';'
        if (wrapper in branches or previous in {'}', 'else'} or tokens[wrapper - 2:wrapper] == ['=', '>']
                or previous in REGEX_PREFIX and previous not in {'!', '>'} and tokens[wrapper - 2:wrapper - 1] != ['.']
                or previous == ')' and self.control_at(openings.get(wrapper - 1, 0) - 1)):
            return wrapper, is_async
        return None

    def call_reachability(self, start: int, openings: dict[int, int], branches: dict[int, int | None]) -> bool | None:
        tokens = self.tokens
        while start and tokens[start - 1] == 'void':
            start -= 1
        if not start or start in branches:
            return True
        before = tokens[start - 1]
        condition = start - 2
        when = before in {'&', '?'}
        if before in {'&', '|'} and tokens[start - 2:start - 1] == [before]:
            condition -= 1
        elif before == ':':
            index = condition
            nested = 0
            while index >= 0 and tokens[index] not in {';', '=', '(', '[', '{', ',', 'else'}:
                if index in openings:
                    index = openings[index]
                elif tokens[index] == '?' and not nested:
                    break
                else:
                    nested += (tokens[index] == ':') - (tokens[index] == '?')
                index -= 1
            condition = index - 1 if index >= 0 and tokens[index] == '?' else -1
        elif before != '?':
            return None if before in {')', 'else'} else True
        if (condition < 0 or tokens[condition] not in {'true', 'false'}
                or condition and tokens[condition - 1] not in {';', '=', '(', '[', '{', '}', ',', ':', '?', 'return'}):
            return None
        return (tokens[condition] == 'true') == when

    def forwards_method(self, index: int, target: list[str]) -> bool:
        if target != ['method']:
            return False
        found = self.lookup(index, 'method')
        if found is None:
            return False
        scope, binding = found
        return scope in self.forwarders and binding.parameter and not (binding.reassigned or binding.uncertain)

    def lookup(self, index: int, name: str) -> tuple[int, Binding] | None:
        scope = self.block[index]
        while True:
            if name in self.scopes[scope]:
                return scope, self.scopes[scope][name]
            if not scope:
                return None
            scope = self.parent[scope]

    def known(self, index: int, owner: int, binding: Binding) -> bool:
        if binding.uncertain:
            return False
        if binding.reassigned:
            scope = self.block[index]
            while scope != owner:
                if scope in self.closures:
                    return False
                scope = self.parent[scope]
        return True

    def visible(self, index: int) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}
        scope = self.block[index]
        while True:
            for name, binding in self.scopes[scope].items():
                if name not in values:
                    values[name] = binding.value if self.known(index, scope, binding) else []
            if not scope:
                return values
            scope = self.parent[scope]

    def object_value(self, tokens: list[str], index: int, visible: dict[str, list[str]],
                     depth: int = 0) -> ObjectValue | None:
        if depth > 12:
            return None
        if tokens[-2:] == ['as', 'const']:
            tokens = tokens[:-2]
        if tokens[:1] == ['('] and tokens[-1:] == [')']:
            return self.object_value(tokens[1:-1], index, visible, depth + 1)
        if tokens and re.fullmatch(r'[\w$]+', tokens[0]):
            keys, end = property_path(tokens, 1, group_ends(tokens))
            if end == len(tokens):
                return self.object_at(index, tokens[0], keys, visible)
        if tokens[:1] != ['{'] or tokens[-1:] != ['}']:
            return None
        result = ObjectValue(scope=self.block[index])
        for item in ts_parts(tokens[1:-1], ','):
            if item[:3] == ['.', '.', '.']:
                spread = self.object_value(item[3:], index, visible, depth + 1)
                if spread is None or spread.unknown_keys:
                    result.obscure_fields()
                if spread is not None:
                    result.fields.update(spread.fields)
                continue
            if len(item) >= 3 and item[1] == ':':
                name, expression = item[0].strip('"\''), item[2:]
            elif len(item) == 1 and re.fullmatch(r'[\w$]+', item[0]):
                name, expression = item[0], item
            elif item[:1] == ['[']:
                end = group_ends(item).get(0)
                if end is None or item[end + 1:end + 2] != [':']:
                    continue
                name, expression = ts_constant(item[1:end], visible), item[end + 2:]
                if name is None:
                    result.obscure_fields()
                    continue
            else:
                continue
            value = ts_constant(expression, visible)
            result.fields[name] = value if value is not None else self.object_value(expression, index, visible, depth + 1)
        return result

    def object_at(self, index: int, name: str, keys: list[list[str]], visible: dict[str, list[str]]) -> ObjectValue | None:
        match = self.lookup(index, name)
        value = match[1].object_value if match and self.known(index, *match) else None
        for key in keys:
            if not isinstance(value, ObjectValue) or (prop := ts_constant(key, visible)) is None:
                return None
            value = value.fields.get(prop)
        if isinstance(value, ObjectValue):
            value.known_fields = None
            return value
        return None

    def within_conditional(self, index: int, owner: int) -> bool:
        scope = self.block[index]
        region = self.isolation_owner[scope]
        while scope and scope != owner and self.isolation_owner[scope] == region:
            if scope in self.conditional_scopes or self.possible_awaits.get(scope, index) < index:
                return True
            scope = self.parent[scope]
        return False

    def apply_property(self, write: PropertyWrite) -> None:
        index = write.site
        visible = self.visible(index)
        target = self.object_at(index, self.tokens[index], write.keys[:-1], visible)
        if target is None:
            return
        uncertain = write.conditional or self.within_conditional(index, target.scope)
        region = self.execution[index]
        if region and region != self.isolation_owner[target.scope]:
            changes = self.object_changes[-1]
            if target not in changes:
                changes[target] = target.fields.copy(), target.unknown_keys
        key = ts_constant(write.keys[-1], visible)
        if key is None:
            if write.operator == 'delete' and not uncertain:
                target.fields.clear()
            target.obscure_fields()
            return
        if write.operator == 'delete':
            if not uncertain:
                target.fields.pop(key, None)
            elif key in target.fields:
                target.fields[key] = None
            return
        old = target.fields.get(key)
        value = ts_constant(write.expression, visible)
        if write.operator == '=':
            assigned = value if value is not None else self.object_value(write.expression, index, visible)
        elif write.operator == '+=' and isinstance(old, str) and value is not None:
            assigned = old + value
        elif isinstance(old, str) and write.operator in {'&&=', '||=', '??='}:
            assigned = value if write.operator == ('&&=' if old else '||=') else old
        else:
            assigned = None
        if not uncertain or key in target.fields:
            target.fields[key] = None if uncertain and assigned != old else assigned

    def statement_end(self, start: int, *, type_expression: bool = False) -> int:
        stack: list[str] = []
        closing = {'(': ')', '[': ']', '{': '}'}
        if type_expression:
            closing['<'] = '>'
        continued = {'+', '.', '?', ':', '&', '|'}
        for index in range(start, len(self.tokens)):
            token = self.tokens[index]
            if stack and token == stack[-1] and self.tokens[index - 1:index + 1] != ['=', '>']:
                stack.pop()
            elif not stack and token in {';', ',', '}', ')', ']'}:
                return index
            elif not stack and index > start and self.lines[index] > self.lines[index - 1] and (
                self.tokens[index - 1] not in continued | {'='} and token not in continued
            ):
                return index
            elif token in closing:
                stack.append(closing[token])
        return len(self.tokens)

    def enter_isolation(self, region: int) -> None:
        pending = []
        active = self.isolation_stack[-1] if self.isolation_stack else 0
        while region > active:
            pending.append(region)
            region = self.isolation_parent[region]
        while self.isolation_stack and self.isolation_stack[-1] != region:
            self.isolation_stack.pop()
            for target, (fields, unknown_keys) in self.object_changes.pop().items():
                target.fields, target.unknown_keys = fields, unknown_keys
            for binding, state in self.binding_changes.pop().items():
                binding.value, binding.object_value, binding.reassigned = state
        for scope in reversed(pending):
            self.isolation_stack.append(scope)
            self.object_changes.append({})
            self.binding_changes.append({})

    def update(self, index: int) -> None:
        for write in self.property_writes.get(index, ()):
            self.enter_isolation(self.execution[write.site])
            self.apply_property(write)
        self.enter_isolation(self.execution[index])
        event = self.initializers.get(index) or self.writes.get(index)
        if event is None:
            return
        binding, start = event
        if index in self.outer_writes:
            if binding.object_value is not None:
                binding.object_value.known_fields = None
            self.binding_changes[-1].setdefault(binding, (binding.value, binding.object_value, binding.reassigned))
            binding.reassigned = False
        expression = self.tokens[start:self.statement_end(start)] if start is not None else []
        if expression[-2:] == ['as', 'const']:
            expression = expression[:-2]
        visible = self.visible(index) if expression else {}
        constant = ts_constant(expression, visible)
        value = [repr(constant)] if constant is not None else []
        obj = self.object_value(expression, index, visible)
        if (owner := self.conditional_writes.get(index)) is not None:
            value = value if value == binding.value else []
            obj = merge_objects(binding.object_value, obj, owner)
        binding.value, binding.object_value = value, obj


def pi_dependencies(sources: dict[str, str], findings: list[Finding]) -> set[str]:
    pending = [PI_EXTENSION]
    seen: set[str] = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        text = sources.get(path, '')
        lexed = list(source_tokens(text))
        tokens = [token for token, _ in lexed]
        exports = {tokens[i + 2]: offset for i, (token, offset) in enumerate(lexed[:-2])
                   if token == 'export' and tokens[i + 1] in {'class', 'interface', 'type', 'function', 'const'}}
        watch = next((lexed[i][1] for i, token in enumerate(tokens[:-1])
                      if token == 'class' and tokens[i + 1] == 'InboxWatch'), None)
        if watch is None and {'InboxWatchOptions', 'InboxChange'} <= exports.keys():
            watch = exports['InboxWatchOptions']
        if watch is not None:
            findings.append(Finding(path, line_at(text, watch), 'retired Pi inbox-watch export', PI_ENTRY))
        for dependency in ts_dependencies(path, tokens):
            pending.extend(candidate for candidate in (dependency, dependency + '.ts',
                           dependency.removesuffix('.js') + '.ts', dependency + '/index.ts') if candidate in sources)
    return seen


def typescript_file(path: str, text: str, findings: list[Finding], *, pi_dependency: bool) -> None:
    pi_source = path.startswith(PI) or pi_dependency
    if not pi_source and not re.search(r'agent|session|transport|harness_|pi_', text):
        return
    lexed = list(typescript_tokens(text))
    tokens = [token for token, _ in lexed]
    lines = []
    line, last = 1, 0
    for _, offset in lexed:
        line += text.count('\n', last, offset)
        lines.append(line)
        last = offset
    live: Counter[str] = Counter()
    bindings = Bindings(tokens, lines)
    ipc_functions, ipc_namespaces = pi_ipc_imports(path, tokens) if pi_dependency else (set(), set())

    def report(index: int, problem: str, alternative: str) -> None:
        findings.append(Finding(path, lines[index], problem, alternative, lexed[index][1]))

    for index, (token, _) in enumerate(lexed):
        bindings.update(index)
        tail = tokens[index + 1:index + 4]
        prefix = tokens[max(0, index - 3):index]
        if pi_source:
            if token in {'readMemberConfig', MEMBER_CONFIG}:
                report(index, f'retired Pi member config {token}', PI_ENTRY)
            if token == 'env' and prefix[-2:] == ['process', '.'] and tail[:1] == ['[']:
                end = next((i for i in range(index + 2, len(tokens)) if tokens[i] in {']', ';'}), index + 2)
                if ts_constant(tokens[index + 2:end], bindings.visible(index)) == MEMBER_CONFIG:
                    report(index, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
            if token == 'connectLocalIpc' and tail[:3] in (['(', 'daemonSocketPath', '('], ['(', 'endpoint', ')']):
                live['daemon IPC connection'] += 1
            if prefix[-2:] == ['export', 'function'] and tail[:1] == ['(']:
                export = {'connectLocalIpc': 'local IPC export', 'callDaemon': 'daemon IPC export'}.get(token)
                if export:
                    live[export] += 1
        if token.startswith(('"', "'")) and prefix[-1:] in (['from'], ['import']):
            resource = PurePosixPath(token[1:-1]).name
            if resource in PI_FILES:
                report(index, f'retired Pi resource reference {resource}', PI_ENTRY)
        registration = pi_dependency and token == 'registerTool' and prefix[-1:] == ['.']
        bare = not prefix or prefix[-1] not in {'.', 'function'}
        ipc_call = (bare and token in ipc_functions and bindings.lookup(index, token) is None) or (
            token == 'callDaemon' and len(prefix) >= 2 and prefix[-1] == '.' and prefix[-2] in ipc_namespaces
            and bindings.lookup(index, prefix[-2]) is None
        )
        pi_invoke = pi_dependency and bindings.block[index] not in bindings.type_scopes and (
            path == PI_EXTENSION and bare and token == 'invoke' and index not in bindings.invoke_methods or ipc_call
        )
        gui_invoke = path.startswith('gui/src/') and token == 'invoke' and prefix[-2:] == ['transport', '.']
        if not (registration or pi_invoke or gui_invoke) or not tail or tail[0] not in {'(', '<'}:
            continue
        args = ts_argument_lists(tokens, index + 1)
        target = args[0] if args else []
        visible = bindings.visible(index)
        if registration:
            tool = bindings.object_value(target, index, visible)
            name = tool.fields.get('name') if tool is not None else None
        else:
            name = ts_constant(target, visible)
        entry = 'Pi tool registration' if registration else 'Pi tool invocation'
        if not isinstance(name, str):
            if ipc_call and path == PI_EXTENSION and bindings.forwards_method(index, target):
                continue
            if registration or pi_invoke:
                report(index, f'unresolved {entry}', 'review and use an explicit current target')
            continue
        method = name.removeprefix('/daemon/request/')
        if registration and name == 'harness_route':
            report(index, 'retired Pi tool harness_route', PI_ENTRY)
        elif not registration and method in RETIRED_METHODS:
            report(index, f'retired RPC {method}', REQUEST_ENTRY)
        else:
            live[entry] += 1
        if method in REQUESTS and len(args) >= 2:
            payload = bindings.object_value(args[1], index, visible)
            if payload is None:
                continue
            keys = set(payload.fields)
            config = payload.fields.get('configuration')
            if method == 'agent.model.configure' and isinstance(config, ObjectValue):
                keys.update(config.fields)
            for name in sorted(keys & OLD_FIELDS):
                report(index, f'legacy {method} parameter {name}', REQUEST_ENTRY)
    check_entry_counts(path, live, findings)
