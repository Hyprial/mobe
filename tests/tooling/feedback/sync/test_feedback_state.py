import unittest
from unittest.mock import Mock

from scripts.feedback import sync as s


class State(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.board = "P"
        self.issue = {"url": s.DEST + "9", "state": "OPEN", "stateReason": None}
        self.api.gql.return_value = {
            "nodes": [{"project": {"id": "P"}, "id": "item", "content": self.issue}]
        }
        self.row = {
            s.ITEM: "item",
            s.URL: s.DEST + "9",
            s.NUM: 456,
            s.STATUS: ["已加入看板"],
            "处理状态": ["已解决 待复测"],
        }

    def test_state(self):
        self.assertIn("GitHub 状态", s.FIELDS)
        for state, reason, value in [
            ("OPEN", None, "打开"),
            ("CLOSED", "COMPLETED", "已关闭（完成）"),
            ("CLOSED", "NOT_PLANNED", "已关闭（不计划处理）"),
            ("OPEN", "REOPENED", "已重新打开"),
        ]:
            self.issue.update(state=state, stateReason=reason)
            result = s.read_states(
                self.api, [("recA", self.row), ("recB", self.row)], {}
            )
            self.assertEqual(
                result, {"recA": {"GitHub 状态": value}, "recB": {"GitHub 状态": value}}
            )
            self.row["GitHub 状态"] = value
            self.assertFalse(s.read_states(self.api, [("recA", self.row)], {}))

    def test_mismatch(self):
        self.issue["url"] = s.DEST + "10"
        self.assertFalse(s.read_states(self.api, [("recA", self.row)], {}))
        self.api.save_all.assert_not_called()

    def test_new(self):
        self.assertEqual(
            s.read_states(self.api, [("recC", {})], {"recC": self.row}),
            {"recC": {"GitHub 状态": "打开"}},
        )
