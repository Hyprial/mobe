import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from scripts.feedback import check_consistency, phase3, phase3_runner, sync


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

    def test_cli_hides_remote_and_unexpected_error_details(self):
        for error in (sync.Failure(PRIVATE), sync.HttpFailure(PRIVATE, 403, PRIVATE), ValueError(PRIVATE)):
            with self.subTest(kind=type(error).__name__):
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr), \
                        patch.object(phase3_runner, "run", side_effect=error):
                    self.assertEqual(phase3_runner.main(["check"]), 1)
                self.assertNotIn(PRIVATE, stdout.getvalue() + stderr.getvalue())
                self.assertIn("ERROR", stderr.getvalue())
                if isinstance(error, sync.HttpFailure):
                    self.assertIn("403", stderr.getvalue())
