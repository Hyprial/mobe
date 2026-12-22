import unittest
from unittest.mock import Mock

from scripts.feedback import sync as s


class Route(unittest.TestCase):
    def setUp(self):
        self.key = "FB-0561-01"
        self.old = {
            s.KEY: self.key,
            s.URL: s.LINK + "1",
            s.NUM: 35,
            s.ITEM: "old",
            s.STATUS: ["已加入看板"],
        }
        self.api = Mock()
        self.api.add.return_value = "new"
        self.api.target.return_value = {
            "id": 456,
            "number": 12,
            "html_url": "https://github.com/Hyprial/mobe/issues/12",
            "node_id": "I_new",
        }
        self.plan = {self.key: [1, 35, 12, 456]}

    def run_route(self):
        return s.route(self.api, [("recA", self.old)], self.plan, False)

    def test_legacy(self):
        self.assertTrue(hasattr(s, "route"), "reviewed mapping required")
        result = self.run_route()
        self.assertEqual(result["recA"][s.NUM], 456)
        self.assertEqual(result["recA"][s.ITEM], "new")
        self.assertEqual(set(result["recA"]), {s.URL, s.NUM, s.ITEM, s.STATUS, s.ERROR})
        self.old.update(result["recA"])
        self.assertFalse(self.run_route())
        self.api.add.assert_called_once()

    def test_guard(self):
        for f, v in [(s.URL, s.LINK + "2"), (s.NUM, 99)]:
            with self.subTest(f=f), self.assertRaises(s.Failure):
                s.route(self.api, [("recA", {**self.old, f: v})], self.plan, False)
        self.api.add.assert_not_called()

    def test_target(self):
        for f, v in [("id", 1), ("pull_request", {}), ("html_url", s.LINK + "12")]:
            with self.subTest(f=f), self.assertRaises(s.Failure):
                self.api.target.return_value[f] = v
                self.run_route()
        self.api.add.assert_not_called()

    def test_pending(self):
        changes = s.route(self.api, [("recA", {s.PUBLIC[0]: "private"})], {}, False)
        self.assertEqual(changes["recA"][s.STATUS], ["需人工检查"])
        self.assertNotIn("private", str(changes))
        self.api.create.assert_not_called()
        row = changes["recA"]
        m = {row[s.KEY]: [0, 0, 12, 456]}
        self.assertEqual(
            s.route(self.api, [("recA", row)], m, False)["recA"][s.NUM], 456
        )

    def test_check(self):
        s.route(self.api, [("recA", self.old)], self.plan, True)
        self.api.add.assert_not_called()

    def test_duplicate(self):
        with self.assertRaises(s.Failure):
            s.route(
                self.api, [("recA", self.old), ("recB", self.old)], self.plan, False
            )


class Publish(unittest.TestCase):
    def test_publish(self):
        from scripts.feedback import approve

        for text in [
            "https://private",
            "mobe://join",
            ("fixture" + chr(64) + "example.invalid"),
            "13812345678",
            "/Users/demo",
            "sk-1234",
        ]:
            with self.assertRaises(ValueError):
                approve.payload("FB-0561-01", "title", text)
        self.assertNotIn(
            "FB-0561", str(approve.payload("FB-0561-01", "title", "tested"))
        )

    def test_retry(self):
        import tempfile
        from unittest.mock import patch

        from scripts.feedback import approve

        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(approve, "gh", side_effect=RuntimeError) as gh,
        ):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    approve.publish("FB-0561-01", "title", "tested", d)
            gh.assert_called_once()


class Preflight(unittest.TestCase):
    def test_missing_or_linked(self):
        for records in [[], [("recA", {s.KEY: "FB-a", s.URL: "old"})]]:
            self.assertTrue(hasattr(s, "validate_pending"))
            with self.assertRaises(s.Failure):
                s.validate_pending(records, "FB-a")

    def test_valid(self):
        row = s.route(Mock(), [("recA", {s.PUBLIC[0]: "internal"})], {}, False)["recA"]
        s.validate_pending([("recA", row)], row[s.KEY])


class LinkFormat(unittest.TestCase):
    def test_markdown(self):
        url = s.LINK + "1"
        self.assertEqual(s.cell("[" + url + "](" + url + ")"), url)
        self.assertEqual(s.cell("[Issue 1](" + url + ")"), url)
        self.assertNotEqual(s.cell("[" + url + "](https://example.com)"), url)
        self.assertNotEqual(s.cell("[a](" + url + ") [b](" + url + ")"), url)


class Readback(unittest.TestCase):
    def test_lag(self):
        api = Mock()
        api.records.side_effect = [[("recA", {s.NUM: "12"})], [("recA", {s.NUM: "35"})]]
        self.assertTrue(hasattr(s, "verify_batch"))
        s.verify_batch(api, {"recA": {s.NUM: 35}}, wait=Mock())
        self.assertEqual(api.records.call_count, 2)
        api.save_all.assert_not_called()

    def test_stale(self):
        api = Mock()
        api.records.return_value = []
        with self.assertRaises(s.Failure):
            s.verify_batch(api, {"recA": {s.NUM: 35}}, wait=Mock())
        api.save_all.assert_not_called()

    def test_board_mismatch(self):
        api = Mock()
        api.board = "P"
        item = {"id": "I", "project": {"id": "P"}, "content": {"url": s.DEST + "1"}}
        api.gql.return_value = {"nodes": [item]}
        self.assertTrue(hasattr(s, "verify_board"))
        s.verify_board(api, {"I": s.DEST + "1"})
        with self.assertRaises(s.Failure):
            s.verify_board(api, {"I": s.DEST + "2"})
