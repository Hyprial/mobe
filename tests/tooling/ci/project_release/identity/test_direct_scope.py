"""Guard the only legacy fixture write before the two users share a second organization."""

import json
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[5]
SCRIPT = "contract/e2e/product/workspace/direct.py"


class DirectScope(unittest.TestCase):
    def test_only_requested_case(self):
        inventory = (ROOT / "contract/e2e/product-cases.json").read_text(encoding="utf-8")
        listed = [json.loads(line.strip().removesuffix(",")) for line in inventory.splitlines() if SCRIPT in line]
        self.assertEqual([row["id"] for row in listed], ["F05.07"])

    def test_ambiguous_targets_never_allow_fixture_writes(self):
        allowed = runpy.run_path(str(ROOT / SCRIPT))["allowed"]
        local = {"targetKind": "user", "actor": "user:u.a", "targetUri": "user:u.a",
                 "status": "local-inbox", "deliverable": True}
        peer = {"targetKind": "user", "actor": "user:u.b", "targetUri": "user:u.b",
                "status": "unknown", "deliverable": True, "orgs": ["group-a"]}

        def may_write(*rows):
            return allowed(list(rows), local["actor"], peer["actor"], "group-a")

        self.assertTrue(may_write(local, peer))
        for change in ({"orgs": ["group-a", "group-b"]}, {"orgs": []}, {"orgs": ["group-b"]},
                       {"actor": "user:u.other"}, {"targetUri": "user:u.other"},
                       {"deliverable": False}, {"targetKind": "agent"}, {"status": "local-inbox"}):
            self.assertFalse(may_write(local, {**peer, **change}))
        self.assertFalse(may_write(local, peer, peer))
        self.assertFalse(may_write(peer))
        self.assertFalse(may_write(local, local, peer))

    def test_join_requires_the_exact_target_and_all_four_successes(self):
        complete = runpy.run_path(str(ROOT / SCRIPT))["joined"]
        steps = [{"kind": kind, "ok": True} for kind in
                 ("connect-inviter", "join-org", "register-device", "connect-members")]
        result = {"org": "group-b", "spaceId": "b", "steps": steps}
        self.assertTrue(complete(result, "b"))
        for invalid in ({"org": "group-a"}, {"spaceId": "a"}, {"steps": steps[:-1]},
                        {"steps": steps[::-1]}, {"steps": [*steps[:-1], {**steps[-1], "ok": False}]}):
            self.assertFalse(complete({**result, **invalid}, "b"))

    def test_same_delivery_can_have_two_authority_specific_documents(self):
        seed = runpy.run_path(str(ROOT / SCRIPT))["seed"]
        owner, member = {"uri": "user:u.a"}, {"uri": "user:u.b"}

        def send(method, args):
            self.assertEqual(method, "message.send")
            delivery = {"target": owner["uri"], "accepted": True, "conversationId": "old", "messageId": "m"}
            return {"ok": True, "actingPrincipal": member["uri"], "operationId": args["idempotencyKey"],
                    "conversationId": "old", "messageId": "m", "deliveries": [delivery]}

        lab = SimpleNamespace(a=object(), b=SimpleNamespace(request=send))
        with patch.dict(seed.__globals__, ready=lambda *_: True,
                        legacy_record=lambda node, *_: "local" if node is lab.b else "remote"):
            proof = seed(lab, {}, owner, member)
            self.assertEqual(proof["doc"], "local")
            self.assertEqual(proof["send"], "old")

    def test_known_or_incomplete_history_is_not_a_legacy_fixture(self):
        legacy = runpy.run_path(str(ROOT / SCRIPT))["legacy_record"]
        receipt = {"messageId": "m", "conversationId": "old", "actingPrincipal": "user:u.a",
                   "deliveries": [{"target": "user:u.b"}]}
        head = {"conversationId": "doc", "legacyConversationId": "old", "peer": "user:u.b"}
        entry = {"messageId": "m", "conversationId": "old", "kind": "message", "message": "sample",
                 "from": "user:u.a", "to": "user:u.b"}
        listing = {"participant": "user:u.a", "recordAvailable": True, "conversations": [head]}
        page = {**head, "recordAvailable": True, "pageCompleteness": "complete", "entries": [entry]}

        class Daemon:
            @staticmethod
            def request(method, params):
                return listing if method == "conversations.list" else page

        def observe():
            return legacy(Daemon(), "user:u.a", "user:u.b", "sample", receipt)

        self.assertEqual(observe(), "doc")
        page["pageCompleteness"] = "syncing"
        self.assertIsNone(observe())
        page["pageCompleteness"] = "complete"
        for record in (entry, head, page):
            record["organization"] = "group-a"
            with self.assertRaises(RuntimeError):
                observe()
            del record["organization"]
