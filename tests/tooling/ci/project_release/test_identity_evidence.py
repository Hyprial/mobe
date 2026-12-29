"""Check the evidence from isolated principals, not titles or button visibility."""

import pytest

from contract.e2e.product.identity_evidence import (
    checked_once, clean_snapshot, contact_identity, continuing_work, login_retry, replacement_preview,
    same_direct, same_names,
)


def test_unique_assistant_is_the_same_document_before_and_after_reopening():
    initial = [("document", "assistant"), ("other", "agent")]
    assert same_direct("assistant", initial, list(reversed(initial)), "document")
    assert not same_direct("assistant", initial, initial, "other")
    assert not same_direct("assistant", initial, [("new", "assistant"), initial[1]], "new")
    assert not same_direct("assistant", initial, initial + [("duplicate", "assistant")], "document")
    assert not same_direct("assistant", [], [], None)
    assert not same_direct("assistant", initial * 2, initial * 2, "document")


def test_preview_cancellation_and_confirmation_are_distinct():
    start = (("owner",), ("previous",))
    assert clean_snapshot(start, start, 0)
    assert not clean_snapshot(start, (("owner", "new"), start[1]), 0)
    assert not clean_snapshot(start, (start[0], ("new",)), 0)
    assert not clean_snapshot(start, start, 1)
    assert checked_once(["owner", "new"], ["new", "owner"], ("owner", "new"), 1, True)
    assert not checked_once(["owner", "new"], ["new", "owner"], ("owner", "new"), 2, True)
    assert not checked_once(["owner", "new"], ["new", "owner"], ("owner", "new"), 1, False)
    assert not checked_once(["owner", "new", "new"], ["new", "owner"], ("owner", "new"), 1, True)
    assert not checked_once(["owner", "new"], ["owner", "other"], ("owner", "new"), 1, True)


@pytest.mark.parametrize("missing", ["distinct", "profile", "returned", "unchanged"])
def test_identical_names_need_profile_identity_and_preserved_state(missing):
    values = dict(distinct=True, profile=True, returned=True, unchanged=True)
    assert same_names(**values)
    values[missing] = False
    assert not same_names(**values)


def test_login_requires_actual_authorization_and_cancelled_session():
    pending = {"operationId": "retry", "state": "pending"}
    cancelled = {"operationId": "old", "state": "cancelled"}
    status = {"authenticated": False, "operations": [cancelled, pending]}
    proof = {"old": "old", "current": "retry", "opened": True, "renewed": True}
    assert login_retry(status, proof)
    assert not login_retry(dict(status, authenticated=True), proof)
    assert not login_retry(dict(status, operations=[pending]), proof)
    assert not login_retry(status, dict(proof, opened=False))
    assert not login_retry(status, dict(proof, renewed=False))
    assert not login_retry(status, dict(proof, current="old"))


@pytest.mark.parametrize("missing", ["work", "switched", "hiddenGroup", "hiddenPerson", "preserved", "restoredPerson"])
def test_work_requires_original_page_and_two_distinct_restorations(missing):
    proof = dict(work=True, switched=True, hiddenGroup=True, hiddenPerson=True, preserved=True, restoredPerson=True)
    assert continuing_work(proof)
    proof[missing] = False
    assert not continuing_work(proof)


@pytest.mark.parametrize("missing", ["memberAccount", "memberProfile", "provider", "correctChat", "agentChat"])
def test_member_and_agent_each_need_an_identity_and_exact_chat(missing):
    proof = dict(memberAccount=True, memberProfile=True, provider=True, correctChat=True, agentChat=True)
    assert contact_identity(proof)
    proof[missing] = False
    assert not contact_identity(proof)


def test_replacement_rejects_stale_summary_and_preconfirmation_join():
    proof = dict(rechecked=True, noAdmission=True, preview=True, beforeClose=True, cancelled=True, clean=True)
    assert replacement_preview(proof)
    for key in proof:
        assert not replacement_preview(dict(proof, **{key: False}))
