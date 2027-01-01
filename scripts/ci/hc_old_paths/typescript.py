"""Token-based checks for Pi and GUI request entry points."""

from __future__ import annotations

import ast
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .rules import (
    MEMBER_CONFIG, OLD_FIELDS, PI, PI_ENTRY, PI_EXTENSION, PI_FILES, REQUEST_ENTRY, REQUESTS, RETIRED_METHODS,
    Finding, check_entry_counts, line_at, source_tokens, ts_argument_lists, ts_parts,
)

def ts_constant(tokens: list[str], bindings: dict[str, list[str]], depth: int = 0) -> str | None:
    if not tokens or depth > 12:
        return None
    parts = ts_parts(tokens, '+')
    if len(parts) > 1:
        values = [ts_constant(part, bindings, depth + 1) for part in parts]
        return ''.join(value for value in values if value is not None) if None not in values else None
    if tokens[0] == '(' and tokens[-1] == ')':
        return ts_constant(tokens[1:-1], bindings, depth + 1)
    if len(tokens) != 1:
        return None
    token = tokens[0]
    if token.startswith(('"', "'")):
        try:
            return ast.literal_eval(token)
        except (ValueError, SyntaxError):
            return None
    if token.startswith('`'):
        segments = re.split(r'\$\{([^{}]*)\}', token[1:-1])
        for index in range(1, len(segments), 2):
            part = ts_constant([value for value, _ in source_tokens(segments[index])], bindings, depth + 1)
            if part is None:
                return None
            segments[index] = part
        return ''.join(segments) if all('${' not in part for part in segments) else None
    return ts_constant(bindings.get(token, []), bindings, depth + 1)


@dataclass
class ObjectValue:
    fields: dict[str, str | ObjectValue | None] = field(default_factory=dict)
    unknown_keys: bool = False
    mutated: bool = False

    def obscure_fields(self) -> None:
        self.fields = dict.fromkeys(self.fields)
        self.unknown_keys = True


def declaration_openings(tokens: list[str]) -> set[int]:
    openings = set()
    for index, token in enumerate(tokens[:-2]):
        if token not in {'interface', 'type'} or not re.fullmatch(r'[\w$]+', tokens[index + 1]):
            continue
        depth = 0
        for start in range(index + 2, len(tokens)):
            part = tokens[start]
            if part == '>' and tokens[start - 1] == '=':
                continue
            depth += (part == '<') - (part == '>')
            if depth == 0 and part in {'=', '{', '(', ';', ',', '}', 'from'}:
                opening = start if token == 'interface' and part == '{' else start + 1
                if (token == 'interface' and part == '{' or token == 'type' and part == '=') and tokens[opening:opening + 1] == ['{']:
                    openings.add(opening)
                break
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


@dataclass
class Binding:
    value: list[str] = field(default_factory=list)
    uncertain: bool = False
    reassigned: bool = False
    object_value: ObjectValue | None = None
    property_write: bool = False
    parameter: bool = False


class Bindings:
    """Resolve ordered writes in a block and invalidate writes across blocks."""

    def __init__(self, tokens: list[str], lines: list[int]):
        self.tokens = tokens
        self.lines = lines
        self.scopes: list[dict[str, Binding]] = [{}]
        self.parent = [0]
        self.functions: set[int] = set()
        self.forwarders: set[int] = set()
        self.invoke_methods: set[int] = set()
        self.type_scopes: set[int] = set()
        type_openings = declaration_openings(tokens)
        self.block: list[int] = []
        self.initializers: dict[int, tuple[Binding, int | None]] = {}
        self.writes: dict[int, tuple[Binding, int | None]] = {}
        opening = []
        parentheses = {}
        for index, token in enumerate(tokens):
            if token == '(':
                opening.append(index)
            elif token == ')' and opening:
                parentheses[index] = opening.pop()
        scope = 0
        expressions: list[tuple[int, int]] = []
        member_scopes: set[int] = set()
        class_scopes: set[int] = set()
        class_headers: set[int] = set()
        for index, token in enumerate(tokens):
            while expressions and index >= expressions[-1][0]:
                scope = self.parent[expressions.pop()[1]]
            self.block.append(scope)
            arrow = tokens[max(0, index - 1):index + 1] == ['=', '>']
            if arrow and tokens[index + 1:index + 2] != ['{']:
                names, _, _ = self.parameters(index - 1, parentheses, arrow=True)
                scope = self.add_scope(scope, names or set())
                expressions.append((self.statement_end(index + 1), scope))
            elif token == 'class' and index + 1 < len(tokens) and tokens[index - 1:index] != ['.']:
                if tokens[index + 1] == '{' or re.fullmatch(r'[\w$]+', tokens[index + 1]):
                    class_headers.add(scope)
            elif token == '(' and scope in class_scopes:
                method = self.invoke_method(index)
                if method is not None:
                    self.invoke_methods.add(method)
            elif token == '{':
                arrow_body = tokens[max(0, index - 2):index] == ['=', '>']
                names, function, start = self.parameters(index - 2 if arrow_body else index, parentheses, arrow=arrow_body)
                if not arrow_body and scope in member_scopes and start is not None:
                    method = self.invoke_method(start)
                    if method is not None:
                        self.invoke_methods.add(method)
                class_body = scope in class_headers
                members = class_body or self.object_start(index, scope in member_scopes)
                class_headers.discard(scope)
                is_type = index in type_openings or scope in self.type_scopes
                scope = self.add_scope(scope, names)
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
            operator = ''.join(tokens[index + 1:index + 3])
            plain = tokens[index + 1:index + 2] == ['='] and operator not in {'==', '=>'}
            dot_write = tokens[index + 1:index + 2] == ['.'] and tokens[index + 3:index + 4] == ['=']
            bracket_write = tokens[index + 1:index + 2] == ['['] and tokens[index + 3:index + 5] == [']', '=']
            if (dot_write and tokens[index + 4:index + 5] not in (['='], ['>'])
                    or bracket_write and tokens[index + 5:index + 6] not in (['='], ['>'])):
                binding.property_write = True
            modified = operator in {'+=', '-=', '*=', '/=', '%=', '++', '--', '&=', '|=', '^='}
            modified |= tokens[index + 1:index + 4] in (['?', '?', '='], ['|', '|', '='], ['&', '&', '='])
            previous = tokens[index - 1] if index else ';'
            control = parentheses.get(index - 1, 0)
            conditional = previous in {'else', ')', ':', '?', '&', '|'} or (
                control > 0 and tokens[control - 1] in {'if', 'for', 'while', 'with'}
            )
            if plain and self.block[index] == owner and not conditional:
                binding.reassigned = True
                self.writes[index] = binding, index + 2
            elif plain or modified:
                binding.uncertain = True

    def add_scope(self, parent: int, parameters: set[str] | None) -> int:
        scope = len(self.scopes)
        self.parent.append(parent)
        self.scopes.append({name: Binding(parameter=True) for name in parameters or ()})
        if parameters is not None:
            self.functions.add(scope)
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

    def parameters(self, end: int, parentheses: dict[int, int], *, arrow: bool) -> tuple[set[str] | None, str, int | None]:
        tokens = self.tokens
        close = end - 1
        if close not in parentheses:
            level = 0
            for index in range(close, -1, -1):
                token = tokens[index]
                level += (token in {'>', ']'}) - (token in {'<', '['})
                if not level and token == ':' and index - 1 in parentheses:
                    close = index - 1
                    break
                if not level and token in {';', '{', '}', '=', ')', '('}:
                    break
        start = parentheses.get(close)
        if start is None:
            if arrow and close >= 0 and re.fullmatch(r'[\w$]+', tokens[close]):
                return {tokens[close]}, '', None
            return None, '', None
        if start and tokens[start - 1] in {'if', 'for', 'while', 'switch', 'with'}:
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
                if scope in self.functions:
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
        if len(tokens) == 1:
            match = self.lookup(index, tokens[0])
            if match and self.known(index, *match):
                return match[1].object_value
        if tokens[:1] != ['{'] or tokens[-1:] != ['}']:
            return None
        result = ObjectValue()
        for item in ts_parts(tokens[1:-1], ','):
            if item[:3] == ['.', '.', '.']:
                spread = self.object_value(item[3:], index, visible, depth + 1)
                if spread is None or spread.mutated or spread.unknown_keys:
                    result.obscure_fields()
                if spread is not None and not spread.mutated:
                    result.fields.update(spread.fields)
                continue
            if len(item) >= 3 and item[1] == ':':
                name, expression = item[0].strip('"\''), item[2:]
            elif len(item) == 1 and re.fullmatch(r'[\w$]+', item[0]):
                name, expression = item[0], item
            else:
                if item[:1] == ['[']:
                    result.obscure_fields()
                continue
            value = ts_constant(expression, visible)
            result.fields[name] = value if value is not None else self.object_value(expression, index, visible, depth + 1)
        return result

    def statement_end(self, start: int) -> int:
        stack: list[str] = []
        closing = {'(': ')', '[': ']', '{': '}'}
        for index in range(start, len(self.tokens)):
            token = self.tokens[index]
            if stack and token == stack[-1]:
                stack.pop()
            elif not stack and token in {';', ',', '}', ')', ']'}:
                return index
            elif not stack and index > start and self.lines[index] > self.lines[index - 1] and (
                self.tokens[index - 1] not in {'=', '+', '.', '?', ':'} and token not in {'+', '.', '?', ':'}
            ):
                return index
            elif token in closing:
                stack.append(closing[token])
        return len(self.tokens)

    def update(self, index: int) -> None:
        event = self.initializers.get(index) or self.writes.get(index)
        if event is None:
            return
        binding, start = event
        if start is None:
            binding.value = []
            binding.object_value = None
            return
        expression = self.tokens[start:self.statement_end(start)]
        if expression[-2:] == ['as', 'const']:
            expression = expression[:-2]
        visible = self.visible(index)
        value = ts_constant(expression, visible)
        binding.value = [repr(value)] if value is not None else []
        binding.object_value = self.object_value(expression, index, visible)
        if binding.property_write and binding.object_value is not None:
            binding.object_value.mutated = True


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
    lexed = list(source_tokens(text))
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
        findings.append(Finding(path, lines[index], problem, alternative))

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
            name = tool.fields.get('name') if tool is not None and not tool.mutated else None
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
            if payload is None or payload.mutated:
                continue
            keys = set(payload.fields)
            config = payload.fields.get('configuration')
            if method == 'agent.model.configure' and isinstance(config, ObjectValue) and not config.mutated:
                keys.update(config.fields)
            for name in sorted(keys & OLD_FIELDS):
                report(index, f'legacy {method} parameter {name}', REQUEST_ENTRY)
    check_entry_counts(path, live, findings)
