"""F08.06 requires both the original group decision and a real service probe."""

from pathlib import Path
from runpy import run_path
import subprocess
from unittest import TestCase
from unittest.mock import patch

from scripts.ci.project_release import catalog


VERIFY = Path(__file__).resolve().parents[5] / "contract/e2e/product/rejoin_access/verify.py"
evidence = run_path(str(VERIFY))
old = {
    "org": "temporary", "grantor": "publisher", "grantId": "first",
    "recipient": {"owner": "recipient", "deviceId": "device"},
    "service": {"deviceId": "source", "port": 12345}, "effective": True, "revokedAtMs": None,
}
ended = {**old, "effective": False, "revokedAtMs": 5}


class RejoinAccess(TestCase):
    def test_subprocess_interruption_retains_only_confirmed_failures(self):
        for role in ("group", "peer"):
            line = "F08.06 failed " + role + "\n"
            for mode in ("timeout", "crash", "truncated"):
                with self.subTest(role=role, mode=mode), patch.object(subprocess, "run") as execute:
                    if mode == "timeout":
                        execute.side_effect = subprocess.TimeoutExpired(["node"], 540, output=line.encode())
                    else:
                        execute.return_value = subprocess.CompletedProcess([], int(mode == "crash"), stdout=line + "{")
                    report = evidence["rejoin"](VERIFY.parent, {})
                    self.assertEqual(report["action"], "BLOCKED")
                    self.assertEqual(report[role], "FAIL")
                    self.assertEqual(report["peer" if role == "group" else "group"], "BLOCKED")

    def test_unrelated_child_output_never_counts_as_a_decision(self):
        with patch.object(subprocess, "run") as execute:
            execute.return_value = subprocess.CompletedProcess([], 1, stdout="prefix F08.06 failed peer\n")
            report = evidence["rejoin"](VERIFY.parent, {})
            self.assertTrue(all(report[name] == "BLOCKED" for name in ("action", "peer", "group")))

    def test_failure_before_interrupted_rejoin_survives(self):
        for name in ("peer", "group"):
            with self.subTest(name=name):
                report = {"action": "BLOCKED", "peer": "BLOCKED", "group": "BLOCKED", name: "FAIL"}
                steps = dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")
                self.assertFalse(evidence["observe_rejoin"](report, steps))
                self.assertEqual(steps, {"action": "BLOCKED", "outcome": "FAIL", "recovery": "BLOCKED"})

    def test_rejoin_cannot_establish_service_denial(self):
        for action in ("BLOCKED", "PASS"):
            with self.subTest(action=action):
                report = {"action": action, "peer": "PASS", "group": "PASS"}
                steps = dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")
                self.assertEqual(evidence["observe_rejoin"](report, steps), action == "PASS")
                self.assertEqual(steps, {"action": action, "outcome": "BLOCKED", "recovery": "BLOCKED"})

    def test_only_current_scope_is_registered(self):
        registered = [(case.code, case.scope) for case in catalog.load("3176")
                      if case.test == "contract/e2e/product/rejoin_access/verify.py"]
        self.assertEqual(registered, [("F08.06", "partial")])

    def decision(self, **overrides):
        facts = {"old": old, "issued": [ended], "received": None, "attempt": "closed", "hits": 0,
                 "control": "echo", "group": "PASS", "peer": "PASS"}
        return evidence["denial"](**(facts | overrides))

    def test_ordinary_transport_errors_are_not_withdrawal(self):
        self.assertEqual(self.decision(), "PASS")
        for status in ("connect-refused", "echo-timeout", "wrong-echo", "connect-error", None):
            self.assertEqual(self.decision(attempt=status), "BLOCKED")
        for change in ({"control": "closed"}, {"hits": None}, {"group": "BLOCKED"}, {"peer": "BLOCKED"}):
            self.assertEqual(self.decision(**change), "BLOCKED")

    def test_requires_the_exact_withdrawn_authorization(self):
        for rows in ([], [ended, ended], [{**ended, "org": "other"}], [{**ended, "grantor": "another"}],
                     [{**ended, "recipient": {}}], [{**ended, "grantId": "new"}], [{**ended, "service": {}}],
                     [{**ended, "revokedAtMs": None}], [{**ended, "revokedAtMs": True}]):
            self.assertEqual(self.decision(issued=rows), "BLOCKED")
        self.assertEqual(self.decision(old=ended), "BLOCKED")
        self.assertEqual(self.decision(group="UNKNOWN"), "BLOCKED")

    def test_actual_access_is_a_failure_even_with_other_evidence_missing(self):
        for change in ({"attempt": "echo"}, {"hits": 1}, {"issued": [old]}, {"received": old},
                       {"group": "FAIL"}, {"peer": "FAIL"}):
            self.assertEqual(self.decision(control="connect-error", **change), "FAIL")

    def test_a_new_device_grant_is_a_separate_control(self):
        repair = evidence["repair"]
        current = {**old, "grantId": "next"}
        self.assertEqual(repair(old, current, [ended, current], "echo"), "PASS")
        self.assertEqual(repair(old, old, [old], "echo"), "FAIL")
        self.assertEqual(repair(old, current, [ended, current], "closed"), "BLOCKED")
        self.assertEqual(repair(old, current, [current], "echo"), "BLOCKED")
        self.assertEqual(repair(old, {**current, "recipient": {}}, [ended, current], "echo"), "BLOCKED")
        empty = {**current, "grantId": ""}
        self.assertEqual(repair(old, empty, [ended, empty], "echo"), "BLOCKED")

    def test_closed_probe_requires_an_owned_mapping(self):
        check = evidence["listening"]
        active = {"name": "manual-echo", "state": "listening", "localPort": 4567}
        self.assertTrue(check(active, 4567))
        for row in (None, {"name": "manual-echo"}, {**active, "state": "unknown"},
                    {**active, "localPort": 7890}, {**active, "name": "other"}):
            self.assertFalse(check(row, 4567))
