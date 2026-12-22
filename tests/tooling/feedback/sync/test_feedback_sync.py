import unittest

from scripts.feedback import sync as s


class Fake:
    def __init__(self):
        self.row = dict(
            zip(
                s.PUBLIC,
                [
                    "打不开客户端",
                    ["下载与安装"],
                    "打开后白屏",
                    "进入主页",
                    ["macOS"],
                    "0561",
                    None,
                ],
            )
        )
        self.row.update(
            {"联系方式（飞书或邮箱）": ("private" + chr(64) + "example.invalid"), "截图或录屏": "priv.mov"}
        )
        self.issues = []
        self.adds = []
        self.down = False
        self.lost = False
        self.comment_fields = lambda: []
        self.mobe_issues = lambda: []
        self.board_items = lambda: {}


class Test(unittest.TestCase):
    def setUp(self):
        self.api = Fake()

    def test_matrix(self):
        page = {
            "fields": s.FIELDS,
            "data": [[None] * len(s.FIELDS)],
            "record_id_list": ["recA"],
        }
        self.assertEqual(next(iter(s.rows(page)))[0], "recA")
        with self.assertRaises(s.Failure):
            list(s.rows(dict(page, fields=["missing"])))

    def test_record_duplicate(self):
        page = {
            "fields": s.FIELDS,
            "data": [[None] * len(s.FIELDS)] * 2,
            "record_id_list": ["recA", "recA"],
        }
        with self.assertRaises(s.Failure):
            list(s.rows(page))

    def test_record_link_cell(self):
        self.assertEqual(
            s.cell({"link": s.LINK + "6", "text": "Issue 6"}), s.LINK + "6"
        )

    def test_page_overlap(self):
        from unittest.mock import patch

        self.api.records = lambda: [
            ("recTest01", self.api.row.copy()),
            ("recTest01", {**self.api.row, s.PUBLIC[0]: "changed"}),
        ]
        with (
            patch.object(s, "Cloud", return_value=self.api),
            self.assertRaises(s.Failure),
        ):
            s.main()
        self.assertFalse(self.api.issues)
        self.assertNotIn(s.STATUS, self.api.row)


class TestAccess(unittest.TestCase):
    def test_independent_check(self):
        from unittest.mock import patch

        fake = Fake()
        with (
            patch.object(s, "Cloud", return_value=fake),
            patch.object(fake, "records", create=True, return_value=[]) as read,
            patch.object(
                fake, "check_board", create=True, side_effect=s.Failure("missing")
            ),
            patch("sys.argv", ["sync.py", "--check"]),
        ):
            with self.assertRaises(s.Failure):
                s.main()
            read.assert_called_once()

    def test_diagnostic(self):
        import io
        from unittest.mock import patch

        error = s.HTTPError(
            "test", 400, "error", {}, io.BytesIO(b'{"code":99991672,"msg":"secret"}')
        )
        with patch.object(s, "build_opener") as op:
            op.return_value.open.side_effect = error
            with self.assertRaises(s.HttpFailure) as raised:
                s.request("Feishu get_node", "https://example.invalid/")
            self.assertEqual((raised.exception.status, raised.exception.code), (400, 99991672))
            self.assertNotIn("secret", str(raised.exception))

    def test_scope_only(self):
        import io
        from unittest.mock import patch

        error = s.HTTPError(
            "test",
            400,
            "error",
            {},
            io.BytesIO(
                b'{"code":99991672,"error":{"permission_violations":[{"subject":"wiki:node:read"},{"subject":"private"}]},"msg":"secret"}'
            ),
        )
        with patch.object(s, "build_opener") as op:
            op.return_value.open.side_effect = error
            with self.assertRaises(s.HttpFailure) as raised:
                s.request("Feishu get_node", "https://example.invalid/")
            self.assertEqual(raised.exception.code, 99991672)
            self.assertNotIn("wiki:node:read", str(raised.exception))
            self.assertNotIn("private", str(raised.exception))

    def test_project_preflight_rejects_another_repository(self):
        from unittest.mock import patch

        api = s.Cloud.__new__(s.Cloud)
        api.check = False
        result = {"organization": {"projectV2": {"id": "fixture", "viewerCanUpdate": True}},
                  "repository": {"databaseId": 1}}
        with patch.object(api, "gql", return_value=result) as gql:
            with self.assertRaisesRegex(s.Failure, r"^GITHUB_REPOSITORY_ACCESS_MISSING$"):
                api.check_board()
            self.assertFalse(hasattr(api, "board"))
            result["repository"] = {"databaseId": s.REPOSITORY_ID}
            api.check_board()
        self.assertEqual(api.board, "fixture")
        self.assertIn("{databaseId}", gql.call_args.args[0])

    def test_board_diagnostic(self):
        from unittest.mock import patch

        api = s.Cloud.__new__(s.Cloud)
        api.project_token = "test"
        with (
            patch.object(
                s,
                "request",
                return_value={
                    "errors": [
                        {
                            "type": "FORBIDDEN",
                            "path": ["organization", "projectV2"],
                            "message": "secret",
                        }
                    ]
                },
            ),
            self.assertRaisesRegex(s.Failure, r"^GITHUB_GRAPHQL_ERROR$"),
        ):
            api.check_board()
