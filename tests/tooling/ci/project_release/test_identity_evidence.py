"""Check the evidence from isolated principals, not titles or button visibility."""

import pytest

from contract.e2e.product.identity_evidence import (
    checked_once, clean_snapshot, same_direct, same_names,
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
