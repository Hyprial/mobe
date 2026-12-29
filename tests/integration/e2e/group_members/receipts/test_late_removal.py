"""Offline checks for G24 packet custody and result attribution."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def load_helper():
    root = Path(__file__).resolve().parents[5] / "contract/e2e"
    script = root / "product/group_receipts.py"
    missing = object()
    prior = sys.modules.pop("group_members", missing)
    try:
        with patch.object(sys, "path", [str(script.parent), str(root), *sys.path]):
            spec = importlib.util.spec_from_file_location("receipt_checks", script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    finally:
        sys.modules.pop("group_members", None)
        if prior is not missing:
            sys.modules["group_members"] = prior
    return module


class LateRemoval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helper = load_helper()

    def setUp(self):
        self.group = SimpleNamespace(key="root", actors=["user:owner", "user:member"], agent="agent", request=Mock())
        self.before = {"user:owner": (True, 1), "agent": (False, 2), "user:member": (False, 3)}
        self.rejoined = {**self.before, "user:member": (False, 5)}
        self.removed = {k: v for k, v in self.before.items() if k != "user:member"}
        self.proof = {
            "scenario": "late", "attempts": 1, "beforeRelease": 1, "released": 0,
            "cancelled": True, "newJoin": 5, "otherWrites": 2, "reads": [5],
            "original": {"conversationId": "root", "memberId": "user:member", "idempotencyKey": "original"},
        }

    def test_late_has_its_own_case_and_no_cancelled_gui_credit(self):
        self.assertIn("late", self.helper.SCENARIOS["G24"])
        self.assertEqual(self.helper._late_verdict(self.proof, self.rejoined, self.removed, "removed"), "BLOCKED")

    def test_old_dialog_and_committed_removal_have_separate_evidence(self):
        for case in ("stale", "lost-rejoined"):
            self.assertIn(case, self.helper.SCENARIOS["G24"])
        old = {"scenario": "stale", "attempts": 0, "receipts": [], "newJoin": 5, "otherWrites": 2,
               "reads": [5], "invalidated": True, "clicked": True}
        lost = {"scenario": "lost-rejoined", "attempts": 1, "newJoin": 5, "otherWrites": 1,
                "reads": [5, 5, 5], "receipts": [{"key": "original", "entryId": "removed"}], "dropped": True}
        for proof in (old, lost):
            self.helper._verify_proof(self.group, proof, proof["scenario"], self.rejoined)

    def test_old_dialog_never_writes_or_uses_a_cached_roster(self):
        proof = {"scenario": "stale", "attempts": 0, "receipts": [], "newJoin": 5, "otherWrites": 2,
                 "reads": [5], "invalidated": True, "clicked": True}
        for change in ({"attempts": 1}, {"reads": []}, {"reads": [3]}, {"newJoin": 3},
                       {"invalidated": False}, {"clicked": False}, {"otherWrites": 1},
                       {"receipts": [{"key": "k", "entryId": "a"}]}):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                self.helper._verify_proof(self.group, {**proof, **change}, "stale", self.rejoined)

    def test_lost_removal_must_have_one_commit_and_three_fresh_reads_after_rejoin(self):
        proof = {"scenario": "lost-rejoined", "attempts": 1, "newJoin": 5, "otherWrites": 1,
                 "reads": [5, 5, 5], "receipts": [{"key": "original", "entryId": "removed"}], "dropped": True}
        for change in ({"attempts": 2}, {"reads": [5, 3, 5]}, {"reads": [5]}, {"newJoin": 3},
                       {"dropped": False}, {"otherWrites": 2}, {"receipts": []},
                       {"receipts": [{"key": "k", "entryId": None}]}):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                self.helper._verify_proof(self.group, {**proof, **change}, "lost-rejoined", self.rejoined)

    def test_rejoin_cannot_reuse_the_old_join_time_or_ignore_a_different_member_view(self):
        self.group.expected = lambda joined: sorted(self.rejoined)
        self.group.roster = Mock(return_value=sorted(self.before))
        for case in ("stale", "lost-rejoined", "rejoined"):
            for other in (self.before, self.rejoined):
                owner = self.before if other == self.rejoined else self.rejoined
                with self.subTest(case=case, owner=owner), patch.object(
                    self.helper, "_members", side_effect=lambda group, who=0: other if who else owner,
                ), self.assertRaises(AssertionError):
                    self.helper._readback(self.group, self.before, True, case, lambda read, check: self.assertTrue(check(read())))

    def test_only_an_unreleased_cancelled_original_can_arrive_at_the_request_layer(self):
        self.helper._first_arrival(self.group, self.proof, self.before, self.rejoined)
        self.group.request.assert_called_once_with(
            0, "members.remove", memberId="user:member", idempotencyKey="original",
        )
        with self.assertRaises(AssertionError):
            self.helper._first_arrival(self.group, self.proof, self.before, self.rejoined)
        self.assertEqual(self.group.request.call_count, 1)

    def test_incomplete_or_ambiguous_custody_never_issues_a_second_request(self):
        for change in [
            {"released": 1}, {"cancelled": False}, {"attempts": 2}, {"beforeRelease": 2},
            {"otherWrites": 1}, {"newJoin": 3}, {"newJoin": 6}, {"original": {}},
            {"result": {"ok": True}}, {"refusal": "INVALID_ARGUMENT"},
            {"original": {**self.proof["original"], "memberId": "user:other"}},
            {"original": {**self.proof["original"], "conversationId": "another"}},
        ]:
            with self.subTest(change=change), self.assertRaises(AssertionError):
                self.helper._first_arrival(self.group, {**self.proof, **change}, self.before, self.rejoined)
        self.group.request.assert_not_called()

    def test_live_original_records_both_possible_confirmed_results(self):
        proof = {**self.proof, "cancelled": False, "released": 1}
        verdict = self.helper._late_verdict
        self.assertEqual(verdict(proof, self.rejoined, self.removed, "removed"), "BLOCKED")
        self.assertEqual(verdict(proof, self.rejoined, self.rejoined, "refused"), "PASS")
        self.assertEqual(verdict(proof, self.rejoined, self.removed, "unknown"), "BLOCKED")
        self.assertEqual(verdict({**proof, "reads": []}, self.rejoined, self.removed, "removed"), "BLOCKED")
        for rows, result in [(self.rejoined, "removed"), (self.removed, "refused"), (self.before, "refused")]:
            with self.subTest(result=result), self.assertRaises(AssertionError):
                verdict(proof, self.rejoined, rows, result)

    def test_conflicting_owner_evidence_survives_a_member_timeout(self):
        self.group.hidden = Mock()
        proof = {**self.proof, "cancelled": False, "released": 1}
        for data, roster in [
            ({"refusal": "INVALID_ARGUMENT"}, self.removed),
            ({}, {**self.removed, "agent": (True, 2)}),
            ({}, self.before),
        ]:
            wait = Mock(side_effect=TimeoutError())
            row = dict.fromkeys(self.helper.PARTS, "BLOCKED")
            with self.subTest(data=data, roster=roster), patch.object(self.helper, "_members", return_value=roster):
                result = self.helper._late_row(self.group, {**proof, **data}, self.before, {}, row, wait)
                self.assertEqual(result["outcome"], "FAIL")
                wait.assert_not_called()

    def test_consistent_refusal_still_needs_member_evidence(self):
        proof = {**self.proof, "cancelled": False, "released": 1, "refusal": "INVALID_ARGUMENT"}
        row = dict.fromkeys(self.helper.PARTS, "BLOCKED")
        with patch.object(self.helper, "_members", return_value=self.rejoined):
            result = self.helper._late_row(
                self.group, proof, self.before, {"outcome": "PASS"}, row, Mock(side_effect=TimeoutError()),
            )
        self.assertEqual(result["outcome"], "BLOCKED")

    def test_an_incomplete_browser_check_cannot_take_pass_from_daemon_validation(self):
        row = dict.fromkeys(self.helper.PARTS, "BLOCKED")
        with patch.object(self.helper, "_late_outcome", return_value="PASS"):
            result = self.helper._late_row(self.group, self.proof, self.before, {}, row, None)
        self.assertEqual(result["outcome"], "BLOCKED")

    def test_cancelled_browser_remains_blocked_if_the_separate_observation_fails(self):
        row = dict.fromkeys(self.helper.PARTS, "BLOCKED")
        with patch.object(self.helper, "_late_outcome", side_effect=AssertionError("different roster")):
            result = self.helper._late_row(self.group, self.proof, self.before, {}, row, None)
        self.assertEqual(result["outcome"], "BLOCKED")

    def test_no_new_group_or_request_if_the_late_window_has_expired(self):
        unused = Mock(side_effect=AssertionError("unexpected activity"))
        with patch.object(self.helper, "DEADLINE", 0, create=True):
            for code, names in self.helper.SCENARIOS.items():
                for name in names:
                    with self.subTest(code=code, name=name):
                        row = self.helper._scenario(None, None, code, name, unused, unused, unused, unused)
                        self.assertEqual(set(row.values()), {"BLOCKED"})
        unused.assert_not_called()


if __name__ == "__main__":
    unittest.main()
