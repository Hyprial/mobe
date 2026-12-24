"""Only the dev dispatch can select a reachable staging acceptance target."""

import subprocess

from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy


WORKFLOW = 'staging-acceptance.yml'
SECRET = '${{ secrets.MOBE_STAGING_ACCOUNTS_JSON }}'
SCENARIOS = {'macos-desktop-login': 'macos-latest', 'two-account-webkit': 'ubuntu-latest',
             'group-members': 'ubuntu-latest'}
MODEL_KEY = "${{ secrets[format('{0}_DEEPSEEK_API_KEY', github.repository_owner)] }}"


def test_staging_acceptance_admission_and_credentials():
    tree = scope.tree_documents()
    workflow = tree[WORKFLOW]
    triggers = policy.triggers(workflow)
    assert set(triggers) == {'workflow_dispatch'}
    inputs = triggers['workflow_dispatch']['inputs']
    assert set(inputs) == {'ref', 'scenario', 'recording_certificate'}
    assert all(inputs[name]['required'] for name in ('ref', 'scenario'))
    assert inputs['recording_certificate']['required'] is False and inputs['recording_certificate']['default'] == ''
    assert inputs['ref']['type'] == 'string' and inputs['scenario']['type'] == 'choice'
    assert set(inputs['scenario']['options']) == SCENARIOS.keys()
    assert workflow['permissions'] == {'contents': 'read'}
    assert workflow['concurrency'] == tree['staging-user-dm-e2e.yml']['concurrency']
    assert not policy.unpinned_action_offenders(workflow, WORKFLOW)
    jobs = policy.jobs_of(workflow)
    assert set(jobs) == {'admit', 'macos-desktop-login', 'staging-user-dm', 'staging-group-members'}
    assert jobs['admit']['if'] == "github.ref == 'refs/heads/dev'"
    assert jobs['admit']['steps'][0]['with']['fetch-depth'] == 0
    assert 'secrets.' not in str(jobs['admit'])
    for name, scenario in [('macos-desktop-login', 'macos-desktop-login'), ('staging-user-dm', 'two-account-webkit'),
                           ('staging-group-members', 'group-members')]:
        job = jobs[name]
        assert job['needs'] == 'admit' and job['environment'] == 'staging'
        assert job['runs-on'] == SCENARIOS[scenario]
        assert job['if'] == f"github.ref == 'refs/heads/dev' && inputs.scenario == '{scenario}'"
        assert 'permissions' not in job and 'continue-on-error' not in job
        steps = job['steps']
        assert steps[0]['with']['ref'] == '${{ needs.admit.outputs.sha }}'
        for step in steps:
            if step.get('uses', '').startswith('actions/checkout@'):
                assert step['with']['persist-credentials'] is False
            if 'secrets.' in str(step):
                assert step['env']['MOBE_STAGING_ACCOUNTS_JSON'] == SECRET
                assert 'secrets.' not in step['run'] and 'echo' not in step['run']
                assert 'MOBE_PROD_ISSUER' in step['env'] and 'MOBE_STAGING_ISSUER' in step['env']
            assert 'continue-on-error' not in step
    assert str(workflow).count('secrets.') == str(workflow).count(SECRET) == 5
    for job_name, commands in {
        'macos-desktop-login': ['run-staging-desktop.py'],
        'staging-user-dm': ['run-staging-user-dm.py --webkit --recover', 'run-staging-user-dm.py --webkit'],
        'staging-group-members': ['run-staging-user-dm.py --group-members --recover',
                                  'run-staging-user-dm.py --group-members'],
    }.items():
        steps = jobs[job_name]['steps']
        assert [step['run'] for step in steps if SECRET in str(step)] == [
            '.venv/bin/python contract/e2e/' + command for command in commands
        ]
        assert any('git restore --source="$GITHUB_SHA" --worktree -- contract/e2e' in step.get('run', '') for step in steps)
    dm = jobs['staging-user-dm']
    assert dm['env']['MOBE_E2E_EXPECT_SHA'] == '${{ needs.admit.outputs.sha }}'
    assert 'install --with-deps webkit' in str(dm)
    assert dm['steps'][-1]['with']['path'] == '${{ runner.temp }}/staging-user-dm-evidence/result.json'
    groups = jobs['staging-group-members']
    assert groups['env']['MOBE_E2E_EXPECT_SHA'] == '${{ needs.admit.outputs.sha }}'
    assert 'install --with-deps chromium' in str(groups) and 'pi-coding-agent@0.85.1' in str(groups)
    assert groups['steps'][-1]['with']['path'].split() == [
        '${{', 'runner.temp', '}}/staging-group-members-evidence/result.json',
        '${{', 'runner.temp', '}}/staging-group-members-evidence/recording.cms',
    ]


def test_model_key_reaches_only_the_group_member_run():
    workflow = scope.tree_documents()[WORKFLOW]
    holders = [(name, step) for name, job in policy.jobs_of(workflow).items() for step in job['steps']
               if 'DEEPSEEK' in str(step)]
    ((name, step),) = holders
    assert name == 'staging-group-members' and step['env']['DEEPSEEK_API_KEY'] == MODEL_KEY
    assert step['run'] == '.venv/bin/python contract/e2e/run-staging-user-dm.py --group-members'
    assert 'secrets[' in MODEL_KEY and str(workflow).count('secrets[') == 1


def test_dispatch_rejects_tags_unmerged_commits_and_shell_text(tmp_path):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, text=True).strip()

    git('init', '-q', '-b', 'dev')
    commits = []
    for index in range(3):
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-q', '--allow-empty', '-m', str(index))
        commits.append(git('rev-parse', 'HEAD'))
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'tag', '-a', 'candidate', '-m', 'tag', commits[0])
    tag_object = git('rev-parse', 'candidate')
    git('checkout', '--detach', '-q', commits[1])
    step = scope.tree_documents()[WORKFLOW]['jobs']['admit']['steps'][1]
    assert step['env'] == {'TARGET': '${{ inputs.ref }}', 'SCENARIO': '${{ inputs.scenario }}'}
    assert '${{' not in step['run']
    output = tmp_path / 'outputs'
    refs = [*commits, 'HEAD', 'candidate', tag_object, commits[0][:9], '0' * 40, '$(touch executed)', commits[0] + '\n']
    cases = [(ref, 'two-account-webkit') for ref in refs]
    cases.extend([(commits[0], 'macos-desktop-login'), (commits[0], 'other')])
    for ref, scenario in cases:
        output.write_text('')
        env = dict(GITHUB_SHA=commits[1], TARGET=ref, SCENARIO=scenario, GITHUB_OUTPUT=str(output))
        run = subprocess.run(['bash', '-c', step['run']], cwd=tmp_path, env=env, capture_output=True)
        allowed = ref in commits[:2] and scenario in SCENARIOS
        assert (run.returncode == 0) == allowed
        assert output.read_text() == (f'sha={ref}\n' if allowed else '')
        assert not (tmp_path / 'executed').exists()
