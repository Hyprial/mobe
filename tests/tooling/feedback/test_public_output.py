import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts.feedback import check_consistency, phase3, phase3_runner, sync
from scripts.feedback.phase3_cloud import PhaseCloud


PRIVATE = "fixture feedback text [recFixturePrivate]"


class PublicOutput(unittest.TestCase):
    def test_phase3_report_uses_counts(self):
        output = io.StringIO()
        with redirect_stdout(output):
            phase3.report({"progress.updates": 1}, {}, [PRIVATE], [], True,
                          {"flagged_records": {PRIVATE: "risk_check"}, "risk_flags_written": 1})
        self.assertNotIn(PRIVATE, output.getvalue())
        self.assertIn("progress.updates", output.getvalue())

    def test_consistency_summary_uses_counts(self):
        summary = check_consistency.summary({
            "counts": {"issues_total": 1, "records_total": 1, "7_duplicate_keys": 1},
            "prefix_counts": {}, "lists": {"7_duplicate_keys": [PRIVATE]},
        })
        self.assertNotIn(PRIVATE, summary)
        self.assertIn("7_duplicate_keys: 1", summary)

    def test_comment_field_status_in_step_summary(self):
        fields = [{"field_name": name} for name in sync.OPTIONAL]
        cases = (
            ({"items": fields}, None, "configured", True),
            ({"items": []}, None, "not configured", False),
            ({"fields": fields[:1]}, None, "not configured", False),
            ({"items": fields[:1], "has_more": True}, None, "read failed", False),
            ({"items": PRIVATE}, None, "read failed", False),
            (None, sync.Failure(PRIVATE), "read failed", False),
        )
        for case, (response, error, status, comments) in enumerate(cases):
            with self.subTest(case=case), TemporaryDirectory() as folder:
                summary = Path(folder) / "summary.md"
                summary.write_text("Existing summary\n", encoding="utf-8")
                api = sync.Cloud.__new__(sync.Cloud)
                api.path, api.board = "fixture/records", "fixture-board"
                stdout, stderr = io.StringIO(), io.StringIO()
                with (patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}),
                      patch.object(api, "feishu", return_value=response, side_effect=error),
                      patch.object(api, "records", return_value=[]),
                      patch.object(api, "mobe_issues", return_value=[]),
                      patch.object(api, "board_items", return_value={}),
                      patch.object(api, "save_all") as save,
                      redirect_stdout(stdout), redirect_stderr(stderr)):
                    sync.main(api, check=True)
                text = summary.read_text(encoding="utf-8")
                self.assertEqual(text, f"Existing summary\n\n- Comment fields: {status}\n\n")
                self.assertEqual(api.field_names, sync.FIELDS + (sync.OPTIONAL if comments else []))
                self.assertEqual("FEEDBACK_COMMENT_FIELDS_UNAVAILABLE" in stdout.getvalue(), status == "read failed")
                self.assertNotIn(PRIVATE, text + stdout.getvalue() + stderr.getvalue())
                save.assert_not_called()

    def test_cli_hides_remote_and_unexpected_error_details(self):
        cases = (
            (sync.Failure(PRIVATE), "FEEDBACK_SYNC_ERROR"),
            (sync.Failure("GITHUB_GRAPHQL_ERROR"), "FEEDBACK_SYNC_ERROR"),
            (sync.HttpFailure(PRIVATE, 403, PRIVATE, code=123456), "FEEDBACK_HTTP_ERROR"),
            (sync.FeishuFailure(123456), "FEISHU_API_ERROR"),
            (ValueError(PRIVATE), "FEEDBACK_INTERNAL_ERROR"),
        )
        for case, (error, code) in enumerate(cases):
            with self.subTest(case=case):
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr), \
                        patch.object(phase3_runner, "run", side_effect=error):
                    self.assertEqual(phase3_runner.main(["check"]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), code + "\n")

    def test_check_reports_known_audit_error_without_record_details(self):
        api = sync.Cloud.__new__(sync.Cloud)
        api.board, api.path = "fixture-board", "fixture/records"
        api.field_names = [PRIVATE]
        page = {"fields": [], "record_id_list": [], "data": [], "has_more": False}
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(sync, "Cloud", return_value=api),
              patch.object(sync, "main"), patch.object(phase3, "reconcile") as reconcile,
              patch.object(api, "feishu", return_value=page),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            reconcile.side_effect = lambda api, *, capture, **options: capture(Mock(deferred_status=frozenset()))
            self.assertEqual(phase3_runner.main(["check"]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "FEISHU_RECORD_FIELDS_INVALID\n")

    def test_phase3_feedback_read_preserves_api_error(self):
        cloud = Mock(board="fixture-board", path="fixture/records")
        cloud.feishu.side_effect = sync.FeishuFailure(123456)
        api = PhaseCloud(cloud)
        api.source_fields = {phase3.OWNER: {"type": "user"}}
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(phase3_runner, "run", side_effect=lambda *_: api.feedback_records()),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(phase3_runner.main(["check"]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "FEISHU_API_ERROR\n")
