"""The application port ledger is a declared generated output (decision 2026-12-20, #1357).

Like the module boundary ledger, `scripts/ci/application-port-baseline.json` only shrinks and is
written by its gate's prune-only mode from the exact PR base. Declared, a verified prune leaves the
handwritten budget; the PR gate reproduces it, and a hand edit (an added row, a kept stale row, a
ledger change without a source change) does not reproduce.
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
SPEC = importlib.util.spec_from_file_location('architecture_review_port_ledger', ROOT / 'scripts/ci/architecture_review.py')
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)
GATE_SPEC = importlib.util.spec_from_file_location('application_port_ledger_gate', ROOT / 'scripts/ci/check_application_port.py')
assert GATE_SPEC and GATE_SPEC.loader
port_gate = importlib.util.module_from_spec(GATE_SPEC)
sys.modules[GATE_SPEC.name] = port_gate
GATE_SPEC.loader.exec_module(port_gate)

GROUP = 'application-port-ledger'
LEDGER = 'scripts/ci/application-port-baseline.json'
GATE = 'scripts/ci/check_application_port.py'
REGENERATE = ('uv', 'run', '--locked', '--no-sync', 'python', '-I', GATE,
              '--write-pruned-baseline', '--base-ref', '{base}')
REVIEW_SCRIPTS = ('architecture_review.py', 'architecture_section.py', 'architecture-review-generated.json',
                  'architecture_review_actor.py', 'actor_turn_waits.py', 'actor_turn_waits_ast.py',
                  'check_module_boundaries.py', 'module_boundaries_legacy.py', 'module_boundaries_mrules.py',
                  'module_boundaries_rules.py', 'module_boundaries_scan.py', 'check_application_port.py')
HANDLER = 'src/mobe/core/edge/api/request_catalog/probe.py'
REPRODUCED = f'{GROUP}: reproduced {LEDGER}'
NOT_REPRODUCED = f'Generated files do not reproduce: {LEDGER}'


def test_registry_declares_the_port_ledger_and_its_gate():
    assert review.generated_registry()[GROUP] == {'outputs': [LEDGER],
                                                  'sources': ['src/mobe/core/edge/api/', GATE]}
    assert review.REGENERATE[GROUP] == REGENERATE


def clean_environment(path):
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    environment['PATH'] = f'{path}{os.pathsep}{environment.get("PATH", "")}'
    return environment


class Repository:
    """A git repository with the real review and port gate scripts and a synthetic edge handler."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git('init', '-q')
        for name in REVIEW_SCRIPTS:
            target = root / 'scripts/ci' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / 'scripts/ci' / name, target)
        self.handler('_alpha', '_beta', '_gamma')
        seeded = port_gate.Counter({key: count for key, count in port_gate.scan(root).items() if key[2] != 'dynamic'})
        (root / LEDGER).write_text(port_gate.render(seeded), encoding='utf-8')
        assert len(seeded) == 3
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=Ledger Fixture',
                                        '-c', 'user.email=fixture@example.invalid', *args], text=True,
                                       env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')}).strip()

    def handler(self, *names):
        target = self.root / HANDLER
        target.parent.mkdir(parents=True, exist_ok=True)
        body = ''.join(f'    app.{name}()\n' for name in names) or '    return None\n'
        target.write_text(f'def handle(app):\n{body}', encoding='utf-8')

    def rows(self):
        return json.loads((self.root / LEDGER).read_text(encoding='utf-8'))

    def commit(self):
        self.git('add', '.')
        self.git('commit', '--no-verify', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')


def edit(repository, problem):
    ledger = repository.root / LEDGER
    rows = port_gate.load_ledger(ledger)
    if problem == 'ledger-only':
        del rows[(HANDLER, '_beta', 'attribute')]
    elif problem == 'stale-row-kept':
        repository.handler('_alpha')
        del rows[(HANDLER, '_gamma', 'attribute')]
    else:
        repository.handler('_alpha', '_gamma')
        del rows[(HANDLER, '_beta', 'attribute')]
        if problem == 'added-row':
            rows[(HANDLER, '_delta', 'attribute')] = 1
    ledger.write_text(port_gate.render(rows), encoding='utf-8')


@pytest.mark.parametrize('problem', ['prune', 'added-row', 'stale-row-kept', 'ledger-only'])
def test_check_generated_reproduces_only_a_port_ledger_prune(tmp_path, problem):
    repository = Repository(tmp_path / 'repo')
    edit(repository, problem)
    committed = (repository.root / LEDGER).read_bytes()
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
        assert result.returncode == 0, result.stderr
        assert REPRODUCED in result.stdout
        assert (repository.root / LEDGER).read_bytes() == committed
        assert '_beta' not in committed.decode() and '_gamma' in committed.decode()
        return
    assert result.returncode != 0
    assert REPRODUCED not in result.stdout
    expected = {'added-row': NOT_REPRODUCED, 'stale-row-kept': NOT_REPRODUCED,
                'ledger-only': f'{GROUP}: generated changes require a generator or source change'}[problem]
    assert expected in result.stderr, result.stderr
