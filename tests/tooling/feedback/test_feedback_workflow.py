import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import yaml

from scripts.feedback import phase3_runner as runner, sync
from scripts.feedback.phase3_cloud import PhaseCloud


class Workflow(unittest.TestCase):
    def test_trusted_checkout_single_queue_and_pinned_actions(self):
        workflow = Path('.github/workflows/feedback-sync.yml').read_text(encoding='utf-8')
        self.assertIn(f"github.repository_id == '{sync.REPOSITORY_ID}'", workflow)
        self.assertIn("github.ref == 'refs/heads/dev'", workflow)
        self.assertIn('ref: ${{ github.sha }}', workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('cancel-in-progress: false', workflow)
        self.assertIn('group: mobe-feedback-sync', workflow)
        self.assertNotIn('queue: max', workflow)
        self.assertIn('  issues:\n', workflow)
        self.assertIn('  issue_comment:\n    types: [created]', workflow)
        self.assertIn("  schedule:\n    - cron: '7,22,37,52 * * * *'", workflow)
        self.assertNotIn('pull_request:', workflow)
        self.assertIn('  pull_request_target:\n    branches: [dev]\n    types: [opened, edited, closed, reopened]', workflow)
        self.assertNotIn('github.event.pull_request.head', workflow)
        self.assertIn("(github.event_name == 'workflow_dispatch' || vars.SYNC_ENABLED == 'true')", workflow)
        self.assertIn('scripts.feedback.phase3_runner "$MODE"', workflow)
        self.assertNotIn('repository_dispatch:', workflow)
        self.assertNotIn('upload-artifact', workflow)
        self.assertNotIn('ISSUE_DISPATCH_TOKEN', workflow)
        self.assertIn('::notice::FEEDBACK_CONFIGURATION_MISSING', workflow)
        self.assertIn('repositories: mobe\n', workflow)
        for line in workflow.splitlines():
            if 'uses:' in line:
                self.assertRegex(line, r'uses: [\w/-]+@[0-9a-f]{40}$')

    def test_pr_target_checks_out_only_the_protected_event_commit(self):
        flow = yaml.safe_load(Path('.github/workflows/feedback-sync.yml').read_text(encoding='utf-8'))
        self.assertEqual(flow[True]['pull_request_target']['branches'], ['dev'])
        self.assertEqual(list(flow['jobs']), ['reconcile-feedback'])
        job = flow['jobs']['reconcile-feedback']
        self.assertTrue(job['if'].startswith(f"github.repository_id == '{sync.REPOSITORY_ID}' && "
                                             "github.ref == 'refs/heads/dev' &&"))
        checkouts = [step for step in job['steps'] if step.get('uses', '').startswith('actions/checkout@')]
        self.assertEqual([step['with'] for step in checkouts], [{'ref': '${{ github.sha }}',
                                                                 'persist-credentials': False}])

    def test_workflow_steps_use_only_trusted_expression_inputs(self):
        text = Path('.github/workflows/feedback-sync.yml').read_text(encoding='utf-8')
        flow = yaml.safe_load(text)
        steps = flow['jobs']['reconcile-feedback']['steps']
        allowed = {
            'github.sha', 'github.repository_owner', 'vars.SYNC_ENABLED', 'vars.PHASE3_PUBLIC_CREATES',
            'vars.SYNC_APP_ID', "vars.SYNC_APP_ID != ''", 'secrets.SYNC_APP_PRIVATE_KEY',
            "secrets.SYNC_APP_PRIVATE_KEY != ''", 'secrets.FEISHU_SYNC_APP_ID',
            "secrets.FEISHU_SYNC_APP_ID != ''", 'secrets.FEISHU_SYNC_APP_SECRET',
            "secrets.FEISHU_SYNC_APP_SECRET != ''", 'secrets.FEEDBACK_CONFIG', "secrets.FEEDBACK_CONFIG != ''",
            "inputs.mode || 'sync'", "(inputs.mode || 'sync') == 'sync' && 'write' || 'read'",
            'inputs.confirm_large_pm', 'steps.app-token.outputs.token', 'steps.app-token.outputs.app-slug',
        }
        expressions = set(re.findall(r'\$\{\{\s*(.*?)\s*\}\}', text, re.DOTALL))
        self.assertEqual(expressions - allowed, set())
        for step in steps:
            if 'if' in step:
                self.assertEqual(step['if'], "steps.configuration.outputs.ready == 'true'")
            if 'run' in step:
                self.assertNotRegex(step['run'], r'\$\{\{|\bGITHUB_(EVENT_PATH|HEAD_REF|BASE_REF)\b')
        reconcile = next(step for step in steps if step.get('name') == 'Reconcile feedback')
        self.assertEqual(reconcile['env']['GH_TOKEN'], '${{ steps.app-token.outputs.token }}')
        self.assertEqual(reconcile['env']['PROJECT_TOKEN'], '${{ steps.app-token.outputs.token }}')
        self.assertEqual(reconcile['env']['PUBLIC_ISSUE_TOKEN'], '${{ steps.app-token.outputs.token }}')

    def test_check_reports_only_github_totals_remaining_and_elapsed_time(self):
        class Response(io.BytesIO):
            def __init__(self, remaining):
                super().__init__(b'{"private": "fixture response body"}')
                self.headers = {'x-ratelimit-remaining': remaining}

        opener = Mock()
        opener.open.side_effect = [Response('4999'), Response('4888'), Response('59'), Response('999')]

        def reconcile(_mode, _env):
            sync.request('GitHub issue', 'https://api.github.com/fixture-issue', 'fixture-token')
            sync.request('GitHub project', 'https://api.github.com/graphql', 'fixture-token', {})
            sync.Cloud.redirect_location(Mock(), 'https://api.github.com/fixture-redirect')
            sync.request('Feishu test', 'https://open.feishu.cn/fixture-record', 'fixture-token')

        stdout = io.StringIO()
        with patch.object(sync, 'build_opener', return_value=opener), patch.object(runner, 'run', reconcile), \
                redirect_stdout(stdout):
            self.assertEqual(runner.main(['check']), 0)
        self.assertEqual(opener.open.call_count, 4)
        prefix, separator, metrics = stdout.getvalue().partition(': ')
        self.assertEqual(prefix + separator, 'GitHub check requests: ')
        self.assertEqual(json.loads(metrics), {
            'rest_requests': 1, 'graphql_requests': 1, 'anonymous_requests': 1, 'total_requests': 3,
            'remaining': {'rest': 4999, 'graphql': 4888}, 'elapsed_seconds': ANY,
        })

    def test_phase3_audit_only_gates_actionable_violations(self):
        current = {"counts": {
            "8_pm_multi_row_conflicts": 2,
            "8_pm_known_pending": 1,
            "9_human_override": 1,
            "8_pm_field_mismatches": 1,
            "9_dev_status_mismatches": 2,
            "10_progress_missing": 3,
        }}
        expected = ["8_pm_field_mismatches: 1 > 0", "9_dev_status_mismatches: 2 > 0", "10_progress_missing: 3 > 0"]
        self.assertEqual(runner.check_consistency.regressions(current, current), expected)

    def test_write_gate_rejects_disabled_or_non_default_ref(self):
        for mode in ('sync', 'review'):
            for env in ({'GITHUB_REF': 'refs/heads/dev'},
                        {'GITHUB_REF': 'refs/heads/main', 'SYNC_ENABLED': 'true'},
                        {'GITHUB_REF': 'refs/pull/42/merge', 'SYNC_ENABLED': 'true'}):
                with patch.object(sync, 'Cloud') as cloud, self.assertRaises(sync.Failure):
                    runner.run(mode, env)
                cloud.assert_not_called()

    def test_scheduled_and_pr_triggered_sync_use_the_same_runner(self):
        for event in ('schedule', 'pull_request_target'):
            with (
                self.subTest(event=event),
                patch.object(sync, 'Cloud') as cloud,
                patch.object(runner, 'PhaseCloud') as phase_cloud,
                patch.object(sync, 'main') as github_plan,
                patch.object(runner.phase3, 'reconcile') as phase_plan,
                patch.object(runner.check_consistency, 'audit') as audit,
            ):
                phase_plan.side_effect = lambda api, *, capture, **options: capture('phase snapshot')
                runner.run('sync', {'GITHUB_EVENT_NAME': event, 'GITHUB_REF': 'refs/heads/dev', 'SYNC_ENABLED': 'true'})
                cloud.assert_called_once_with(check=False)
                github_plan.assert_called_once_with(cloud.return_value, check=False, phase3=True)
                phase_plan.assert_called_once_with(phase_cloud.return_value, check=False, allow_creates=False, capture=ANY)
                audit.assert_called_once_with(cloud.return_value, phase_cloud.return_value, gate=True,
                                              legacy=github_plan.return_value, planned='phase snapshot')

    def test_check_runs_both_read_only_plans_without_writes_enabled(self):
        with patch.object(sync, 'Cloud') as cloud, patch.object(runner, 'PhaseCloud') as phase_cloud, \
                patch.object(sync, 'main') as github_plan, patch.object(runner.phase3, 'reconcile') as phase_plan, \
                patch.object(runner.check_consistency, 'audit') as audit:
            phase_plan.side_effect = lambda api, *, capture, **options: capture('phase snapshot')
            runner.run('check', {'PHASE3_PUBLIC_CREATES': 'true'})
        cloud.assert_called_once_with(check=True)
        github_plan.assert_called_once_with(cloud.return_value, check=True, phase3=True)
        phase_plan.assert_called_once_with(phase_cloud.return_value, check=True, allow_creates=True, capture=ANY)
        audit.assert_called_once_with(cloud.return_value, phase_cloud.return_value, gate=False,
                                      legacy=github_plan.return_value, planned='phase snapshot')


class PrivateReview(unittest.TestCase):
    def test_refresh_writes_only_dedicated_field_and_does_not_print_private_text(self):
        cloud = Mock(board='test-project', path='base/v3/bases/fixture/tables/tblFixture/records')
        api = PhaseCloud(cloud)
        api.source_fields = {'待审核反馈': {'type': 'text'}}
        private = 'Fixture private description'
        candidate = {'record_id': 'recFixture', 'title': private, 'body_lines': [private], 'matches': []}
        field_value = json.dumps({key: value for key, value in candidate.items() if key != 'record_id'})
        main_value = 'Fixture private primary field'
        fields = [sync.PUBLIC[0], '待审核反馈']
        page = {'fields': fields, 'record_id_list': ['recFixture', 'recStale'], 'has_more': False}
        before = {**page, 'data': [[main_value, None], [main_value, 'old']]}
        after = {**page, 'data': [[main_value, field_value], [main_value, None]]}
        cloud.feishu.side_effect = [before, after]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(api.save_candidate_reviews([candidate]), 2)
        self.assertEqual(cloud.feishu.call_count, 2)
        self.assertNotIn(main_value, stdout.getvalue() + stderr.getvalue())
        cloud.save_all.assert_called_once_with({
            'recFixture': {'待审核反馈': field_value}, 'recStale': {'待审核反馈': None},
        })
        self.assertNotIn(private, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn('recFixture', stdout.getvalue() + stderr.getvalue())

    def test_invalid_config_is_rejected_before_network_access(self):
        config = {'wiki_node_token': 'fixtureWiki', 'feedback_table_id': 'tblFixture', 'members_table_id': 'tblFixture'}
        env = {'GH_TOKEN': 'fixture', 'PROJECT_TOKEN': 'fixture', 'FEEDBACK_CONFIG': json.dumps(config)}
        with patch.dict('os.environ', env, clear=True), patch.object(sync, 'request') as request, \
                self.assertRaisesRegex(sync.Failure, '^FEEDBACK_CONFIG_INVALID$'):
            sync.Cloud()
        request.assert_not_called()
