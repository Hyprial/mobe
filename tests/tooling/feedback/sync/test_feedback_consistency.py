import unittest

from scripts.feedback import check_consistency as c
from scripts.feedback import sync as s


def issue(number, one_id, state="OPEN", reason=None, title=None):
    return {
        "number": number,
        "id": one_id,
        "state": state,
        "stateReason": reason,
        "title": title or ("issue " + str(number)),
        "html_url": s.DEST + str(number),
        "updated_at": "2026-12-17T00:00:00Z",
        "labels": [],
        "comments": 0,
    }


def gh_row(number, one_id, title=None, state="打开", item="item", key=None):
    row = {
        s.PUBLIC[0]: title or ("issue " + str(number)),
        s.KEY: key or (s.GH_PREFIX + str(number)),
        s.URL: s.DEST + str(number),
        s.NUM: one_id,
        s.ITEM: item,
        s.STATUS: ["已加入看板"],
        s.GH_STATE: state,
    }
    return {name: value for name, value in row.items() if value is not None}


class Scan(unittest.TestCase):
    def setUp(self):
        self.issues = [
            issue(9, 100),
            issue(10, 200, "CLOSED", "COMPLETED"),
            issue(11, 300, "CLOSED", "NOT_PLANNED"),
        ]
        self.board = {i["html_url"]: "item-" + str(i["number"]) for i in self.issues}

    def test_clean(self):
        records = [
            ("recA", gh_row(9, 100, item="item-9")),
            ("recB", gh_row(10, 200, state="已关闭（完成）", item="item-10")),
            ("recC", gh_row(11, 300, state="已关闭（不计划处理）", item="item-11")),
        ]
        report, _ = c.scan(records, self.issues, self.board, {})
        for name, items in report.items():
            self.assertEqual(items, [], name)

    def test_coverage_multi(self):
        records = [
            ("recA", gh_row(9, 100, item="item-9")),
            ("recB", gh_row(9, 100, item="item-9", key=s.GH_PREFIX + "9b")),
        ]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["1_issues_with_multiple_records"], ["9"])
        self.assertEqual(report["1_issues_without_record"], ["10", "11"])

    def test_dedupe_by_history(self):
        records = [("recA", gh_row(9, 100, item="item-9"))]
        plan = {"FB-a": [17, 555, 9, 100]}
        ids, numbers = s.linked_ids(records, plan)
        self.assertIn(555, ids)
        self.assertIn(100, ids)

    def test_key_mismatch(self):
        records = [("recA", gh_row(9, 999, item="item-9"))]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(len(report["3_key_mismatches"]), 1)
        records = [("recA", {**gh_row(9, 100), s.NUM: None, s.ITEM: "item-9"})]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertTrue(any(one.endswith("missing-id") for one in report["3_key_mismatches"]))

    def test_state_mismatch(self):
        records = [("recA", gh_row(10, 200, state="打开", item="item-10"))]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(len(report["4_state_mismatches"]), 1)
        self.assertIn("已关闭（完成）", report["4_state_mismatches"][0])

    def test_title_only_for_gh(self):
        records = [("recA", gh_row(9, 100, title="different", item="item-9"))]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["5_title_mismatches"], ["9"])
        records = [
            ("recA", gh_row(9, 100, title="different", item="item-9", key="FB-abc"))
        ]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["5_title_mismatches"], [])

    def test_board(self):
        records = [("recA", gh_row(9, 100, item="wrong"))]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["6_board_item_mismatches"], ["9"])
        report, _ = c.scan([], self.issues, {}, {})
        self.assertEqual(report["6_issues_missing_from_board"], ["9", "10", "11"])

    def test_staging_and_awaiting(self):
        staging = {
            s.PUBLIC[0]: "old",
            s.KEY: "FB-abc",
            s.URL: s.LINK + "17",
            s.NUM: 555,
            s.ITEM: "old",
            s.STATUS: ["已加入看板"],
        }
        plan = {"FB-abc": [17, 555, 9, 100]}
        records = [("recA", staging), ("recB", {s.PUBLIC[0]: "t", s.KEY: "FB-b", s.STATUS: ["需人工检查"]})]
        report, _ = c.scan(records, self.issues, self.board, plan)
        self.assertEqual(report["2_links_to_staging_mapped"], ["FB-abc"])
        self.assertEqual(
            report["2_records_without_link_awaiting_review"], ["FB-b"]
        )
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["2_links_to_staging_unmapped"], ["FB-abc"])

    def test_dangling_and_unlinked(self):
        records = [
            ("recA", {s.KEY: "GH-99", s.URL: s.DEST + "99", s.NUM: 999}),
            ("recB", {s.PUBLIC[0]: "t", s.STATUS: ["解决中"]}),
        ]
        report, _ = c.scan(records, self.issues, self.board, {})
        self.assertEqual(report["2_dangling_links"], ["GH-99"])
        self.assertEqual(report["2_records_without_link_other"], ["recB"])

    def test_duplicate_keys(self):
        records = [("recA", gh_row(9, 100)), ("recB", gh_row(9, 100))]
        _, keys = c.scan(records, self.issues, self.board, {})
        report = c.build(records, self.issues, self.board, {})
        self.assertEqual(report["lists"]["7_duplicate_keys"], [s.GH_PREFIX + "9"])
        self.assertEqual(report["prefix_counts"]["GH-"], 1)


class Gate(unittest.TestCase):
    def test_regression(self):
        now = {"counts": {"issues_total": 3, "records_total": 1, "3_key_mismatches": 1}}
        baseline = {"counts": {"issues_total": 3, "records_total": 1, "3_key_mismatches": 0}}
        self.assertEqual(c.regressions(now, baseline), ["3_key_mismatches: 1 > 0"])
        better = {"counts": {"issues_total": 3, "records_total": 1, "3_key_mismatches": 0}}
        self.assertFalse(c.regressions(better, baseline))

    def test_awaiting_growth_not_regression(self):
        now = {
            "counts": {
                "issues_total": 3,
                "records_total": 5,
                "2_records_without_link_awaiting_review": 9,
            }
        }
        baseline = {
            "counts": {
                "issues_total": 3,
                "records_total": 1,
                "2_records_without_link_awaiting_review": 4,
            }
        }
        self.assertFalse(c.regressions(now, baseline))
