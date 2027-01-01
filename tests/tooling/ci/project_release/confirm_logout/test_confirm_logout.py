"""F04.02 desktop evidence is independent of the physical phone lab."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from contract.e2e.product.account_change import run as change
from contract.e2e.product.confirm_logout import run as logout
from contract.e2e.product.confirm_logout.run import verdict


class DesktopLogout(unittest.TestCase):
    def setUp(self):
        self.grants = [(1, 0), (2, 0)]
        self.proof = dict.fromkeys((
            "prepared", "confirmed", "private", "restored", "sameDevice", "history",
            "committed", "lost", "held", "protected", "checked", "noDuplicate", "noWrites",
            "welcome", "refreshed", "reconciled",
        ), True)

    def test_desktop_only(self):
        self.assertEqual(verdict(self.proof, self.grants, 2),
                         dict.fromkeys(("action", "outcome", "recovery"), "PASS"))

    def test_registered_only_for_confirming_logout(self):
        path = Path(__file__).resolve().parents[5] / "contract/e2e/product-cases.json"
        matches = [json.loads(line.strip().removesuffix(","))["id"]
                   for line in path.read_text(encoding="utf-8").splitlines()
                   if '"contract/e2e/product/confirm_logout/run.py"' in line]
        self.assertEqual(matches, ["F04.02"])

    def test_account_schedules_are_distinct(self):
        owner, other = object(), object()
        self.assertEqual(change.accounts("logout", owner, other), (owner, owner))
        self.assertEqual(change.accounts("change", owner, other), (owner, other, owner))
        with self.assertRaises(ValueError):
            change.accounts("other", owner, other)

    def test_invalid_mode_cannot_start_or_relabel_a_session(self):
        with patch.object(change, "_session", return_value=({"mode": "logout"}, self.grants, 2)) as session:
            with self.assertRaises(ValueError):
                change.observe("unknown")
            session.assert_not_called()
            with self.assertRaises(ValueError):
                change.exercise()
            session.assert_called_once_with("change")
        with patch.object(change, "_session", return_value=({"mode": "change"}, self.grants, 2)):
            with self.assertRaises(ValueError):
                change.observe("logout")

    def test_fixed_case_rejects_a_different_envelope(self):
        for module, wrong in ((change, "F04.02"), (logout, "F04.03")):
            job = {"cases": {wrong: list(logout.CHECKS)}}
            with patch.dict(os.environ, MOBE_PRODUCT_REQUEST=json.dumps(job)), patch.object(module, "exercise") as run:
                with self.assertRaises(ValueError):
                    module.main()
                run.assert_not_called()

    def test_desktop_success_alone_does_not_prove_phone_repairing(self):
        with patch.object(logout, "observe", return_value=(self.proof, self.grants, 2)) as session:
            with redirect_stdout(StringIO()):
                result = logout.exercise()
            session.assert_called_once_with("logout")
        self.assertEqual(result, {"action": "PASS", "outcome": "BLOCKED", "recovery": "PASS"})
        with patch.object(logout, "observe", return_value=({**self.proof, "private": False}, self.grants, 2)):
            with redirect_stdout(StringIO()):
                self.assertEqual(logout.exercise()["outcome"], "FAIL")

    def test_missing_first_dispatch_or_missing_same_owner_relogin(self):
        for grants in ([], [(1, 1)]):
            self.assertEqual(set(verdict(self.proof, grants, 2).values()), {"BLOCKED"})
        for grants, attempts in (([(1, 0)], 1), ([(1, 0), (2, 1)], 2), (self.grants, 3)):
            result = verdict(self.proof, grants, attempts)
            self.assertNotEqual(result["outcome"], "PASS")
            self.assertNotEqual(result["recovery"], "PASS")

    def test_missing_or_misdirected_fault_is_not_unknown_logout_coverage(self):
        for field in ("lost", "committed", "held", "checked"):
            with self.subTest(field=field):
                result = verdict({**self.proof, field: False}, self.grants, 2)
                self.assertEqual(result["recovery"], "BLOCKED")

    def test_stale_identity_unverified_actions_or_writes_fail(self):
        for field in ("private", "sameDevice", "history", "restored"):
            with self.subTest(field=field):
                result = verdict({**self.proof, field: False}, self.grants, 2)
                self.assertEqual(result["outcome"], "FAIL")
        for field in ("protected", "noDuplicate", "noWrites", "welcome", "refreshed", "reconciled"):
            with self.subTest(field=field):
                result = verdict({**self.proof, field: False}, self.grants, 2)
                self.assertEqual(result["recovery"], "FAIL")
