"""Match a committed decision against local request issuance in the same scope."""

import pytest

from mobe.core.domain.cells.kinds.org.network.request.operations import (
    matches_invitation_issuance,
)
from mobe.core.domain.cells.kinds.org.network.request.store import write_issuance_state


@pytest.fixture
def decision():
    return {
        "tailnetId": "root",
        "spaceId": "child",
        "generation": "issue-1",
        "inviteId": "invite-1",
        "owner": "bob",
        "boundSubject": "uid-1",
        "peer": "peer-1",
    }


def store(home, *, committed=True):
    write_issuance_state(
        home,
        {
            "spaceId": "child",
            "tailnetId": "root",
            "operationId": "issue-1",
            "storedInviteId": "invite-1",
            "inviteStored": committed,
            "sub": "uid-1",
            "preferredUsername": "bob",
            "devicePublicKey": "peer-1",
            "token": "fixture",
            "tokenDigest": "fixture",
            "expiresAtMs": 1,
        },
    )


def test_only_unrestricted_links_can_lack_a_request_record(tmp_path, decision):
    assert not matches_invitation_issuance(tmp_path, decision)
    decision.pop("boundSubject")
    assert matches_invitation_issuance(tmp_path, decision)
    store(tmp_path)
    assert not matches_invitation_issuance(tmp_path, decision)


def test_identity_match_requires_committed_issuance(tmp_path, decision):
    store(tmp_path, committed=False)
    assert not matches_invitation_issuance(tmp_path, decision)
    store(tmp_path)
    assert matches_invitation_issuance(tmp_path, decision)


@pytest.mark.parametrize(
    "field",
    [
        "spaceId",
        "tailnetId",
        "generation",
        "inviteId",
        "owner",
        "boundSubject",
        "peer",
    ],
)
def test_decision_cannot_substitute_a_different_scope_or_consumer(
    tmp_path, decision, field
):
    store(tmp_path)
    assert matches_invitation_issuance(tmp_path, decision)
    decision[field] = "different"
    assert not matches_invitation_issuance(tmp_path, decision)
