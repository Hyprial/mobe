"""The module boundary ledger is a declared generated output (owner decision 2026-12-08).

A verified ledger diff leaves the handwritten budget the way the OpenAPI, GUI and CLI outputs do,
and the PR gate reproduces the ledger from the exact PR base with the boundary gate's prune-only
write mode. A hand edit (an added row, an edited reason, a stale row kept) does not reproduce.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[4]
REVIEW_SPEC = importlib.util.spec_from_file_location('architecture_review_ledger', ROOT / 'scripts/ci/architecture_review.py')
assert REVIEW_SPEC and REVIEW_SPEC.loader
review = importlib.util.module_from_spec(REVIEW_SPEC)
REVIEW_SPEC.loader.exec_module(review)
REGISTRY = review.generated_registry()
GATE_SPEC = importlib.util.spec_from_file_location('module_boundaries_ledger', ROOT / 'scripts/ci/check_module_boundaries.py')
assert GATE_SPEC and GATE_SPEC.loader
gate = importlib.util.module_from_spec(GATE_SPEC)
sys.modules[GATE_SPEC.name] = gate
GATE_SPEC.loader.exec_module(gate)


@pytest.fixture(autouse=True)
def untouched_actor_turn(monkeypatch):
    monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())

LEDGER = 'scripts/ci/module-boundary-baseline.json'
GROUP = 'module-boundary-ledger'
BASE = 'b' * 40
HEAD = 'a' * 40
ACTOR_SCRIPTS = ('architecture_review_actor.py', 'actor_turn_waits.py', 'actor_turn_waits_ast.py')
GATE_SCRIPTS = ('check_module_boundaries.py', 'module_boundaries_legacy.py', 'module_boundaries_mrules.py',
                'module_boundaries_rules.py', 'module_boundaries_scan.py')
REGENERATE = ('uv', 'run', '--locked', '--no-sync', 'python', '-I', 'scripts/ci/check_module_boundaries.py',
              '--write-pruned-baseline', '--base-ref', '{base}')
OLD_GROUPS = {
    'openapi': ('uv', 'run', '--locked', '--no-sync', 'python', 'scripts/verify/dump_daemon_openapi.py', '--write'),
    'declarations': ('uv', 'run', '--locked', '--no-sync', 'python', 'scripts/verify/dump_daemon_request_declarations.py',
                     '--write'),
    'tailcat-invalid-commands': ('uv', 'run', '--locked', '--no-sync', 'python', '-I',
                                 'scripts/verify/generate_tailcat_invalid_commands.py', '--write'),
    'gui': ('node', 'gui/scripts/generate-reference-client.mjs'),
    'cli': ('uv', 'run', '--locked', '--no-sync', 'python', 'scripts/verify/check_cli_help_inventory.py', '--write'),
}
ROW = ('    {"rule":"public-face-bypass","source":"mobe.cli.commands.%s","forbidden":"mobe.core.domain.cells.store:Token [from]",'
       '"target":"mobe.core.domain.cells.store","witness":[],"count":1,"reason":"existing debt of %s"}')
CLIENT = 'mobe.cli.commands.probe'
KERNEL = 'mobe.kernel.impl.probe'
ADDED = 'mobe.kernel.impl.added'
STORE = 'mobe.core.domain.cells.kinds.user.store'
DEBT = f'from {STORE} import Token\n'
REPRODUCED = f'{GROUP}: reproduced {LEDGER}'
NOT_REPRODUCED = f'Generated files do not reproduce: {LEDGER}'


def deletion(rows, index):
    """The file entry GitHub sends for a ledger diff that deletes one row and changes nothing else."""

    body = '\n'.join(('-' if position == index else ' ') + row for position, row in enumerate(rows))
    return dict(filename=LEDGER, status='modified', additions=0, deletions=1,
                patch=f'@@ -4,{len(rows)} +4,{len(rows) - 1} @@\n{body}')


def changed_files(*paths):
    def git_output(command, *, cwd):
        if command[1] == 'cat-file':
            return (review.ROOT / command[3].removeprefix('HEAD:')).read_bytes()
        return ''.join(f'{path}\0' for path in paths).encode()
    return git_output


def test_tailcat_command_generation_is_limited_to_one_corpus():
    assert REGISTRY['tailcat-invalid-commands'] == {
        'outputs': ['contract/sidecar-tailcat/golden/invalid-commands.jsonl'],
        'sources': ['scripts/verify/generate_tailcat_invalid_commands.py', 'contract/sidecar-tailcat/golden/commands.jsonl'],
    }


def test_tailcat_generator_rebuilds_the_missing_corpus(tmp_path):
    spec = REGISTRY['tailcat-invalid-commands']
    output, = spec['outputs']
    for source in spec['sources']:
        (tmp_path / source).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / source, tmp_path / source)
    script = tmp_path / 'scripts/verify/generate_tailcat_invalid_commands.py'
    command = [sys.executable, '-I', str(script)]
    subprocess.run([*command, '--write'], cwd=tmp_path, check=True)
    generated = (tmp_path / output).read_bytes()
    assert generated == (ROOT / output).read_bytes()
    assert b'org-admission-' not in generated
    roster, = (
        row for row in map(json.loads, generated.splitlines())
        if row['op'] == 'dm-roster' and row.get('requestId') == 'roster'
    )
    assert roster['params'] == {'tailnetId': 'org-space'}
    subprocess.run(command, cwd=tmp_path, check=True)
    (tmp_path / output).write_bytes(b'{}\n')
    assert subprocess.run(command, cwd=tmp_path).returncode == 1


def test_registry_declares_the_ledger_and_the_gate_that_generates_it():
    registry = review.generated_registry()
    assert registry[GROUP] == {'outputs': [LEDGER], 'sources': ['src/mobe/', *(f'scripts/ci/{name}' for name in GATE_SCRIPTS)]}
    assert review.REGENERATE[GROUP] == REGENERATE
    assert {group: review.REGENERATE[group] for group in OLD_GROUPS} == OLD_GROUPS
    assert set(registry) == {GROUP, 'application-port-ledger', *OLD_GROUPS}


@pytest.mark.parametrize('verified', [True, False])
def test_deletions_only_ledger_diff_leaves_the_handwritten_budget(monkeypatch, verified):
    """Undeclared, the ledger deletion is handwritten and exceeds the budget; declared, it is reproduction evidence."""

    source = dict(filename='src/mobe/core/edge/adapters/platform/x.py', status='modified', additions=1, deletions=0,
                  patch='@@ -0,0 +1 @@\n+new')
    ledger = deletion([ROW % (name, name) for name in ('x', 'y', 'z')], 1)
    pull = {'base': {'ref': 'dev', 'sha': BASE}, 'head': {'sha': HEAD}, 'number': 1, 'title': 'Prune', 'body': ''}
    seen = []

    def ask(_policy, content):
        payload = json.loads(content)
        if 'changes' in payload:
            seen.append((None, [json.loads(change)[1] for change in payload['changes']]))
        else:
            seen.append((payload['review'], [file['path'] for file in payload['files']]))
        return {'status': 'aligned', 'summary': 'Source reviewed.', 'findings': []}

    declared = review.generated_registry()
    monkeypatch.setattr(review, 'LIMIT', len(json.dumps([review.checked_patch(source)], ensure_ascii=False)))
    monkeypatch.setattr(review, 'ask', ask)
    monkeypatch.setattr(review, 'api', lambda *_, **__: 'policy')
    monkeypatch.setattr(review, 'verified_generated', lambda _: verified)
    monkeypatch.setattr(review, 'generated_registry', lambda: {group: spec for group, spec in declared.items() if group != GROUP})
    before = review.report_for(pull, [source, ledger])
    assert before == {'status': 'aligned', 'summary': 'Source reviewed.', 'findings': []}
    assert seen.pop() == ('按声明审查', [source['filename'], LEDGER])
    monkeypatch.setattr(review, 'generated_registry', lambda: declared)
    after = review.report_for(pull, [source, ledger])
    if verified:
        assert after == {'status': 'aligned', 'summary': 'Source reviewed.', 'findings': []}
        assert seen == [(None, [source['filename']])]
    else:
        assert after['status'] == 'incomplete'
        assert after['findings'] == [f'{LEDGER}: reproduction not verified for this head and base']
        assert seen == []


def test_a_ledger_change_without_a_source_change_is_refused(monkeypatch, tmp_path):
    ledger = deletion([ROW % ('x', 'x'), ROW % ('y', 'y')], 1)
    report = review.report_for({'base': {'sha': BASE}, 'title': 'Ledger only', 'body': ''}, [ledger])
    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'{LEDGER}: no generator or source change in this PR']
    monkeypatch.setattr(review, 'ROOT', tmp_path)
    monkeypatch.setattr(review, 'generated_registry', lambda: REGISTRY)
    monkeypatch.setattr(review.subprocess, 'check_output', changed_files(LEDGER))
    with pytest.raises(ValueError, match=f'{GROUP}: generated changes require a generator or source change'):
        review.verify_generated_worktree(BASE)


def test_the_gate_runs_the_generator_with_the_exact_base(monkeypatch, tmp_path):
    output = tmp_path / LEDGER
    output.parent.mkdir(parents=True)
    output.write_bytes(b'{}\n')
    commands = []

    def regenerate(command, *, cwd, check):
        assert cwd == tmp_path and check and not output.exists()
        commands.append(tuple(command))
        output.write_bytes(b'{}\n')

    monkeypatch.setattr(review, 'ROOT', tmp_path)
    monkeypatch.setattr(review, 'generated_registry', lambda: REGISTRY)
    monkeypatch.setattr(review.subprocess, 'check_output', changed_files(LEDGER, 'src/mobe/x.py'))
    monkeypatch.setattr(review.subprocess, 'run', regenerate)
    assert review.verify_generated_worktree(BASE) == 0
    assert commands == [(*REGENERATE[:-1], BASE)]


def test_the_other_groups_run_their_commands_unchanged(monkeypatch, tmp_path):
    commands = []
    (tmp_path / 'generated.json').write_bytes(b'{}\n')
    monkeypatch.setattr(review, 'ROOT', tmp_path)
    monkeypatch.setattr(review, 'generated_registry',
                        lambda: {group: {'outputs': ['generated.json'], 'sources': ['source.py']} for group in OLD_GROUPS})
    monkeypatch.setattr(review.subprocess, 'check_output', changed_files('generated.json', 'source.py'))
    monkeypatch.setattr(review.subprocess, 'run', lambda command, *, cwd, check: commands.append(tuple(command)) or
                        (tmp_path / 'generated.json').write_bytes(b'{}\n'))
    assert review.verify_generated_worktree(BASE) == 0
    assert commands == list(OLD_GROUPS.values())


def test_the_workflow_passes_the_exact_base_to_the_check():
    text = (ROOT / review.GATE_WORKFLOW).read_text(encoding='utf-8')
    assert ('          REVIEW_BASE_SHA: ${{ github.event.pull_request.base.sha }}\n'
            '        run: uv run --locked --no-sync python -I scripts/ci/architecture_review.py --check-generated '
            '"${REVIEW_BASE_SHA}"\n') in text


class Repository:
    """A git repository holding the real review and gate scripts, a synthetic tree and its ledger."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git('init', '-q')
        for name in ('architecture_review.py', 'architecture_section.py', 'architecture-review-generated.json', *ACTOR_SCRIPTS, *GATE_SCRIPTS):
            target = root / 'scripts/ci' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / 'scripts/ci' / name, target)
        for relative, text in gate.mrules.SCAFFOLD.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding='utf-8')
        self.write(CLIENT, DEBT * 2)
        self.write(KERNEL, DEBT)
        self.write(STORE, 'Token = 1\n')
        self.ledger = root / LEDGER
        self.ledger.write_text(gate.mrules.render_ledger(gate.mrules.seed_entries(gate.audit_tree(root))), encoding='utf-8')
        self.base = self.commit()
        self.rows = list(gate.mrules.read_ledger(self.ledger).values())

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=Ledger Fixture',
                                        '-c', 'user.email=fixture@example.invalid', *args], text=True,
                                       env=clean_environment()).strip()

    def write(self, module, text):
        target = self.root / 'src' / (module.replace('.', '/') + '.py')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    def commit(self):
        self.git('add', '.')
        self.git('commit', '--no-verify', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def keep(self, rows):
        self.ledger.write_text(gate.mrules.render_ledger(rows), encoding='utf-8')


def clean_environment(path=None):
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    if path is not None:
        environment['PATH'] = f'{path}{os.pathsep}{environment.get("PATH", "")}'
    return environment


def without_kernel(rows):
    return [row for row in rows if row['source'] != KERNEL]


def edit(repository, problem):
    if problem == 'ledger-only':
        repository.keep(without_kernel(repository.rows))
        return
    if problem == 'added-row':
        repository.write(ADDED, DEBT)
        repository.keep(gate.mrules.seed_entries(gate.audit_tree(repository.root)))
        return
    repository.write(KERNEL, 'Token = None\n')
    kept = without_kernel(repository.rows)
    if problem == 'edited-reason':
        kept = [{**row, 'reason': 'a reason the base never had'} if row['source'] == CLIENT and row['rule'].startswith('M1')
                else row for row in kept]
    if problem == 'stale-row-kept':
        kept = [row for row in repository.rows if not (row['source'] == KERNEL and row['rule'] == 'reverse-domain')]
    repository.keep(kept)


@pytest.mark.parametrize('problem', ['prune', 'added-row', 'edited-reason', 'stale-row-kept', 'ledger-only'])
def test_check_generated_entry_point_reproduces_only_a_prune(tmp_path, problem):
    """The workflow's command, `python -I scripts/ci/architecture_review.py --check-generated <base>`, on a real
    git repository with the real scripts. `uv run --locked --no-sync python` needs the project environment, so a
    `uv` on PATH checks that exact prefix and runs the rest with this interpreter."""

    repository = Repository(tmp_path / 'repo')
    edit(repository, problem)
    committed = repository.ledger.read_bytes()
    repository.commit()
    shim = tmp_path / 'bin' / 'uv'
    shim.parent.mkdir()
    shim.write_text('#!/bin/sh\n[ "$1 $2 $3 $4" = "run --locked --no-sync python" ] || '
                    '{ echo "unexpected uv command: $*" >&2; exit 97; }\n'
                    f'shift 4\nexec "{sys.executable}" "$@"\n', encoding='utf-8')
    shim.chmod(0o755)
    result = subprocess.run([sys.executable, '-I', 'scripts/ci/architecture_review.py', '--check-generated', repository.base],
                            cwd=repository.root, env=clean_environment(shim.parent), capture_output=True, text=True,
                            timeout=300)
    assert 'unexpected uv command' not in result.stderr
    if problem == 'prune':
        generator, reproduced = result.stdout.strip().split('\n')
        assert (result.returncode, reproduced) == (0, REPRODUCED), result.stderr
        assert json.loads(generator)['baseline'] == {'mode': 'prune', 'baseEntries': 4, 'entries': 2, 'removed': 2, 'growth': {}}
        assert repository.ledger.read_bytes() == committed
        assert len(gate.mrules.read_ledger(repository.ledger)) == len(repository.rows) - 2
        return
    assert result.returncode != 0
    assert REPRODUCED not in result.stdout
    expected = {'added-row': f'module-boundary {ADDED} -> ', 'edited-reason': NOT_REPRODUCED,
                'stale-row-kept': NOT_REPRODUCED,
                'ledger-only': f'{GROUP}: generated changes require a generator or source change'}[problem]
    assert expected in result.stderr, result.stderr
