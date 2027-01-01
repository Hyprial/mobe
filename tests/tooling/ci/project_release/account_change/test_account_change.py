"""Evidence requirements for #3176's same-home account change."""

import unittest

from contract.e2e.product.account_change.run import verdict


class AccountChangeEvidence(unittest.TestCase):
    def setUp(self):
        self.proof = dict.fromkeys((
            "prepared", "logout", "welcome", "secondAttempt", "approved", "observed",
            "sameOperation", "bindingConflict", "guidance", "unsigned", "preview",
            "cleanLogout", "cleanConflict", "cleanReload", "noWrites", "restored",
            "sameDevice", "history", "retired",
        ), True)
        self.grants = [(1, 0), (2, 1), (3, 0)]

    def test_same_home_owner_can_recover(self):
        result = verdict(self.proof, self.grants, 3)
        self.assertEqual(result, dict.fromkeys(("action", "outcome", "recovery"), "PASS"))

    def test_no_second_account_grant_or_no_product_response(self):
        for grants in ([], [(1, 0)], [(1, 0), (2, 0)], [(1, 0), (3, 1)]):
            self.assertNotIn("PASS", verdict(self.proof, grants, 3).values())
        for key in ("prepared", "observed"):
            self.proof[key] = False
            self.assertEqual(verdict(self.proof, self.grants, 3)["outcome"], "BLOCKED")
            self.proof[key] = True

    def test_wrong_refusal_or_leaking_page(self):
        for key in ("sameOperation", "bindingConflict", "guidance", "unsigned", "cleanLogout",
                    "cleanConflict", "cleanReload", "noWrites"):
            with self.subTest(key=key):
                proof = {**self.proof, key: False}
                self.assertEqual(verdict(proof, self.grants, 3)["outcome"], "FAIL")

    def test_missing_preview_or_missing_welcome(self):
        self.assertEqual(verdict({**self.proof, "preview": False}, self.grants, 3)["outcome"], "BLOCKED")
        self.assertEqual(verdict({**self.proof, "welcome": False}, self.grants, 3)["action"], "FAIL")

    def test_recovery_must_be_original_owner_with_original_history(self):
        for key in ("restored", "sameDevice", "history", "retired", "noWrites"):
            with self.subTest(key=key):
                self.assertEqual(verdict({**self.proof, key: False}, self.grants, 3)["recovery"], "FAIL")
        for grants, attempts in ((self.grants[:2], 2), (self.grants[:2] + [(3, 1)], 3), (self.grants, 4)):
            self.assertNotEqual(verdict(self.proof, grants, attempts)["recovery"], "PASS")
