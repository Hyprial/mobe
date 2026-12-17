"""When contributing-rules requires the ``## Architecture`` section, and the workflow step that checks it.

The section is required exactly when the architecture review would hand the pull request to the
model. The step test runs the real step script of ``contributing-rules.yml`` with stand-ins for ``gh`` and
``uv``; the stand-in ``uv`` runs the step's own ``python`` command line with this interpreter.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location('check_pr_hygiene_section', ROOT / 'scripts/ci/check_pr_hygiene.py')
assert SPEC and SPEC.loader
hygiene = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hygiene)
KEYS = ['模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待']
COMPLETE = 'Submitted-by: agent:claude-code\n\n## Architecture\n' + '\n'.join(f'- {key}：无' for key in KEYS) + '\n'
WHOLE = 'PR 正文缺少 ## Architecture 一节；编辑 PR 正文补齐后本检查自动重跑。'
TWO = 'PR 正文缺少 ## Architecture 一节（或其中的 边界账本、生成物）；编辑 PR 正文补齐后本检查自动重跑。'
NOT_REQUIRED = '不需要 ## Architecture 一节'
PRODUCT = {'filename': 'src/mobe/core/app/a.py', 'status': 'modified'}
DOCS = {'filename': 'docs/guides/a.md', 'status': 'modified'}


def registry():
    return json.loads((ROOT / 'scripts/ci/architecture-review-generated.json').read_text(encoding='utf-8'))


def check(tmp_path, body, files):
    (tmp_path / 'body.txt').write_text(body, encoding='utf-8')
    (tmp_path / 'files.json').write_text(json.dumps(files), encoding='utf-8')
    return hygiene.main(['architecture-section', '--body-file', str(tmp_path / 'body.txt'),
                         '--files-file', str(tmp_path / 'files.json')])


@pytest.mark.parametrize('files', [
    [PRODUCT],
    [DOCS, {'filename': 'docs/old.py', 'previous_filename': 'src/mobe/old.py', 'status': 'renamed'}],
    [{'filename': 'scripts/ci/architecture-review-generated.json', 'status': 'modified'}],
    [{'filename': registry()['openapi']['outputs'][0], 'status': 'modified'}],
], ids=['product', 'product-renamed-away', 'generated-registry', 'generated-output'])
def test_a_pr_the_model_reviews_requires_the_section(tmp_path, capsys, files):
    assert check(tmp_path, 'Submitted-by: agent:claude-code\n', files) == 1
    assert WHOLE in capsys.readouterr().err
    assert check(tmp_path, COMPLETE, files) == 0


def test_a_replay_declaration_requires_the_section(tmp_path, capsys):
    body = 'Submitted-by: agent:claude-code\n\n/architecture-review replay scripts/refactor/move.json\n'
    assert check(tmp_path, body, [DOCS]) == 1
    assert WHOLE in capsys.readouterr().err


@pytest.mark.parametrize('files', [[DOCS], [DOCS, {'filename': 'tests/a/test_b.py', 'status': 'added'}],
                                   [{'filename': 'scripts/ci/gate.mjs', 'status': 'modified'}]])
def test_other_prs_do_not_require_the_section(tmp_path, capsys, files):
    assert check(tmp_path, 'Submitted-by: agent:claude-code\n', files) == 0
    out, err = capsys.readouterr()
    assert NOT_REQUIRED in out
    assert err == ''


def test_missing_keys_are_named(tmp_path, capsys):
    body = COMPLETE.replace('- 边界账本：无\n', '').replace('- 生成物：无\n', '')
    assert check(tmp_path, body, [PRODUCT]) == 1
    assert TWO in capsys.readouterr().err


def check_step():
    workflow = yaml.safe_load((ROOT / '.github/workflows/contributing-rules.yml').read_text(encoding='utf-8'))
    steps = [step for step in workflow['jobs']['contributing-rules']['steps'] if 'architecture-section' in str(step.get('run'))]
    assert len(steps) == 1, 'contributing-rules must have exactly one ## Architecture step'
    return steps[0]


def run_step(tmp_path, body, files, *, changed_files=None, pages=1):
    bash, jq = shutil.which('bash'), shutil.which('jq')
    if bash is None or jq is None:
        pytest.fail('bash and jq are required to run the contributing-rules step (both are on GitHub ubuntu images)')
    stubs = tmp_path / 'bin'
    stubs.mkdir()
    pull = {'body': body, 'created_at': '2026-12-08T00:00:00Z',
            'changed_files': len(files) if changed_files is None else changed_files}
    (tmp_path / 'pr.json').write_text(json.dumps(pull), encoding='utf-8')
    size = max(1, -(-len(files) // pages))
    (tmp_path / 'files.json').write_text(
        '\n'.join(json.dumps(files[start:start + size]) for start in range(0, max(len(files), 1), size)), encoding='utf-8')
    (stubs / 'gh').write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{tmp_path}/gh.args"\n'
        f'case "$*" in *"/files"*) cat "{tmp_path}/files.json" ;; *) cat "{tmp_path}/pr.json" ;; esac\n')
    (stubs / 'uv').write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/uv.args"\n'
        f'while [ "$1" != python ]; do shift; done\nshift\nexec "{sys.executable}" "$@"\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    temp = tmp_path / 'runner-temp'
    temp.mkdir()
    env = {'PATH': os.pathsep.join([str(stubs), str(Path(jq).parent), '/usr/bin', '/bin']),
           'GITHUB_REPOSITORY': 'example/repo', 'PR_NUMBER': '7', 'RUNNER_TEMP': str(temp),
           'PYTHON_VERSION': '3.12', 'GH_TOKEN': 'token-stand-in', 'PYTHONDONTWRITEBYTECODE': '1'}
    return subprocess.run([bash, '--noprofile', '--norc', '-eo', 'pipefail'], input=check_step()['run'], text=True,
                          capture_output=True, env=env, cwd=ROOT, check=False)


def test_the_step_is_part_of_the_pr_hygiene_job_and_reads_the_live_pull():
    step = check_step()
    assert step['env']['GH_TOKEN'] == '${{ github.token }}'
    assert step['run'].lstrip().startswith('set -euo pipefail')
    assert 'gh api --paginate "repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}/files?per_page=100"' in step['run']
    assert 'scripts/ci/check_pr_hygiene.py architecture-section' in ' '.join(step['run'].split())
    assert 'if' not in step


def test_the_workflow_step_fails_a_product_pr_without_the_section(tmp_path):
    proc = run_step(tmp_path, 'Submitted-by: agent:claude-code\n', [PRODUCT, DOCS], pages=2)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert WHOLE in proc.stderr
    args = (tmp_path / 'gh.args').read_text().splitlines()
    assert 'repos/example/repo/pulls/7/files?per_page=100' in args and '--paginate' in args
    uv = (tmp_path / 'uv.args').read_text().splitlines()
    assert uv[uv.index('scripts/ci/check_pr_hygiene.py') + 1] == 'architecture-section'


def test_the_workflow_step_names_the_missing_keys(tmp_path):
    body = COMPLETE.replace('- 边界账本：无\n', '').replace('- 生成物：无\n', '')
    proc = run_step(tmp_path, body, [PRODUCT])
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert TWO in proc.stderr


def test_the_workflow_step_passes_a_complete_section_and_a_docs_pr(tmp_path):
    complete, docs = tmp_path / 'complete', tmp_path / 'docs'
    complete.mkdir()
    docs.mkdir()
    proc = run_step(complete, COMPLETE, [PRODUCT, DOCS], pages=2)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    proc = run_step(docs, 'Submitted-by: agent:claude-code\n', [DOCS])
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert NOT_REQUIRED in proc.stdout


def test_the_workflow_step_fails_when_the_file_list_is_short(tmp_path):
    proc = run_step(tmp_path, COMPLETE, [PRODUCT], changed_files=2)
    assert proc.returncode != 0
    assert 'PR 文件列表不完整：API 返回 1 个文件，changed_files 为 2' in proc.stderr
    assert not (tmp_path / 'uv.args').exists()
