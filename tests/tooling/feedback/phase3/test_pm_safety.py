"""PM ownership, pre-write limits and queued Feishu delivery."""
import os
import unittest
from unittest.mock import patch

from scripts.feedback import phase3 as p
from scripts.feedback import phase3_cloud as transport
from scripts.feedback import sync as s
from test_phase3 import sample_cloud, feedback, issue


def many(count, *, clear=False):
    api = sample_cloud()
    issues = [issue(n) for n in range(1, count + 1)]
    api.issues.return_value = issues
    api.project_items.return_value = {one['html_url']: {'id': f'item{i}', 'values': {}} for i, one in enumerate(issues)}
    api.feedback_records.return_value = [(f'rec{i}', feedback(one, 优先级=None if clear else ['P1']))
                                         for i, one in enumerate(issues)]
    api.progress_records.return_value = [(f'dev{i}', {p.NUMBER: one['number'], p.PRIORITY: 'P2' if clear else None})
                                         for i, one in enumerate(issues)]
    return api


class Safety(unittest.TestCase):
    def test_empty_preserves_project_even_when_legacy_just_created_the_link(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.project_items.return_value[one['html_url']]['values'].update(优先级='P0', 处理状态='解决中', 解决版本='v1')
        api.feedback_records.return_value = [('recNew', feedback(one, 优先级=[], 处理状态=None, 解决版本='  '))]
        self.assertEqual(p.audit(api)['8_pm_field_mismatches'], [])
        p.reconcile(api)
        self.assertEqual(api.write_project.call_args.args[0], [('itemA', 'Status', 'In progress')])

    def test_new_gh_row_seed_uses_project_not_labels_and_only_unambiguous_owners(self):
        api = sample_cloud()
        one = issue(10, assignees=('test-dev',))
        values = {'优先级': 'P0', '处理状态': '解决中', '解决版本': 'v1'}
        schema = api.feedback_schema.return_value
        self.assertEqual(p.seed_fields(one, values, schema, {'ou_x': 'test-dev'}),
                         {'优先级': ['P0'], '处理状态': ['解决中'], '解决版本': 'v1', '负责人': [{'id': 'ou_x'}]})
        for mapping in ({}, {'ou_x': 'test-dev', 'ou_y': 'test-dev'}):
            self.assertEqual(p.seed_fields(one, {'优先级': 'P9'}, schema, mapping), {})
        self.assertEqual(p.seed_fields(issue(1, assignees=('test-dev', 'unknown')), {}, schema,
                                       {'ou_x': 'test-dev'}), {})

    def test_seed_only_on_create_and_verify_readback(self):
        api = sample_cloud().cloud
        one = issue(10)
        api.field_names = list(s.FIELDS)
        seeds = {10: {'优先级': ['P0'], '处理状态': ['解决中'], '解决版本': 'v1'}}
        api.create_all.return_value = ['recNew']
        api.records.return_value = [('recNew', {**s.issue_record(one, 'itemA', False), **seeds[10]})]
        with patch.object(s, 'verify_board'):
            s.create_missing(api, [one], {one['html_url']: 'itemA'}, False, False, seeds=seeds)
        self.assertEqual(api.create_all.call_args.args[0][0]['处理状态'], ['解决中'])
        self.assertEqual(api.field_names, s.FIELDS)
        api.save_all.assert_not_called()
        with self.assertRaises(s.Failure):
            s.assert_no_pm_fields({'recNew': seeds[10]})

    def test_new_issue_seeds_from_project_and_checks_people_by_id(self):
        api = sample_cloud()
        raw = api.cloud
        one = issue(10, assignees=('test-dev',))
        api.project_items.return_value[one['html_url']]['values'][p.PRIORITY] = 'P0'
        api._feedback_projection.return_value = ('负责人（人员）', (), ())
        raw.field_names = list(s.FIELDS)
        raw.create_all.return_value = ['recNew']
        expected = {**s.issue_record(one, 'itemA', False), p.PRIORITY: ['P0'],
                    '负责人（人员）': [{'id': 'ou_mapped'}]}
        def readback():
            self.assertIn('负责人（人员）', raw.field_names)
            return [('recNew', expected)]
        raw.records.side_effect = readback
        values = api.project_items.return_value[one['html_url']]['values']
        seeds = {10: p.seed_fields(one, values, api.feedback_schema.return_value, {'ou_mapped': 'test-dev'})}
        with patch.object(s, 'verify_board'), patch.object(transport, 'PhaseCloud', return_value=api):
            s.create_missing(raw, [one], {one['html_url']: 'itemA'}, False, False, seeds=seeds)
        raw.create_all.assert_called_once_with([expected])
        self.assertFalse(s.matches_cell([{'id': 'ou_other'}], [{'id': 'ou_mapped'}]))

    def test_over_limit_rejects_before_publication_or_risk_flags(self):
        api = many(15)
        api.feedback_records.return_value.append(('recNew', {s.KEY: 'FB-new', s.PUBLIC[0]: 'Window is blank',
                                                             p.PRIORITY: ['P1']}))
        with self.assertRaisesRegex(s.Failure, 'PM volume'):
            p.reconcile(api, allow_creates=True)
        api.reserve_publication.assert_not_called()
        api.submit_publication.assert_not_called()
        api.flag_publication_risk.assert_not_called()
        api.write_project.assert_not_called()

    def test_guard_counts_both_destinations_before_any_writes(self):
        for count, clear in ((16, False), (11, True)):
            api = many(count, clear=clear)
            api.feedback_records.return_value[0][1].update({s.NUM: None, s.ITEM: None})
            with self.subTest(count=count), self.assertRaisesRegex(s.Failure, 'PM volume'):
                p.reconcile(api)
            for method in ('write_project', 'set_assignees', 'write_progress', 'repair_link_metadata',
                           'ensure_project_items', 'flag_publication_risk', 'submit_publication'):
                getattr(api, method).assert_not_called()
            p.reconcile(api, check=True)

    def test_limits_are_strict_and_only_explicit_manual_dev_can_confirm(self):
        for count, clear in ((15, False), (10, True)):
            p.reconcile(many(count, clear=clear))
        env = {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/dev',
               'MODE': 'sync', 'CONFIRM_LARGE_PM': 'true'}
        for override in ({'GITHUB_EVENT_NAME': 'schedule'}, {'CONFIRM_LARGE_PM': 'false'},
                         {'GITHUB_REF': 'refs/heads/main'}, {'GITHUB_REF': 'refs/heads/feat/x'}, {'MODE': 'check'}):
            with patch.dict(os.environ, {**env, **override}), self.assertRaises(s.Failure):
                p.reconcile(many(16))
        with patch.dict(os.environ, env):
            p.reconcile(many(16))

    def test_legacy_full_sync_checks_seeds_before_route_or_create(self):
        api = many(16)
        api.feedback_records.return_value = []
        for item in api.project_items.return_value.values():
            item['values'][p.PRIORITY] = 'P2'
        raw = api.cloud
        raw.comment_fields.return_value = []
        raw.records.return_value = []
        raw.mobe_issues.return_value = api.issues.return_value
        with patch.object(transport, 'PhaseCloud', return_value=api), patch.dict(os.environ, {}, clear=True), \
                patch.object(s, 'route') as route, self.assertRaisesRegex(s.Failure, 'PM volume'):
            s.main(raw, check=False, phase3=True)
        route.assert_not_called()
        raw.create_all.assert_not_called()
        raw.add.assert_not_called()

    def test_one_reconciliation_applies_all_edits_after_events_coalesce(self):
        api = many(3)
        p.reconcile(api)
        written = api.write_project.call_args.args[0]
        self.assertEqual(
            {(item, value) for item, field, value in written if field == p.PRIORITY},
            {(f'item{i}', 'P1') for i in range(3)},
        )
