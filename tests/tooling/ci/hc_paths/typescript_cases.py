"""TypeScript fixtures shared by the direct and discovered guard suite."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

if TYPE_CHECKING:
    from unittest import TestCase
else:
    TestCase = object

PI = 'src/mobe/core/edge/adapters/harness/pi/resources/'
GUI = 'gui/src/client/transport-fixture.ts'


class Fields(dict):
    visits = 0
    extra = 0

    def get(self, key, default=None):
        Fields.visits += 1
        return super().get(key, default)

    def keys(self):
        Fields.visits += len(self)
        return super().keys()

    def __contains__(self, key):
        Fields.extra += 1
        return super().__contains__(key)

    def items(self):
        Fields.extra += len(self)
        return super().items()


class TypeScriptCases(TestCase):
    if TYPE_CHECKING:
        def assert_source_findings(self, path: str, source: str, expected: list[tuple[int, str]]) -> None: ...

    def test_pi_invoke_method_declarations_and_bare_calls(self) -> None:
        path = PI + "pi_mobe.ts"
        declarations = ('const renderer = { invoke(n: number) { return n; } };\n'
                        'renderer.invoke(42);\n'
                        'class Renderer { public invoke<T>(value: T): T { return value; } }\n'
                        'interface Invoker { invoke<T>(method: string): Promise<T> }\n'
                        'type InvokerShape = { invoke(method: string): void };\n'
                        'abstract class Base { abstract invoke(method: string): void }\n'
                        'interface A {} interface B {} interface Port extends A, B { invoke(x: string): void }\n'
                        'type Mix = First & { id: string } & { invoke(x: string): void };\n'
                        'class Worker { value = 1\n public invoke(x: string): void {} }\n'
                        'class W { field!: {id:string} & {invoke(x:string):void} }\n'
                        'class ArrowField { field!: () => {id:string} & {invoke(x:string):void} }\n'
                        'class Text { value = `invoke("agent.attach", {})` }\n'
                        'class Current { value = [1, invoke("identity.whoami", {}, false)] }\n')
        self.assert_source_findings(path, declarations, [])
        for call in ('invoke(chooseMethod(), {});\n', 'invoke(chooseMethod(), {})\n{ render(); }\n',
                     'if (enabled) invoke(chooseMethod(), {})\n{ render(); }\n',
                     'const nested = { invoke(n: number) { return invoke(chooseMethod(), {}); } };\n'):
            with self.subTest(call=call):
                expected = [(declarations.count('\n') + 1, 'unresolved Pi tool invocation')]
                self.assert_source_findings(path, declarations + call, expected)

    def test_typescript_conditional_array_scales_linearly(self) -> None:
        guard = sys.modules['hc_old_paths.typescript']

        class Tokens(list):
            reads = 0

            def __getitem__(self, index):
                self.reads += 1
                return super().__getitem__(index)

        reads = []
        for count in (200, 400):
            text = 'const view = [\n' + '...(n > 0 ? [{agent:n}] : []),\n' * count + '];'
            tokens = Tokens(token for token, _ in guard.source_tokens(text))
            guard.Bindings(tokens, [1] * len(tokens))
            reads.append(tokens.reads)
        self.assertLessEqual(reads[1], 2.1 * reads[0], reads)

    def test_typescript_tool_aliases_and_object_spread(self) -> None:
        source = '''const fixture = {name: "harness_read"};\nconst currentAlias = fixture;\npi.registerTool(currentAlias);
const retired = {name: "harness_route"};\nconst retiredAlias = retired;\npi.registerTool({name: "harness_route"});\npi.registerTool(retiredAlias);\npi.registerTool({...retiredAlias});
pi.registerTool({...retiredAlias, ...currentAlias});\npi.registerTool({...currentAlias, ...retiredAlias});
const changed = {name: "harness_read"};\nconst changedAlias = changed;\npi.registerTool(changed);\nconst snapshot = {...changedAlias};
changedAlias.label = "Display name";\npi.registerTool(changed);\nchangedAlias["name"] = "harness_";\nchangedAlias.name += "route";
pi.registerTool(snapshot);\npi.registerTool({...changed});\nchangedAlias.name = "harness_read";\npi.registerTool(changed);
class Retired { value = [1, invoke("agent.attach", {}, false)] }\nfunction unused() { changed.name = "harness_route"; pi.registerTool(changed); }\npi.registerTool(changed);
class Template { value = `${invoke("agent.attach", {}, false)}`; nested = `outer ${`inner ${invoke("agent.attach", {})}`}` }\nfunction typed(): {ok:boolean} & {id:string} { changed.name = "harness_route"; return {ok:true,id:"a"}; }\npi.registerTool(changed);
(() => { changed.name = "harness_route"; })(); pi.registerTool(changed);\nif (false) { const method = "identity.whoami"; invoke(method, {}, false); }
if (false) { let tool = {name: "harness_send"}; tool = {name: "harness_read"}; pi.registerTool(tool); }
class Regex { value = `${/[}]/.test("}") ? invoke("agent.attach",{},false) : ""}`; ratio = `${4 / 2}` }\nclass Division { value = `${4 / 2 ? invoke("agent.attach",{}) : ""}` }\nclass Field { field!: () => {id:string} & {invoke(x:string):void}; real = invoke("agent.attach",{},false); }\n'''
        retired = 'retired Pi tool harness_route'
        self.assert_source_findings(PI + 'pi_mobe.ts', source, [
            *((line, retired) for line in (6, 7, 8, 10, 20)), (23, 'retired RPC agent.attach'), (24, retired),
            (26, 'retired RPC agent.attach'), (26, 'retired RPC agent.attach'), (29, retired),
            *((line, 'retired RPC agent.attach') for line in (32, 33, 34)),
        ])
        source = '''const old = {headless: true};\nconst legacy = {mode: "old"};\nconst settings = {configuration: {...legacy}};
transport.invoke("agent.start", {headless: true});\ntransport.invoke("agent.start", {...old});\ntransport.invoke("agent.model.configure", {configuration: {mode: "old"}});
transport.invoke("agent.model.configure", {...settings});\ntransport.invoke("agent.model.configure", {...settings, configuration: {model: "current"}});\ntransport.invoke("agent.model.configure", {configuration: {...legacy, model: "current"}, ...{configuration: {}}});
old.name = "worker";\ntransport.invoke("agent.start", {...old});\nconst copy = {...settings};\nsettings["configuration"] = {model: "current"};\ntransport.invoke("agent.model.configure", settings);\ntransport.invoke("agent.model.configure", copy);
transport.invoke("agent.model.configure", {...settings, ["configuration"]: {mode: "old"}});\ntransport.invoke("agent.model.configure", {...copy, ["configuration"]: {model: "current"}});\nconst nested = {...copy}; delete copy.configuration.mode; transport.invoke("agent.model.configure", nested);
function unused() { delete old.headless; }\nif (false) { delete old.headless; old.name = "late"; }\nif (false) delete old[unknown];\ntransport.invoke("agent.start", {...old});
const shared = {configuration: {mode: "old"}}; const snap = {...shared};\nconst dead = () => delete shared.configuration.mode;\nlet rebound = {headless: true}; function unusedRebind() { rebound = {}; }
transport.invoke("agent.model.configure", snap); transport.invoke("agent.start", rebound);\nif (false) { old.headless = true; } else { delete old.headless; }\ntransport.invoke("agent.start", {...old});
function typed(): {ok:boolean} { delete rebound.headless; return {ok:true}; }\ntransport.invoke("agent.start", {...rebound});\n(() => { delete rebound.headless; })(); transport.invoke("agent.start", {...rebound});
if (true) { rebound = {headless:true}; } transport.invoke("agent.start", rebound);\nif (false) {} else { rebound = {}; } transport.invoke("agent.start", rebound);
if (false) { rebound = {headless: true}; } transport.invoke("agent.start", rebound);\nif (true) (() => { rebound.headless = true; })(); transport.invoke("agent.start", rebound);\n'''
        start = 'legacy agent.start parameter headless'
        configure = 'legacy agent.model.configure parameter mode'
        self.assert_source_findings(GUI, source, [(4, start), (5, start), (6, configure), (7, configure), (11, start),
                                                  (15, configure), (16, configure), (22, start), (26, configure),
                                                  (26, start), (30, start), (32, start), (35, start)])

    def test_typescript_immediate_calls_and_reachability(self) -> None:
        retired, unresolved = 'retired Pi tool harness_route', 'unresolved Pi tool registration'
        for call, runs in (
            ('(() => WRITE)()', True), ('(async () => { WRITE; await tick(); })()', True),
            ('(async () => { await tick(); WRITE; })()', False), ('call.return(() => { WRITE; })()', False),
            ('false && (() => { WRITE; })()', False), ('true || (() => { WRITE; })()', False),
            ('const done = true ? 0 : (() => { WRITE; })()', False), ('const done = false ? (() => WRITE)() : 0', False),
            ('true && (() => WRITE)()', True), ('const done = false ? 0 : (() => WRITE)()', True),
            ('(async () => { try { await tick(); } catch {} WRITE; })()', False),
            ('(async () => await tick() && (WRITE))()', False), ('false && void (async () => { WRITE; })()', False),
            ('false && (async () => { WRITE; })()', False), ('void (async () => { WRITE; })()', True),
            ('(async () => { async function inner() { await tick(); } WRITE; })()', True),
            ('(async () => { if (maybe) { await tick(); } WRITE; })()', None), ('(async () => { if (maybe) await tick(); WRITE; })()', None),
            ('maybe && (() => { WRITE; })()', None), ('maybe && (() => WRITE)()', None),
            ('if (maybe) (() => { WRITE; })()', None), ('if (maybe) { WRITE; }', None),
        ):
            for target in ('p.name = "NEXT"', 'p = {name: "NEXT"}') if runs is None else ('p.name = "NEXT"',):
                for first, next_name in (('harness_route', 'harness_read'), ('harness_read', 'harness_route')):
                    with self.subTest(call=call, target=target, first=first):
                        write = target.replace('NEXT', next_name)
                        source = f'let p = {{name: "{first}"}}; pi.registerTool(p);\n{call.replace("WRITE", write)};\npi.registerTool(p);\n'
                        expected = [(1, retired)] if first == 'harness_route' else []
                        if runs is None or (next_name if runs else first) == 'harness_route':
                            expected.append((3, unresolved if runs is None else retired))
                        self.assert_source_findings(PI + 'pi_mobe.ts', source, expected)
            for write in ('delete p.headless', 'p = {}') if runs is None else ('delete p.headless',):
                with self.subTest(call=call, write=write):
                    request = 'transport.invoke("agent.start", {...p});'
                    source = f'let p = {{headless: true}}; {request}\n{call.replace("WRITE", write)};\n{request}\n'
                    self.assert_source_findings(GUI, source, [(line, 'legacy agent.start parameter headless')
                                                              for line in ([1] if runs else [1, 3])])
        for call, found in (('(async () => { p.headless = true; })()', True), ('call.return(() => { p.headless = true; })()', False)):
            with self.subTest(call=call):
                self.assert_source_findings(GUI, f'const p = {{}};\n{call};\ntransport.invoke("agent.start", {{...p}});\n',
                                            [(3, 'legacy agent.start parameter headless')] if found else [])

    def test_conditional_rebinding_retains_outer_object_fields(self) -> None:
        for branch in ('if (maybe) { WRITE; }', 'maybe && (() => { WRITE; })()', 'if (maybe) (() => { WRITE; })()'):
            for path, initial, write, read, diagnostic in (
                (PI + 'pi_mobe.ts', '{name: "harness_route"}', 'p.name = "harness_read"', 'pi.registerTool({...p});',
                 'unresolved Pi tool registration'),
                (GUI, '{headless: true}', 'delete p.headless', 'transport.invoke("agent.start", {...p});',
                 'legacy agent.start parameter headless'),
            ):
                with self.subTest(branch=branch, path=path):
                    call = branch.replace('WRITE', 'p = {...p}; ' + write)
                    self.assert_source_findings(path, f'let p = {initial};\n{call};\n{read}\n{write};\n{read}\n', [(3, diagnostic)])
            for path, write, settle, read, diagnostic in (
                (PI + 'pi_mobe.ts', 'p.name = "harness_route"', 'p.name = "harness_read"',
                 'pi.registerTool({name: "harness_read", ...p});', 'unresolved Pi tool registration'),
                (GUI, 'p.headless = true', 'delete p.headless', 'transport.invoke("agent.start", {...p});',
                 'legacy agent.start parameter headless'),
                (GUI, 'p.configuration = {mode: "old"}', 'p.configuration = {model: "current"}',
                 'transport.invoke("agent.model.configure", {...p});', 'legacy agent.model.configure parameter mode'),
            ):
                for condition in ('maybe', 'false'):
                    with self.subTest(branch=branch, write=write, condition=condition):
                        call = branch.replace('maybe', condition).replace('WRITE', 'p = {...p}; ' + write)
                        self.assert_source_findings(path, f'let p = {{}};\n{call};\n{read}\n{settle};\n{read}\n',
                                                    [(3, diagnostic)] if condition == 'maybe' else [])

    def test_typescript_spread_preserves_defaults_for_optional_keys(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        request = 'transport.invoke("agent.model.configure", {configuration: {mode: "old"}, ...ARGS});'
        current = '{configuration: {model: "current"}}'
        undefined = '{configuration: undefined}'
        for branch in ('if (COND) { WRITE; }', 'COND && (() => { WRITE; })()', 'if (COND) (() => { WRITE; })()'):
            for initial, write, reports in (
                ('{}', 'p = {...p}; p.configuration = {model: "current"}', ('maybe', 'false')),
                (current, 'p = {...p}; delete p.configuration', ('maybe', 'true')),
                (current, 'p = {}', ('maybe', 'true')),
                (current, f'p = {undefined}', ()),
                ('{}', f'p = {undefined}', ('maybe', 'false')),
                (undefined, 'p.configuration = {model: "current"}', ()),
            ):
                for condition in ('maybe', 'false', 'true'):
                    with self.subTest(branch=branch, write=write, condition=condition):
                        call = branch.replace('COND', condition).replace('WRITE', write)
                        reads = '\n'.join(request.replace('ARGS', target) for target in ('p', 'alias', 'box.args', 'copy'))
                        source = (f'let p = {initial};\n{call};\nconst alias = p; const box = {{args: p}}; const copy = {{...p}};\n'
                                  f'{reads}\np.configuration = undefined;\n{request.replace("ARGS", "p")}\n'
                                  f'delete p.configuration;\n{request.replace("ARGS", "p")}\n')
                        self.assert_source_findings(GUI, source, [(line, mode) for line in (4, 5, 6, 7)
                                                                  if condition in reports] + [(11, mode)])
        read = request.replace('ARGS', 'box.args')
        source = ('const p = {}; const box = {args: p};\nif (maybe) p.configuration = {headless: true};\n'
                  f'{read}\nfunction isolated() {{\nbox.args.configuration = undefined;\n{read}\n}}\n{read}\n'
                  f'const settled = {{configuration: undefined, ...p}};\n{request.replace("ARGS", "settled")}\n')
        headless = 'legacy agent.model.configure parameter headless'
        self.assert_source_findings(GUI, source, [(3, headless), (3, mode), (8, headless), (8, mode), (10, headless)])

    def assert_typescript_findings(self, source: str, expected: list[tuple[int, str]]) -> None:
        guard = sys.modules['hc_old_paths.typescript']
        findings = []
        guard.typescript_file(GUI, source, findings, pi_dependency=False)
        self.assertEqual([(finding.line, finding.problem) for finding in findings], expected)

    def test_typescript_conditional_spread_propagates_child_writes(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        for branch in ('if (COND) { WRITE; }', 'COND && (() => { WRITE; })()', 'if (COND) (() => { WRITE; })()'):
            for condition in ('maybe', 'true', 'false'):
                call = branch.replace('COND', condition).replace('WRITE', 'p = {configuration: {model: "current"}}')
                for target, write, read in (
                    ('p', 'q.configuration.mode = "old";', '{configuration: {model: "ok"}, ...p}'),
                    ('q', 'if (p.configuration) { p.configuration.mode = "old"; }', 'q'),
                ):
                    with self.subTest(branch=branch, condition=condition, read=target):
                        source = ('const maybe = true;\nlet p: {configuration?: {model:string, mode?:string}} = {};\n'
                                  f'{call};\nconst q = {{configuration: {{model: "default"}}, ...p}};\n'
                                  f'{write}\ntransport.invoke("agent.model.configure", {read});\n')
                        self.assert_typescript_findings(source, [(6, mode)] if condition != 'false' else [])

    def test_typescript_conditional_spread_marks_both_nested_sources(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        source = '''const fallback = {details: {model: "default"}};
let p = {};
if (maybe) { p = {configuration: {details: {model: "current"}}}; }
const q = {configuration: fallback, ...p};
const copy = {...q};
copy.configuration.details.mode = "old";
transport.invoke("agent.model.configure", {configuration: fallback.details});
transport.invoke("agent.model.configure", {configuration: p.configuration.details});
'''
        self.assert_typescript_findings(source, [(7, mode), (8, mode)])

    def test_typescript_conditional_spread_keeps_aliases_after_rebinding(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        setup = ('let p = {};\nif (maybe) { p = {configuration: {model: "current"}}; }\n'
                 'let q = {configuration: {model: "default"}, ...p};\n')
        for rebound in ('p', 'q'):
            for written, read in (('p', 'q'), ('q', 'p')):
                with self.subTest(rebound=rebound, written=written):
                    source = (setup + f'if (again) {{ {rebound} = {{}}; }}\n'
                              f'{written}.configuration.mode = "old";\n'
                              f'transport.invoke("agent.model.configure", {read});\n')
                    self.assert_typescript_findings(source, [(6, mode)])

    def test_typescript_conditional_spread_delete_retains_possible_fields(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        for branch in ('if (COND) { WRITE; }', 'COND && (() => { WRITE; })()', 'if (COND) (() => { WRITE; })()'):
            for condition in ('maybe', 'true', 'false'):
                with self.subTest(branch=branch, condition=condition):
                    call = branch.replace('COND', condition).replace('WRITE', 'p = {configuration: {mode: "old"}}')
                    source = ('const maybe = true;\nlet p: {configuration?: {mode?:string}} = {};\n'
                              f'{call};\nconst q = {{configuration: {{}}, ...p}};\n'
                              'delete q.configuration.mode;\n'
                              'transport.invoke("agent.model.configure", p);\n'
                              'transport.invoke("agent.model.configure", q);\n'
                              'const direct = {configuration: {mode: "old"}};\n'
                              'const spread = {...direct}; delete spread.configuration.mode;\n'
                              'transport.invoke("agent.model.configure", direct);\n'
                              'transport.invoke("agent.model.configure", spread);\n')
                    self.assert_typescript_findings(source, [(6, mode), (7, mode)] if condition == 'maybe' else [])

    def test_typescript_conditional_spread_respects_overwrites_and_scope(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        source = '''let p = {};
if (maybe) { p = {configuration: {model: "current"}}; }
const q = {configuration: {model: "default"}, ...p};
const saved = q.configuration; const original = p;
function isolated() {
    saved.mode = "old";
    transport.invoke("agent.model.configure", original);
    transport.invoke("agent.model.configure", q);
}
transport.invoke("agent.model.configure", original);
transport.invoke("agent.model.configure", q);
q.configuration = {model: "replacement"};
saved.mode = "old";
transport.invoke("agent.model.configure", p);
transport.invoke("agent.model.configure", q);
p.configuration = {model: "current"};
q.configuration.mode = "old";
transport.invoke("agent.model.configure", p);
transport.invoke("agent.model.configure", q);
const settled = {configuration: {}, ...p, configuration: {model: "replacement"}};
settled.configuration.mode = "old";
transport.invoke("agent.model.configure", p);
transport.invoke("agent.model.configure", settled);
'''
        self.assert_typescript_findings(source, [(7, mode), (8, mode), (14, mode), (19, mode), (23, mode)])

    def test_typescript_conditional_rebinding_tracks_presence_of_undefined(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        for branch in ('if (COND) { WRITE; }', 'COND && (() => { WRITE; })()', 'if (COND) (() => { WRITE; })()'):
            for condition in ('maybe', 'true', 'false'):
                for alias in ('', 'const saved = p;'):
                    with self.subTest(branch=branch, condition=condition, alias=bool(alias)):
                        undefined = branch.replace('COND', 'keep').replace('WRITE', 'p = {configuration: undefined}')
                        absent = branch.replace('COND', condition).replace('WRITE', 'p = {}')
                        source = ('const maybe = true; const keep = false;\n'
                                  'let p: {configuration?: {model:string} | undefined} = {configuration: {model: "current"}};\n'
                                  f'{undefined};\n{alias}\n{absent};\n'
                                  'transport.invoke("agent.model.configure", {configuration: {mode: "old"}, ...p});\n')
                        self.assert_typescript_findings(source, [(6, mode)] if condition != 'false' else [])

    def test_typescript_conditional_rebinding_scales_linearly(self) -> None:
        guard = sys.modules['hc_old_paths.typescript']
        self.assertTrue(hasattr(guard, 'ObjectValue'), 'conditional object merging must be available to measure')

        init, update = guard.ObjectValue.__init__, guard.Bindings.update
        rebindings = 0
        last_update = []

        def track_fields(obj, *args, **kwargs):
            init(obj, *args, **kwargs)
            if not isinstance(obj.fields, Fields):
                obj.fields = Fields(obj.fields)

        def track_updates(bindings, index):
            nonlocal rebindings
            update(bindings, index)
            if index in bindings.conditional_writes:
                rebindings += 1
                binding, _ = bindings.writes[index]
                last_update[:] = [(binding, binding.object_value)]

        for shape, opening, value, closing, n, limit in (
            ('flat', 'let p = {};\n', 'true', '', 1600, 6),
            ('outer', 'let p = {}; function build() {\n', 'true', '}', 100, 6),
            ('nested', 'let p = {};\n', '{x: true}', '', 100, 12),
            ('outer nested', 'let p = {}; function build() {\n', '{x: true}', '}', 100, 12),
        ):
            with (self.subTest(shape=shape), patch.object(guard.ObjectValue, '__init__', track_fields),
                  patch.object(guard.Bindings, 'update', track_updates)):
                visits, total = [], []
                for count in (n, 2 * n):
                    Fields.visits = Fields.extra = 0
                    rebindings = 0
                    last_update.clear()
                    writes = ''.join(f'if (flags.k{i}) {{ p = {{k{i}: {value}}}; }}\n' for i in range(count))
                    source = opening + writes + 'transport.invoke("agent.start", {...p});' + closing
                    if closing:
                        source += '\ntransport.invoke("agent.start", {...p});'
                    self.assert_typescript_findings(source, [])
                    visits.append(Fields.visits)
                    total.append(Fields.visits + Fields.extra)
                    self.assertEqual(rebindings, count)
                    last_binding, built = last_update[0]
                    self.assertIsNotNone(built)
                    expected = {f'k{i}' for i in range(count)}
                    self.assertEqual(set(built.fields), expected)
                    self.assertEqual(built.optional_fields, expected)
                    if value != 'true':
                        self.assertEqual(built.fields['k0'].fields, {'x': None})
                        self.assertEqual(built.fields[f'k{count - 1}'].fields, {'x': None})
                    if closing:
                        self.assertEqual(last_binding.object_value.fields, {})
                        self.assertEqual(last_binding.object_value.optional_fields, set())
                    else:
                        self.assertIs(last_binding.object_value, built)
                self.assertGreaterEqual(visits[0], n, visits)
                self.assertLessEqual(visits[1], min(2.1 * visits[0], limit * 2 * n), visits)
                self.assertLessEqual(total[1], 2.1 * total[0], total)

    def test_r14_revision_spread_keeps_external_children(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        for branch in ('if (COND) { p = {...box}; }', 'COND && (() => { p = {...box}; })()',
                       'if (COND) (() => { p = {...box}; })()'):
            for condition in ('maybe', 'true', 'false'):
                for child, write, read in (
                    ('child', 'q.configuration.mode = "old";', 'box'),
                    ('child', 'child.mode = "old";', 'q'),
                    ('box.configuration', 'q.configuration.mode = "old";', 'box'),
                    ('box.configuration', 'box.configuration.mode = "old";', 'q'),
                ):
                    with self.subTest(branch=branch, condition=condition, child=child, write=write):
                        box = ('const child: {model:string, mode?:string} = {model:"current"};\n'
                               'const box = {configuration: child};' if child == 'child' else
                               'const box = {configuration: {model:"current"}};')
                        source = ('const maybe = true;\n' + box + '\n'
                                  'let p: {configuration?: {model:string, mode?:string}} = {};\n'
                                  + branch.replace('COND', condition) + '\n'
                                  'const q: {configuration: {model:string, mode?:string}} = {configuration: {model:"default"}, ...p};\n'
                                  f'{write}\ntransport.invoke("agent.model.configure", {read});\n')
                        expected = [(source.count('\n'), mode)] if condition != 'false' else []
                        self.assert_typescript_findings(source, expected)

    def test_r14_revision_spread_keeps_external_pi_registration(self) -> None:
        guard = sys.modules['hc_old_paths.typescript']
        path = PI + 'pi_mobe.ts'
        assert guard.__file__ is not None
        root = Path(guard.__file__).resolve().parents[3]
        before, anchor, after = (root / path).read_text(encoding='utf-8').partition('  pi.registerTool({\n')
        self.assertTrue(anchor)
        for condition, diagnostic in (('maybe', 'unresolved Pi tool registration'),
                                      ('true', 'retired Pi tool harness_route'), ('false', None)):
            with self.subTest(condition=condition):
                source = ('const maybe = true;\n'
                          'const child: {name:string} = {name:"harness_read"};\n'
                          'const box = {configuration: child};\n'
                          'let p: {configuration?: {name:string}} = {};\n'
                          f'if ({condition}) {{ p = {{...box}}; }}\n'
                          'const q: {configuration: {name:string}} = {configuration: {name:"harness_read"}, ...p};\n'
                          'q.configuration.name = "harness_route";\n'
                          'pi.registerTool(child);\n')
                findings = []
                guard.typescript_file(path, before + source + anchor + after, findings, pi_dependency=True)
                self.assertEqual([(finding.line, finding.problem) for finding in findings],
                                 [(before.count('\n') + 8, diagnostic)] if diagnostic else [])

    def test_r14_revision_spread_external_child_boundaries(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        source = '''const box = {configuration: {model:"current"}};
const unrelated = {configuration: {model:"default"}};
const direct = {...box};
let p = {};
if (maybe) { p = {...box}; }
const q = {configuration: {model:"default"}, ...p};
const overridden = {configuration: {model:"default"}, ...p, ...unrelated};
function isolated() {
  q.configuration.mode = "old";
  delete q.configuration.mode;
  transport.invoke("agent.model.configure", box);
  transport.invoke("agent.model.configure", q);
  transport.invoke("agent.model.configure", unrelated);
  transport.invoke("agent.model.configure", overridden);
}
transport.invoke("agent.model.configure", box);
transport.invoke("agent.model.configure", q);
overridden.configuration.mode = "old";
transport.invoke("agent.model.configure", q);
transport.invoke("agent.model.configure", unrelated);
transport.invoke("agent.model.configure", box);
box.configuration.mode = "old";
delete direct.configuration.mode;
transport.invoke("agent.model.configure", box);
transport.invoke("agent.model.configure", direct);
transport.invoke("agent.model.configure", q);
'''
        self.assert_typescript_findings(source, [(line, mode) for line in (11, 12, 20, 26)])

    def test_r14_write_value_preserves_shared_object(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        for branch in ('if (COND) { WRITE; }', 'COND && (() => { WRITE; })()', 'if (COND) (() => { WRITE; })()'):
            for condition in ('maybe', 'true', 'false'):
                for setup, rebind in (('', 'p = {slot:{}}'), ('const box: {slot:Payload} = {slot:{}};\n', 'p = {...box}')):
                    for assignment in (
                        'q.slot.configuration = {model:"current"};',
                        'const d: Config = {model:"current"};\nq.slot.configuration = d;',
                    ):
                        for write, read in (
                            ('q.slot.configuration.mode = "old";',
                             'if (p.slot && p.slot.configuration) { transport.invoke("agent.model.configure", p.slot); }'),
                            ('if (p.slot && p.slot.configuration) { p.slot.configuration.mode = "old"; }',
                             'transport.invoke("agent.model.configure", q.slot);'),
                        ):
                            with self.subTest(branch=branch, condition=condition, rebind=rebind,
                                              assignment=assignment, write=write):
                                call = branch.replace('COND', condition).replace('WRITE', rebind)
                                source = ('const maybe = true;\n'
                                          'type Config = {model:string, mode?:string};\n'
                                          'type Payload = {configuration?: Config};\n'
                                          f'{setup}let p: {{slot?: Payload}} = {{}};\n{call}\n'
                                          'const q: {slot: Payload} = {slot: {}, ...p};\n'
                                          f'{assignment}\n{write}\n{read}\n')
                                expected = [(source.count('\n'), mode)] if condition != 'false' else []
                                self.assert_typescript_findings(source, expected)

    def test_r14_write_value_preserves_delete_override_and_isolation(self) -> None:
        mode = 'legacy agent.model.configure parameter mode'
        setup = 'let p = {};\nif (maybe) { p = {slot:{}}; }\nconst q = {slot:{}, ...p};\n'
        read_p = 'transport.invoke("agent.model.configure", p.slot);'
        read_q = 'transport.invoke("agent.model.configure", q.slot);'
        for boundary, body, lines in (
            ('conditional delete',
             f'q.slot.configuration = {{model:"current", mode:"old"}};\n'
             f'delete q.slot.configuration.mode;\n{read_p}\n{read_q}', (6, 7)),
            ('direct delete',
             'const direct = {slot:{}}; const copy = {...direct};\n'
             'copy.slot.configuration = {model:"current"};\n'
             'direct.slot.configuration.mode = "old"; delete copy.slot.configuration.mode;\n'
             'transport.invoke("agent.model.configure", direct.slot);\n'
             'transport.invoke("agent.model.configure", copy.slot);', ()),
            ('override',
             'q.slot.configuration = {model:"current"};\n'
             'const replaced = {...q, slot:{configuration:{model:"replacement"}}};\n'
             'replaced.slot.configuration.mode = "old";\n'
             f'{read_p}\n{read_q}\ntransport.invoke("agent.model.configure", replaced.slot);', (9,)),
            ('isolation',
             'q.slot.configuration = {model:"current"};\nconst saved = p;\n'
             'function isolated() {\nq.slot.configuration.mode = "old";\n'
             f'{read_p.replace("p.slot", "saved.slot")}\n{read_q}\n}}\n{read_p}\n{read_q}', (8, 9)),
        ):
            with self.subTest(boundary=boundary):
                self.assert_typescript_findings(setup + body + '\n', [(line, mode) for line in lines])

    def test_r14_revision_linked_rebinding_scales_linearly(self) -> None:
        guard = sys.modules['hc_old_paths.typescript']
        init, update = guard.ObjectValue.__init__, guard.Bindings.update
        openings = (
            ('source', 'let p = {}; let a = {};\nif (maybe) { a = {configuration:{}}; }\nconst q = {configuration:p, ...a};\n'),
            ('view', 'let a = {};\nif (maybe) { a = {configuration:{}}; }\nconst q = {configuration:{}, ...a};\nlet p = q.configuration;\n'),
        )
        built: Any = None
        original: Any = None
        indices = set()
        replacements = [0, 0, 0]

        def track_fields(obj, *args, **kwargs):
            init(obj, *args, **kwargs)
            if not isinstance(obj.fields, Fields):
                obj.fields = Fields(obj.fields)

        def track_updates(bindings, index):
            nonlocal built, original
            if index not in bindings.conditional_writes or bindings.tokens[index] != 'p':
                update(bindings, index)
                return
            binding, _ = bindings.writes[index]
            previous = binding.object_value
            indices.add(index)
            if original is None:
                original = previous
                identities = ()
            else:
                identities = previous.fields, previous.optional_fields, previous.fields['k0']
            update(bindings, index)
            built = binding.object_value
            if identities:
                for position, (before, after) in enumerate(zip(
                    identities, (built.fields, built.optional_fields, built.fields['k0']), strict=True,
                )):
                    replacements[position] += before is not after

        with (patch.object(guard.ObjectValue, '__init__', track_fields),
              patch.object(guard.Bindings, 'update', track_updates)):
            for shape, opening in openings:
                with self.subTest(shape=shape):
                    observations = []
                    for count in (100, 200):
                        Fields.visits = Fields.extra = 0
                        indices.clear()
                        built = original = None
                        replacements[:] = (0, 0, 0)
                        writes = ''.join(f'if (flags.k{i}) {{ p = {{k{i}: {{x:true}}}}; }}\n' for i in range(count))
                        self.assert_typescript_findings(opening + writes + 'transport.invoke("agent.start", {...p});', [])
                        seen, pending = set(), [built]
                        while pending:
                            node = pending.pop()
                            if node not in seen:
                                seen.add(node)
                                pending.extend(getattr(node, 'sources', ()))
                                pending.extend(getattr(node, 'views', None) or ())
                        observations.append((Fields.visits, Fields.visits + Fields.extra, len(seen), tuple(replacements)))
                        self.assertEqual(len(indices), count)
                        expected = {f'k{i}' for i in range(count)}
                        self.assertEqual(set(built.fields), expected)
                        self.assertEqual(built.optional_fields, expected)
                        self.assertEqual(built.fields['k0'].fields, {'x': None})
                        self.assertEqual(built.fields[f'k{count - 1}'].fields, {'x': None})
                        self.assertEqual(original.fields, {})
                        self.assertEqual(original.optional_fields, set())
                        self.assertIsNot(original.fields, built.fields)
                        self.assertIsNot(original.optional_fields, built.optional_fields)
                    (small, small_total, small_graph, small_changes), (large, large_total, large_graph, large_changes) = observations
                    self.assertGreaterEqual(small, 100, observations)
                    self.assertLessEqual(large, min(2.1 * small, 12 * 200), observations)
                    self.assertLessEqual(large_total, 2.1 * small_total, observations)
                    self.assertLessEqual(large_graph, min(small_graph, 6), observations)
                    self.assertEqual((small_changes, large_changes), ((0, 0, 0), (0, 0, 0)), observations)

    def test_r14_revision_linked_rebinding_preserves_writes_and_isolation(self) -> None:
        diagnostic = 'legacy agent.start parameter headless'
        for declaration in ('let p = {}; const q = {configuration:p, ...a};',
                            'const q = {configuration:{}, ...a}; let p = q.configuration;'):
            for written in ('p', 'original'):
                with self.subTest(declaration=declaration, written=written):
                    reads = '\n'.join(f'transport.invoke("agent.start", {target});'
                                      for target in ('p', 'original', 'q.configuration'))
                    rebinds = 'if (again) { p = {first:{x:true}}; }\nif (later) { p = {second:{x:true}}; }\n'
                    source = ('let a = {};\nif (maybe) { a = {configuration:{}}; }\n'
                              f'{declaration}\nconst original = p;\nfunction isolated() {{\n'
                              f'{rebinds}{written}.headless = true;\n{reads}\n}}\n{reads}\n'
                              f'{rebinds}{written}.headless = true;\n{reads}\n')
                    self.assert_typescript_findings(source, [(line, diagnostic) for line in (9, 10, 11, 19, 20, 21)])

    def test_conditional_rebinding_preserves_aliases_and_isolation(self) -> None:
        configure = 'legacy agent.model.configure parameter mode'
        self.assert_source_findings(GUI, '''let p = {configuration: {model: "current"}}; const alias = p; const wrapper = {args: p};
if (maybe) { p = {other: true}; }\np.configuration.mode = "old";\nif (maybe) { p = {next: true}; }\ntransport.invoke("agent.model.configure", {...p});\ntransport.invoke("agent.model.configure", {...alias});
transport.invoke("agent.model.configure", {...wrapper.args});\ntransport.invoke("agent.model.configure", {...p, configuration: {model: "current"}});
function outer() {\nif (maybe) { p = {headless: true}; }\nfunction inner() {\nif (maybe) { p = {}; }\ndelete p.headless;\ntransport.invoke("agent.start", {...p});\n}\ntransport.invoke("agent.start", {...p});\n}
transport.invoke("agent.start", {...p});\ntransport.invoke("agent.model.configure", {...p});\n''',
                                    [(5, configure), (16, 'legacy agent.start parameter headless'), (19, configure)])

    def test_pi_callback_parameters_shadow_outer_literals(self) -> None:
        for parameter, outer, source, finding in (
            ('method', 'identity.whoami', 'const send = (method: string) => invoke(method, {}, false);', 'invocation'),
            ('method', 'identity.whoami',
             'async function send(method: string): Promise<Result<unknown>> { return invoke(method, {}); }', 'invocation'),
            ('name', 'harness_read', 'const register = name => pi.registerTool({name});', 'registration'),
        ):
            for shadow in ('', f'const {parameter} = "{outer}";\n'):
                with self.subTest(source=source, shadow=bool(shadow)):
                    diagnostic = f'unresolved Pi tool {finding}'
                    self.assert_source_findings(PI + 'pi_mobe.ts', shadow + source + '\n', [(1 + bool(shadow), diagnostic)])
