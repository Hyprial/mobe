"""Wire-level regression tests; all remote transports are replaced by mocks."""

import os
import unittest
from datetime import datetime, timezone
from http.client import IncompleteRead
from unittest.mock import Mock, patch

from scripts.feedback import phase3 as p
from scripts.feedback import phase3_cloud as transport
from scripts.feedback import sync as s


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.raw = Mock(board="P_test", path="base/v3/bases/demo/tables/tblInput/records",
                        gh="mock-read-token", project_token="mock-write-token")
        self.api = transport.PhaseCloud(self.raw)

    @staticmethod
    def merged(number, **fields):
        return {"number": number, "node_id": f"PR_{number}", "title": "docs: explain streaming",
                "head": {"ref": "docs/streaming"}, "body": "Issue: #10", "state": "closed",
                "merged_at": "2026-01-01", "html_url": f"https://github.com/{s.PUBLIC_REPO}/pull/{number}",
                "author_association": "MEMBER", **fields}

    def test_open_pull_graphql_refresh_maps_fields_and_checks_pagination(self):
        node = {"number": 25, "id": "PR_25", "body": "Issue: #10", "state": "OPEN",
                "mergedAt": None, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
                "authorAssociation": "MEMBER", "isDraft": True, "url": f"https://github.com/{s.PUBLIC_REPO}/pull/25",
                "title": "Implementation", "headRefName": "implementation",
                "isCrossRepository": False, "author": {"__typename": "User"}}
        self.raw.gql.return_value = {"repository": {"pullRequests": {
            "totalCount": 1, "nodes": [node], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        pulls = self.api.open_pulls()
        self.assertEqual(pulls, [{"number": 25, "node_id": "PR_25", "body": "Issue: #10", "state": "open",
                                 "merged_at": None, "created_at": "2026-01-01T00:00:00Z",
                                 "updated_at": "2026-01-01T00:00:00Z", "author_association": "MEMBER",
                                 "draft": True, "html_url": node["url"], "title": "Implementation",
                                 "head": {"ref": "implementation"}, "same_repository": True, "author_type": "User"}])
        query = self.raw.gql.call_args.args[0]
        self.assertIn("states:OPEN", query)
        self.assertEqual(self.raw.gql.call_args.kwargs["owner"], s.OWNER)

    def test_cross_repository_and_bot_open_pulls_are_marked_for_trust_decisions(self):
        node = {"number": 25, "id": "PR_25", "body": "Issue: #10", "state": "OPEN",
                "mergedAt": None, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
                "authorAssociation": "CONTRIBUTOR", "isDraft": False, "url": f"https://github.com/{s.PUBLIC_REPO}/pull/25",
                "title": "Implementation", "headRefName": "implementation",
                "isCrossRepository": True, "author": {"__typename": "Bot"}}
        self.raw.gql.return_value = {"repository": {"pullRequests": {
            "totalCount": 1, "nodes": [node], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        pull, = self.api.open_pulls()
        self.assertEqual(pull["same_repository"], False)
        self.assertEqual(pull["author_type"], "Bot")
        self.assertEqual(p.trusted_issue_refs(pull), set())
        self.assertEqual(p.untrusted_reason(pull), "fork")

    def test_null_graphql_author_does_not_gain_same_repository_trust(self):
        node = {"number": 25, "id": "PR_25", "body": "Issue: #10", "state": "OPEN",
                "mergedAt": None, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
                "authorAssociation": "CONTRIBUTOR", "isDraft": False,
                "url": f"https://github.com/{s.PUBLIC_REPO}/pull/25",
                "title": "Implementation", "headRefName": "implementation",
                "isCrossRepository": False, "author": None}
        self.raw.gql.return_value = {"repository": {"pullRequests": {
            "totalCount": 1, "nodes": [node], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        pull, = self.api.open_pulls()
        self.assertIs(pull["same_repository"], True)
        self.assertIsNone(pull["author_type"])
        self.assertEqual(p.untrusted_reason(pull), "author-type-unknown")
        self.assertEqual(p.trusted_issue_refs(pull), set())

    def test_missing_cross_repository_flag_is_rejected_before_any_trust_decision(self):
        node = {"number": 25, "id": "PR_25", "body": "Issue: #10", "state": "OPEN",
                "mergedAt": None, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
                "authorAssociation": "CONTRIBUTOR", "isDraft": False, "url": f"https://github.com/{s.PUBLIC_REPO}/pull/25",
                "title": "Implementation", "headRefName": "implementation", "author": None}
        self.raw.gql.return_value = {"repository": {"pullRequests": {
            "totalCount": 1, "nodes": [node], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        with self.assertRaises(s.Failure) as caught:
            self.api.open_pulls()
        self.assertEqual(caught.exception.public_code, s.FailureCode.GITHUB_PR_LIST_INVALID)

    def test_rest_head_repository_and_author_type_drive_trust_without_extra_requests(self):
        base = self.merged(1, merged_at=None, state="open", author_association="CONTRIBUTOR")
        same_repo = {"ref": "x", "repo": {"full_name": s.PUBLIC_REPO}}
        for label, head, user, reason in (
            ("same repository branch", same_repo, {"type": "User"}, None),
            ("fork branch", {"ref": "x", "repo": {"full_name": "someone/fork"}}, {"type": "User"}, "fork"),
            ("head repository deleted", {"ref": "x", "repo": None}, {"type": "User"}, "head-repository-unknown"),
            ("head repository name missing", {"ref": "x", "repo": {}}, {"type": "User"},
             "head-repository-unknown"),
            ("bot on a same repository branch", same_repo, {"type": "Bot"}, "bot-author"),
            ("null author on a same repository branch", same_repo, None, "author-type-unknown"),
        ):
            with self.subTest(label=label):
                pr = {**base, "head": head, "user": user}
                with patch.object(s, "request", return_value=[pr]):
                    listed, = self.api.pulls()
                self.assertEqual(p.untrusted_reason(listed), reason)
                self.assertEqual(bool(p.trusted_issue_refs(listed)), reason is None)
        self.raw.gql.assert_not_called()

    def test_missing_rest_head_only_makes_that_pull_untrusted(self):
        pr = self.merged(1, merged_at=None, state="open", author_association="CONTRIBUTOR",
                         user={"type": "User"})
        del pr["head"]
        with patch.object(s, "request", return_value=[pr]):
            listed, = self.api.pulls()
        self.assertIsNone(listed["same_repository"])
        self.assertEqual(p.untrusted_reason(listed), "head-repository-unknown")
        self.assertEqual(p.trusted_issue_refs(listed), set())
        self.raw.gql.assert_not_called()

    def test_open_pull_graphql_incomplete_page_fails(self):
        self.raw.gql.return_value = {"repository": {"pullRequests": {
            "totalCount": 2, "nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": None}}}}
        with self.assertRaises(s.Failure) as caught:
            self.api.open_pulls()
        self.assertEqual(caught.exception.public_code, s.FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE)

    def test_merged_prs_count_as_progress_without_any_file_lookups(self):
        prs = [self.merged(1), self.merged(2, title="design(scope): feature")]
        with patch.object(s, "request", return_value=prs):
            pulls = self.api.pulls()
        self.assertEqual([p.dev_status({"state": "open"}, [pr]) for pr in pulls], ["In progress", "In progress"])
        self.raw.gql.assert_not_called()

    def test_single_record_read_validates_identity_and_requests_pm_projection(self):
        self.api.source_fields = {"负责人（人员）": {"id": "fldOwner", "type": "user"}}
        names = ["负责人（人员）" if name == "负责人" else name for name in transport.FEEDBACK_FIELDS]
        query = ["fldOwner" if name == "负责人" else name for name in transport.FEEDBACK_FIELDS]
        rows = {"record_id_list": ["recOne"], "fields": names, "data": [[None] * len(names)]}
        self.raw.feishu.return_value = rows
        record, fields = self.api.feedback_record("recOne")
        self.assertEqual(record, "recOne")
        self.assertIn("负责人", fields)
        self.raw.feishu.assert_called_once_with(self.raw.path + "/batch_get", {
            "record_id_list": ["recOne"], "select_fields": query,
        })
        rows["record_id_list"] = ["recOther"]
        with self.assertRaises(s.Failure):
            self.api.feedback_record("recOne")

    def test_feishu_schema_detects_supported_pm_types_and_omits_stray_priority(self):
        self.raw.feishu.return_value = {"fields": [
            {"name": "处理状态", "type": "select", "options": [{"name": "待解决"}]},
            {"name": "优先级", "type": "select", "options": [{"name": x} for x in (*p.PRIORITIES, "stray option")]},
            {"name": "解决版本", "type": "text"},
        ]}
        self.assertEqual(self.api.feedback_schema(), {
            "处理状态": ("待解决",), "优先级": p.PRIORITIES, "解决版本": None,
        })

    def test_project_writes_use_option_ids_and_clear_empty_values(self):
        self.raw.gql.side_effect = [
            {"nodes": [{"id": "itemA", "status": {"name": "In progress"},
                        "content": {"number": 10, "url": s.DEST + "10", "state": "OPEN"}}]},
            {f"m{i}": {"projectV2Item": {"id": "itemA"}} for i in range(3)},
        ]
        fields = {"Status": {"id": "status", "type": "SINGLE_SELECT", "options": {"Todo": "optA"}},
                  "处理状态": {"id": "triage", "type": "SINGLE_SELECT", "options": {}},
                  "解决版本": {"id": "version", "type": "TEXT", "options": {}}}
        self.api.write_project([("itemA", "Status", "Todo"), ("itemA", "处理状态", None),
                                ("itemA", "解决版本", "1.2.0")], fields, status_urls={"itemA": s.DEST + "10"})
        query = self.raw.gql.call_args.args[0]
        x = self.raw.gql.call_args.kwargs
        self.assertIn("clearProjectV2ItemFieldValue", query)
        self.assertEqual(x["x0"]["value"], {"singleSelectOptionId": "optA"})
        self.assertEqual(x["x1"], {"projectId": "P_test", "itemId": "itemA", "fieldId": "triage"})
        self.assertEqual(x["x2"]["value"], {"text": "1.2.0"})

    def test_status_hold_uses_24_hours_correct_project_and_any_human_event(self):
        from datetime import datetime, timezone
        def history(item, actor, project='P_test'):
            event = {'actor': {'__typename': actor}, 'project': {'id': project}, 'wasAutomated': False}
            return {'id': item, 'content': {'timelineItems': {'pageInfo': {'hasNextPage': False}, 'nodes': [event]}}}
        self.raw.gql.return_value = {'nodes': [history('a', 'Bot'), history('b', 'User', 'other'), history('c', 'User')]}
        now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
        self.assertEqual(self.api.recent_status_edits(['a', 'b', 'c'], now=now), {'c'})
        self.assertEqual(self.raw.gql.call_args.kwargs['since'], '2026-12-18T08:00:00Z')
        self.assertIn('since:$since', self.raw.gql.call_args.args[0])

    def test_done_history_uses_latest_real_change_without_age_limit(self):
        manual = {"status": "Done", "previousStatus": "Todo", "project": {"id": "P_test"},
                  "createdAt": "2020-01-01T00:00:00Z", "actor": {"__typename": "User"}, "wasAutomated": False}
        bot = {**manual, "actor": {"__typename": "Bot"}}
        other = {**bot, "project": {"id": "other"}}
        noop = {**bot, "previousStatus": "Done"}
        automated = {**manual, "wasAutomated": True}
        unknown = {**manual, "actor": None}
        later = {"createdAt": "2020-01-02T00:00:00Z"}
        older = {"createdAt": "2019-12-31T00:00:00Z"}
        cases = (
            ("old human Done", [manual, other, noop], [older], "human-done"),
            ("latest is bot", [manual, bot], [], "automation-done"),
            ("automation with User actor", [automated], [], "automation-done"),
            ("reopened after Done", [manual], [later], "reopened-after-human-done"),
            ("same-second reopen", [manual], [{"createdAt": manual["createdAt"]}], "status-history-unavailable"),
            ("unknown actor", [unknown], [], "status-actor-unknown"),
            ("no relevant events", [other], [], "status-history-unavailable"),
            ("malformed timestamp", [{**bot, "createdAt": "fixture private body"}], [], "status-history-unavailable"),
            ("latest status disagrees", [{**bot, "status": "Todo", "previousStatus": "Done"}], [],
             "status-history-unavailable"),
        )
        for label, events, reopens, reason in cases:
            with self.subTest(label=label):
                self.raw.gql.return_value = {"nodes": [{"id": "itemA", "content": {
                    "history": {"nodes": events}, "reopens": {"nodes": reopens},
                }}]}
                self.assertEqual(self.api.done_status_history(["itemA"]), {"itemA": reason})
        query = self.raw.gql.call_args.args[0]
        self.assertIn("PROJECT_V2_ITEM_STATUS_CHANGED_EVENT", query)
        self.assertIn("REOPENED_EVENT", query)
        self.assertNotIn("since", query)

    def test_status_history_reads_past_events_on_another_project(self):
        bot = {"status": "Done", "previousStatus": "Todo", "project": {"id": "P_test"},
               "createdAt": "2020-01-01T00:00:00Z", "actor": {"__typename": "Bot"}, "wasAutomated": False}
        first = {"nodes": [{**bot, "project": {"id": "other"}}],
                 "pageInfo": {"hasPreviousPage": True, "startCursor": "older"}}
        older = {"nodes": [bot], "pageInfo": {"hasPreviousPage": False}}
        self.raw.gql.side_effect = [{"nodes": [{"id": "itemA", "content": {"history": history}}]}
                                    for history in (first, older)]
        self.assertEqual(self.api.done_status_history(["itemA"]), {"itemA": "automation-done"})
        self.assertEqual(self.raw.gql.call_args.kwargs, {"ids": ["itemA"], "before": "older"})

    def test_unreadable_done_history_holds_each_item(self):
        for error in (s.Failure("Fixture private response"), IncompleteRead(b"Fixture private response")):
            with self.subTest(error=type(error).__name__):
                self.raw.gql.side_effect = error
                self.assertEqual(self.api.done_status_history(["itemA", "itemB"]), {
                    "itemA": "status-history-unavailable", "itemB": "status-history-unavailable",
                })

    def test_recheck_requires_current_done_and_a_confirmed_late_closure_on_the_same_item(self):
        since = datetime(2026, 1, 1, tzinfo=timezone.utc)
        url = s.DEST + '10'
        item = {'id': 'itemA', 'status': {'name': 'Done'}, 'project': {'id': 'P_test'},
                'content': {'url': url, 'state': 'CLOSED', 'closedAt': '2026-01-01T00:00:01Z'}}
        variants = (
            (item, {url}),
            ({**item, 'content': {**item['content'], 'state': 'OPEN'}}, set()),
            ({**item, 'content': {**item['content'], 'closedAt': '2026-01-01T00:00:00Z'}}, set()),
            ({**item, 'content': {**item['content'], 'closedAt': None}}, set()),
            ({**item, 'content': {**item['content'], 'url': s.DEST + '11'}}, set()),
            ({**item, 'status': {'name': 'In progress'}}, set()),
            ({**item, 'project': {'id': 'other'}}, set()),
            ({**item, 'id': 'other'}, set()),
            (None, set()),
        )
        for node, expected in variants:
            with self.subTest(node=node):
                self.raw.gql.reset_mock()
                self.raw.gql.return_value = {'nodes': [node]}
                self.assertEqual(self.api.recheck_closed_statuses({'itemA': url}, since), expected)
                self.assertEqual(self.raw.gql.call_count, 1)
                self.assertEqual(self.raw.gql.call_args.kwargs, {'ids': ['itemA']})
                self.assertTrue(self.raw.gql.call_args.args[0].startswith('query('))

    def test_unavailable_recheck_does_not_confirm_any_closure(self):
        self.raw.gql.side_effect = s.Failure('Fixture private response')
        self.assertEqual(self.api.recheck_closed_statuses({'itemA': s.DEST + '10'},
                                                         datetime(2026, 1, 1, tzinfo=timezone.utc)), set())
        self.assertEqual(self.raw.gql.call_count, 1)

    def test_late_human_done_aborts_before_lower_status_mutation(self):
        self.raw.gql.return_value = {'nodes': [{'id': 'itemA', 'status': {'name': 'Done'},
                                               'content': {'number': 10, 'url': s.DEST + '10', 'state': 'OPEN'}}]}
        with patch.object(self.api, 'done_status_history', return_value={'itemA': 'human-done'}) as histories, \
                self.assertRaises(s.Failure):
            self.api.write_project([('itemA', 'Status', 'In progress')], {}, status_urls={'itemA': s.DEST + '10'})
        histories.assert_called_once_with(['itemA'])
        self.assertEqual(self.raw.gql.call_count, 1)
        self.assertIn('fieldValueByName', self.raw.gql.call_args.args[0])

    def test_moved_or_reopened_issue_blocks_stale_status_mutation(self):
        for target, url, state in (('In progress', s.DEST + '11', 'OPEN'),
                                   ('In progress', s.DEST + '10', 'CLOSED'),
                                   ('Done', s.DEST + '10', 'OPEN')):
            with self.subTest(target=target, url=url, state=state):
                self.raw.gql.reset_mock()
                self.raw.gql.return_value = {'nodes': [{'id': 'itemA', 'status': {'name': 'Todo'},
                                                       'content': {'number': 10, 'url': url, 'state': state}}]}
                with patch.object(self.api, 'recent_status_edits', return_value=set()), self.assertRaises(s.Failure):
                    self.api.write_project([('itemA', 'Status', target)], {}, status_urls={'itemA': s.DEST + '10'})
                self.assertEqual(self.raw.gql.call_count, 1)

    def test_late_human_edit_aborts_before_done_mutation(self):
        with patch.object(self.api, 'recent_status_edits', return_value={'itemA'}), self.assertRaises(s.Failure):
            self.api.write_project([('itemA', 'Status', 'Done')], {})
        self.raw.gql.assert_not_called()

    def test_assignees_are_replaced_by_empty_list_and_verified(self):
        self.api.issue_token = "test-issue-token"
        with patch.object(s, "request", return_value={"assignees": []}) as request:
            self.api.set_assignees(17, [])
        self.assertEqual(request.call_args.args[3], {"assignees": []})
        self.assertEqual(request.call_args.kwargs, {"method": "PATCH"})
        with patch.object(s, "request", return_value={"assignees": []}):
            with self.assertRaisesRegex(s.Failure, "did not apply"):
                self.api.set_assignees(17, ["test-dev"])

    def test_approval_author_uses_app_slug_without_user_endpoint_and_requires_issue_token(self):
        with patch.dict(os.environ, {"SYNC_APP_SLUG": "mobe-feedback-sync"}, clear=True), \
                patch.object(s, "request") as request:
            with self.assertRaisesRegex(s.Failure, "PUBLIC_ISSUE_TOKEN"):
                transport.PhaseCloud(self.raw).approval_author()
            request.assert_not_called()

        for slug in ("mobe-feedback-sync", "mobe-feedback-sync[bot]"):
            with self.subTest(slug=slug), \
                    patch.dict(os.environ, {"PUBLIC_ISSUE_TOKEN": "ghs_app", "SYNC_APP_SLUG": slug}, clear=True), \
                    patch.object(s, "request") as request:
                self.assertEqual(transport.PhaseCloud(self.raw).approval_author(), "mobe-feedback-sync[bot]")
                request.assert_not_called()

        with patch.dict(os.environ, {"PUBLIC_ISSUE_TOKEN": "ghp_pat"}, clear=True), \
                patch.object(s, "request", return_value={"login": "pat-user"}) as request:
            self.assertEqual(transport.PhaseCloud(self.raw).approval_author(), "pat-user")
            request.assert_called_once_with("GitHub approval author", transport.GITHUB + "user", "ghp_pat")

    def test_progress_guard_refuses_to_use_the_feedback_table(self):
        self.raw.feishu.return_value = {"tables": [{"name": "开发进度", "id": "tblInput"}]}
        with self.assertRaisesRegex(s.Failure, "input table"):
            self.api.progress_table()

    def test_preprovisioned_table_validates_field_ids_system_timestamp_and_groupable_status(self):
        fields = transport.progress_schema()
        lookup = {field["name"]: field for field in fields}
        self.assertEqual(fields[0]["name"], "标题")
        self.assertEqual(lookup["最后更新时间"]["type"], "updated_at")
        self.assertEqual(lookup["链接"]["style"], {"type": "url"})
        self.assertEqual(lookup["开发状态"]["options"], [{"name": x} for x in p.DEV.values()])
        ids = {field["name"]: f"fld{i}" for i, field in enumerate(fields)}
        self.raw.feishu.return_value = {"fields": [{**field, "id": ids[field["name"]]} for field in fields]}
        self.assertEqual(self.api.validate_progress_schema("tblDev"), ids)
        self.assertEqual(len(self.raw.feishu.call_args.args), 1)

    def test_feedback_write_retries_readback_without_repeating_the_write(self):
        with patch.object(self.api, "_publication_row", side_effect=[{}, {s.NUM: 1234}]), patch.object(transport.time, "sleep"):
            self.assertEqual(self.api._save_publication("recTest", {s.NUM: 1234}), {s.NUM: 1234})
        self.raw.save_all.assert_called_once_with({"recTest": {s.NUM: 1234}})

    def test_empty_progress_page_may_omit_column_headers(self):
        self.assertEqual(transport._record_page({"fields": [], "record_id_list": [], "data": []},
                                                 p.PROGRESS_FIELDS), [])
