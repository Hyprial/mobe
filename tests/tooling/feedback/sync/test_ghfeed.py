import os
import unittest
from unittest.mock import Mock, patch

from scripts.feedback import sync as s


def issue(number, one_id, state="OPEN", reason=None, labels=(), comments=0):
    return {
        "number": number,
        "id": one_id,
        "state": state,
        "stateReason": reason,
        "title": "issue " + str(number),
        "html_url": s.DEST + str(number),
        "node_id": "I_" + str(number),
        "labels": [{"name": one} for one in labels],
        "comments": comments,
    }


class Plan(unittest.TestCase):
    def setUp(self):
        self.issues = [issue(9, 100), issue(10, 200), issue(11, 300)]

    def test_blank_table(self):
        todo = s.plan_creations([], self.issues, {})
        self.assertEqual([one["number"] for one in todo], [9, 10, 11])

    def test_dedupe_by_id_and_url(self):
        records = [
            ("recA", {s.NUM: 200, s.URL: s.DEST + "10"}),
            ("recB", {s.NUM: 999, s.URL: s.DEST + "11"}),
        ]
        todo = s.plan_creations(records, self.issues, {})
        self.assertEqual([one["number"] for one in todo], [9])

    def test_dedupe_by_history(self):
        plan = {"FB-a": [17, 555, 9, 100]}
        todo = s.plan_creations([], self.issues, plan)
        self.assertEqual([one["number"] for one in todo], [10, 11])
        ids, _ = s.linked_ids([], plan)
        self.assertEqual(ids, {555, 100})

    def test_no_pm_fields_in_new_record(self):
        fields = s.issue_record(self.issues[0], "item", False)
        self.assertEqual(
            fields[s.KEY], s.GH_PREFIX + "9"
        )
        for name in s.PM_FIELDS + [s.ERROR, "联系方式（飞书或邮箱）", "截图或录屏"]:
            self.assertNotIn(name, fields)
        self.assertEqual(fields[s.GH_STATE], "打开")
        self.assertEqual(fields[s.STATUS], ["已加入看板"])

    def test_closed_states(self):
        closed = issue(9, 100, "CLOSED", "COMPLETED")
        self.assertEqual(
            s.issue_record(closed, "item", False)[s.GH_STATE], "已关闭（完成）"
        )
        planned = issue(9, 100, "CLOSED", "NOT_PLANNED")
        self.assertEqual(
            s.issue_record(planned, "item", False)[s.GH_STATE],
            "已关闭（不计划处理）",
        )
        other = issue(9, 100, "CLOSED", "DUPLICATE")
        self.assertEqual(
            s.issue_record(other, "item", False)[s.GH_STATE], "已关闭（重复）"
        )

    def test_labels_map_and_validate(self):
        labelled = issue(9, 100, labels=("bug", "P1", "gui-rework"))
        fields = s.issue_record(labelled, "item", False)
        self.assertEqual(fields["问题类别"], ["故障"])
        self.assertNotIn("优先级", fields)
        weird = issue(9, 100, labels=("wontfix", "P9"))
        fields = s.issue_record(weird, "item", False)
        self.assertNotIn("问题类别", fields)
        self.assertNotIn("优先级", fields)

    def test_comments_optional(self):
        with_comments = issue(9, 100, comments=3)
        fields = s.issue_record(with_comments, "item", True, "alice: hi")
        self.assertEqual(fields[s.COMMENTS], 3)
        self.assertEqual(fields[s.LATEST], "alice: hi")
        fields = s.issue_record(with_comments, "item", False)
        self.assertNotIn(s.COMMENTS, fields)
        self.assertNotIn(s.LATEST, fields)

    def test_uses_board_when_present(self):
        api = Mock()
        board = {s.DEST + "9": "existing"}
        api.create_all.return_value = ["recA"]
        api.records.return_value = [
            ("recA", s.issue_record(self.issues[0], "existing", False))
        ]
        api.gql.return_value = {
            "nodes": [
                {
                    "id": "existing",
                    "project": {"id": "P"},
                    "content": {"url": s.DEST + "9"},
                }
            ]
        }
        api.board = "P"
        s.create_missing(api, [self.issues[0]], board, False, False)
        api.add.assert_not_called()
        api.create_all.assert_called_once()
        payload = api.create_all.call_args[0][0]
        self.assertEqual(payload[0][s.ITEM], "existing")

    def test_adds_when_absent_and_checks_off_board(self):
        api = Mock()
        api.add.return_value = "new-item"
        api.create_all.return_value = ["recNew"]
        api.records.return_value = [("recNew", s.issue_record(self.issues[0], "new-item", False))]
        api.gql.return_value = {
            "nodes": [
                {"id": "new-item", "project": {"id": "P"}, "content": {"url": s.DEST + "9"}}
            ]
        }
        api.board = "P"
        s.create_missing(api, [self.issues[0]], {}, False, False)
        api.add.assert_called_once_with(self.issues[0])
        api.create_all.assert_called_once()
        api.save_all.assert_not_called()

    def test_check_writes_nothing(self):
        api = Mock()
        s.create_missing(api, self.issues, {}, False, True)
        api.add.assert_not_called()
        api.create_all.assert_not_called()


class Updates(unittest.TestCase):
    def setUp(self):
        self.issues = [issue(9, 100, comments=2)]
        self.row = {
            s.PUBLIC[0]: "issue 9",
            s.KEY: s.GH_PREFIX + "9",
            s.URL: s.DEST + "9",
            s.NUM: 100,
            s.ITEM: "item",
            s.STATUS: ["已加入看板"],
            s.GH_STATE: "打开",
            s.COMMENTS: 2,
            s.LATEST: "bob: old",
        }

    def test_title_refresh_gh_only(self):
        changed = dict(self.issues[0], title="renamed")
        changes = s.title_updates([("recA", self.row)], [changed], {})
        self.assertEqual(changes["recA"][s.PUBLIC[0]], "renamed")
        fb = {**self.row, s.KEY: "FB-abc"}
        self.assertFalse(s.title_updates([("recA", fb)], [changed], {}))

    def test_no_pm_field_writes(self):
        changed = dict(self.issues[0], title="renamed", comments=5)
        api = Mock()
        api.latest_comment.return_value = "bob: new"
        records = [
            ("recA", {**self.row, "处理状态": ["已验证通过"], "负责人": ["陈瑞华"], "解决版本": ["0.5.6.2"]})
        ]
        changes = s.title_updates(records, [changed], {})
        s.comment_updates(api, records, [changed], True, False, changes)
        merged = changes["recA"]
        for name in s.PM_FIELDS:
            self.assertNotIn(name, merged)
        self.assertEqual(merged[s.PUBLIC[0]], "renamed")
        self.assertEqual(merged[s.COMMENTS], 5)
        self.assertEqual(merged[s.LATEST], "bob: new")

    def test_comment_count_gate_and_check_mode(self):
        api = Mock()
        same = s.comment_updates(api, [("recA", self.row)], self.issues, True, False, {})
        self.assertIsNone(same)
        api.latest_comment.assert_not_called()
        grown = [dict(self.issues[0], comments=3)]
        s.comment_updates(api, [("recA", self.row)], grown, True, True, {})
        api.latest_comment.assert_not_called()
        s.comment_updates(api, [("recA", self.row)], grown, True, False, {})
        api.latest_comment.assert_called_once_with(9)

    def test_comment_requires_board_status(self):
        api = Mock()
        pending = {**self.row, s.STATUS: ["需人工检查"], s.ITEM: None}
        grown = [dict(self.issues[0], comments=3)]
        before = {}
        s.comment_updates(api, [("recA", pending)], grown, True, False, before)
        self.assertFalse(before)
        api.latest_comment.assert_not_called()

    def test_pm_guard(self):
        planned = {"recA": {s.GH_STATE: "打开", s.COMMENTS: 2}}
        s.assert_no_pm_fields(planned)
        for name in s.PM_FIELDS:
            with self.assertRaises(s.Failure):
                s.assert_no_pm_fields({"recA": {name: ["x"]}})

    def test_state_value_shared(self):
        for state, reason, value in [
            ("OPEN", None, "打开"),
            ("OPEN", "REOPENED", "已重新打开"),
            ("CLOSED", "COMPLETED", "已关闭（完成）"),
            ("CLOSED", "NOT_PLANNED", "已关闭（不计划处理）"),
            ("CLOSED", None, "已关闭"),
        ]:
            self.assertEqual(s.state_value(state, reason), value)
        self.assertIsNone(s.state_value("WEIRD", None))

class Dispatch(unittest.TestCase):
    def setUp(self):
        self.issue = issue(9, 100, comments=0)
        self.row = {
            s.PUBLIC[0]: "issue 9",
            s.KEY: s.GH_PREFIX + "9",
            s.URL: s.DEST + "9",
            s.NUM: 100,
            s.ITEM: "item",
            s.STATUS: ["已加入看板"],
            s.GH_STATE: "打开",
        }
        self.api = Mock()
        self.api.board = "P"
        self.api.comment_fields.return_value = []
        self.api.board_items.return_value = {s.DEST + "9": "item"}
        self.api.request_json.return_value = self.issue
        self.api.redirect_location.return_value = None
        import os

        os.environ["DISPATCH_NUMBER"] = "9"
        os.environ["DISPATCH_EVENT"] = "edited"
        self.addCleanup(os.environ.pop, "DISPATCH_NUMBER", None)
        self.addCleanup(os.environ.pop, "DISPATCH_EVENT", None)

    def reads(self, *states):
        self.api.records.side_effect = [list(x) for x in states]

    def test_deleted_marks_state_only(self):
        self.api.request_json.side_effect = s.Failure("GitHub issue HTTP 410")
        post = {**self.row, s.GH_STATE: "已删除"}
        self.reads([("recA", self.row)], [("recA", post)])
        s.dispatch(self.api)
        self.api.save_all.assert_called_once()
        batch = self.api.save_all.call_args[0][0]
        self.assertEqual(batch, {"recA": {s.GH_STATE: "已删除"}})
        self.api.create_all.assert_not_called()

    def test_upsert_existing_updates_state_when_comment_field_read_fails(self):
        self.api.comment_fields.return_value = None
        closed = dict(self.issue, state="CLOSED", stateReason="COMPLETED")
        self.api.request_json.return_value = closed
        post = {**self.row, s.GH_STATE: "已关闭（完成）"}
        self.reads([("recA", self.row)], [("recA", self.row)], [("recA", post)])
        s.dispatch(self.api)
        self.api.create_all.assert_not_called()
        batch = self.api.save_all.call_args[0][0]
        self.assertEqual(batch["recA"][s.GH_STATE], "已关闭（完成）")

    def test_new_issue_creates_record(self):
        os.environ["DISPATCH_NUMBER"] = "42"
        self.addCleanup(os.environ.__setitem__, "DISPATCH_NUMBER", "9")
        fresh = issue(42, 900)
        self.api.request_json.return_value = fresh
        self.api.add.return_value = "item-42"
        self.api.create_all.return_value = ["recB"]
        self.api.gql.return_value = {
            "nodes": [
                {
                    "id": "item-42",
                    "project": {"id": "P"},
                    "content": {"url": s.DEST + "42"},
                }
            ]
        }
        new_row = s.issue_record(fresh, "item-42", False)
        self.reads(
            [("recA", self.row)],
            [("recA", self.row), ("recB", new_row)],
            [("recA", self.row), ("recB", new_row)],
        )
        s.dispatch(self.api)
        added = self.api.add.call_args[0][0]
        self.assertEqual(added["number"], 42)
        self.api.create_all.assert_called_once()
        payload = self.api.create_all.call_args[0][0]
        self.assertEqual(payload[0][s.KEY], s.GH_PREFIX + "42")
        for name in s.PM_FIELDS:
            self.assertNotIn(name, payload[0])

    def test_never_touches_pm_fields(self):
        drifted = dict(self.issue, state="CLOSED", stateReason="NOT_PLANNED")
        self.api.request_json.return_value = drifted
        row = {
            **self.row,
            "处理状态": ["已验证通过"],
            "负责人": ["陈瑞华"],
            "解决版本": ["0.5.6.2"],
        }
        post = {
            **row,
            s.GH_STATE: "已关闭（不计划处理）",
        }
        self.reads([("recA", row)], [("recA", row)], [("recA", post)])
        s.dispatch(self.api)
        batch = self.api.save_all.call_args[0][0]
        for name in s.PM_FIELDS:
            self.assertNotIn(name, batch["recA"])
        self.assertEqual(batch["recA"][s.GH_STATE], "已关闭（不计划处理）")

    def test_transfer_updates_link(self):
        moved = dict(issue(9, 100), html_url="https://github.com/other/repo/issues/9")
        self.api.request_json.side_effect = [
            s.Failure("GitHub issue HTTP 301"),
            moved,
        ]
        self.api.redirect_location.return_value = (
            "https://api.github.com/repositories/1/issues/9"
        )
        post = {**self.row, s.URL: "https://github.com/other/repo/issues/9"}
        self.reads([("recA", self.row)], [("recA", self.row)], [("recA", post)])
        s.dispatch(self.api)
        batch = self.api.save_all.call_args[0][0]
        self.assertEqual(batch["recA"][s.URL], "https://github.com/other/repo/issues/9")


class Credentials(unittest.TestCase):
    def test_dedicated_application_credentials(self):
        env = {"FEISHU_SYNC_APP_ID": " cli_fixture ", "FEISHU_SYNC_APP_SECRET": "fixture-value"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(s.feishu_credentials(), ("cli_fixture", "fixture-value"))

    def test_missing_either_dedicated_value_fails_closed(self):
        for env in ({}, {"FEISHU_SYNC_APP_ID": "cli_fixture"}, {"FEISHU_SYNC_APP_SECRET": "fixture-value"}):
            with patch.dict(os.environ, env, clear=True), self.assertRaises(s.Failure):
                s.feishu_credentials()


class ReconcileDeleted(unittest.TestCase):
    @staticmethod
    def stale():
        return {
            s.PUBLIC[0]: "old",
            s.KEY: s.GH_PREFIX + "7",
            s.URL: s.DEST + "7",
            s.NUM: 700,
            s.ITEM: "item",
            s.STATUS: ["已加入看板"],
            s.GH_STATE: "打开",
        }

    def api_for(self, records, issues, truncated=False):
        api = Mock()
        api.board = "P"
        api.comment_fields.return_value = []
        api.records.side_effect = [list(one) for one in records]
        api.mobe_issues.return_value = issues
        api.issues_truncated = truncated
        api.gql.return_value = {"nodes": []}
        api.request_json.side_effect = s.HttpFailure("fixture", 404)
        return api

    def test_reconciliation_preserves_transferred_link(self):
        stale = {**self.stale(), "负责人": "fixture-owner"}
        destination = "https://github.com/example/project/issues/4"
        api = self.api_for([[('recA', stale)]], [])
        api.request_json.side_effect = [s.HttpFailure("fixture", 301), {"id": 700, "html_url": destination}]
        api.redirect_location.return_value = "https://api.github.com/repositories/42/issues/4"
        self.assertEqual(s.missing_issue_updates(api, [('recA', stale)], set()), {
            'recA': {s.URL: destination},
        })

    def test_main_marks_vanished_issue(self):
        linked = {
            s.PUBLIC[0]: "issue 9",
            s.KEY: s.GH_PREFIX + "9",
            s.URL: s.DEST + "9",
            s.NUM: 100,
            s.ITEM: "item",
            s.STATUS: ["已加入看板"],
            s.GH_STATE: "打开",
        }
        stale = self.stale()
        pre = [("recA", stale), ("recB", linked)]
        post = [("recA", {**stale, s.GH_STATE: "已删除"}), ("recB", linked)]
        api = self.api_for([pre, pre, post], [issue(9, 100)])
        saved = {}
        api.save_all.side_effect = lambda changes: saved.update(changes)
        with (
            patch.object(s, "Cloud", return_value=api),
            patch("sys.argv", ["sync.py"]),
        ):
            s.main()
        self.assertEqual(saved, {"recA": {s.GH_STATE: "已删除"}})
        for name in s.PM_FIELDS:
            self.assertNotIn(name, saved["recA"])

    def test_check_mode_does_not_write(self):
        api = self.api_for(
            [[("recA", self.stale())]], [issue(9, 100)]
        )
        with (
            patch.object(s, "Cloud", return_value=api),
            patch("sys.argv", ["sync.py", "--check"]),
        ):
            s.main()
        api.save_all.assert_not_called()
        api.create_all.assert_not_called()

    def test_truncated_listing_skips_marking(self):
        api = self.api_for([[("recA", self.stale())]], [], truncated=True)
        with (
            patch.object(s, "Cloud", return_value=api),
            patch("sys.argv", ["sync.py"]),
        ):
            s.main()
        api.save_all.assert_not_called()
