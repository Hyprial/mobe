import unittest
from unittest.mock import Mock

from scripts.feedback import sync as s
from scripts.feedback.priority_approval import candidate_review, plan, publish


def feedback(**extra):
    return {s.KEY: "FB-2026-test", s.PUBLIC[0]: "The window does not open.",
            "优先级": ["P1"], s.STATUS: ["需人工检查"], s.ERROR: s.REVIEW,
            "联系方式（飞书或邮箱）": ("test" + chr(64) + "example.invalid"), **extra}


class PriorityApproval(unittest.TestCase):
    def test_only_description_can_enter_public_copy(self):
        row = feedback()
        row[s.PUBLIC[2]] = "Form context that must remain private."
        batch = plan([("recTest", row)], [])
        self.assertEqual(batch.summary["approval.candidates"], 1)
        self.assertEqual(batch.summary["approval.create"], 1)
        candidate = batch.jobs[0]
        self.assertEqual(candidate.payload["title"], row[s.PUBLIC[0]])
        self.assertNotIn(row[s.PUBLIC[2]], candidate.payload["body"])
        self.assertNotIn("example.invalid", candidate.payload["body"])

    def test_linked_and_no_priority_are_not_candidates_and_risk_is_reported(self):
        risky = feedback()
        risky[s.PUBLIC[0]] = "Contact test" + chr(64) + "example.invalid"
        linked = feedback(**{s.KEY: "FB-linked", s.URL: s.DEST + "25"})
        no_priority = feedback(**{s.KEY: "FB-pending", "优先级": None})
        batch = plan([("recRisk", risky), ("recLinked", linked), ("recPending", no_priority)], [])
        self.assertEqual(batch.summary["approval.candidates"], 1)
        self.assertEqual(batch.flags, {"recRisk": "risk_check"})
        self.assertEqual(batch.jobs, [])

    def test_candidate_review_includes_closed_body_references_and_open_similar_titles(self):
        row = feedback(**{s.PUBLIC[0]: "The window does not open.\nAfter setup.\nThird line."})
        issues = [{"number": 25, "title": "App issue", "state": "closed", "body": "ref FB-2026-test"},
                  {"number": 26, "title": "The window does not open", "state": "open", "body": ""}]
        report = candidate_review([("recTest", row)], issues)
        self.assertEqual(report["issues_reviewed"], {"open": 1, "closed": 1})
        review = report["candidates"][0]
        self.assertEqual(review["body_lines"], ["The window does not open.", "After setup."])
        self.assertTrue(review["matches"][0]["body_reference"])
        self.assertEqual([match["number"] for match in review["matches"]], [25, 26])

    def test_claim_precedes_post_and_retry_can_only_relink(self):
        api = Mock()
        api.approval_author.return_value = "trusted-publisher"
        row = feedback()
        rid = "recTest"
        candidate = plan([(rid, row)], []).jobs[0]

        def reserve(one):
            row[s.ERROR] = s.AUTO_REPORT_CLAIM + one.marker

        def create(payload):
            self.assertEqual(row[s.ERROR], s.AUTO_REPORT_CLAIM + candidate.marker)
            return {**payload, "number": 25, "id": 10025, "html_url": s.DEST + "25",
                    "user": {"login": "trusted-publisher"}}

        api.reserve_publication.side_effect = reserve
        api.submit_publication.side_effect = create
        api.link_publication.side_effect = s.Failure("link failed")
        with self.assertRaisesRegex(s.Failure, "link failed"):
            publish(api, [candidate])
        found = create(candidate.payload)
        held = plan([(rid, row)], [])
        self.assertEqual(held.jobs, [])
        self.assertEqual(held.flags, {rid: "publication_reserved_reconcile_manually"})
        row[s.PUBLIC[0]] = "Changed description after the publish."
        row["优先级"] = ["P2"]
        api.link_publication.side_effect = None
        retry = plan([(rid, row)], [found])
        self.assertEqual(retry.summary["approval.relink"], 1)
        publish(api, retry.jobs)
        api.submit_publication.assert_called_once()
        self.assertEqual(api.link_publication.call_count, 2)

    def test_only_definitive_authorization_denial_releases_a_reservation(self):
        candidate = plan([("recTest", feedback())], []).jobs[0]
        cases = (
            (s.HttpFailure("GitHub priority approval", 403), True),
            (s.HttpFailure("GitHub priority approval", 500), False),
            (s.Failure("GitHub priority approval transport error"), False),
        )
        for case, (failure, release) in enumerate(cases):
            with self.subTest(case=case):
                api = Mock()
                api.submit_publication.side_effect = failure
                with self.assertRaises(s.Failure):
                    publish(api, [candidate])
                self.assertEqual(api.release_denied_publication.called, release)
                api.link_publication.assert_not_called()

    def test_unkeyed_priority_can_derive_same_key_after_claim(self):
        row = feedback(**{s.KEY: None, s.ERROR: None, s.STATUS: None})
        candidate = plan([("recUnkeyed", row)], []).jobs[0]
        self.assertEqual(candidate.key, s.generated_feedback_key("recUnkeyed"))
        self.assertEqual(plan([("recUnkeyed", row)], []).jobs[0].marker, candidate.marker)
