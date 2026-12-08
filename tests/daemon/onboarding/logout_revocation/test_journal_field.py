"""The journal's ``issuerRevocation`` field: round trip, absence and fail-closed decode.

Decisions recorded here instead of inline:

* The field is written only when set, so a logout that never asked keeps the
  older record shape and an older journal still loads.
* Decoding is strict like every other journal field: a value that is not one
  of the known strings, a non-string value, or the field on a non-logout
  record makes ``read_journal`` refuse with ``OPERATION_STORE_CORRUPT``, never
  an uncaught ``TypeError``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.core.app.onboarding.operations import (
    OPERATION_STORE_CORRUPT,
    OperationReceiptError,
    OperationService,
    read_journal,
)

from .support import serving_context

LOGOUT_KEY = "logout-key-0000001"


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "state" / "onboarding"
    root.parent.mkdir(mode=0o700)
    return root


def _raw(root: Path) -> dict:
    return json.loads((root / "operations.json").read_text(encoding="utf-8"))


def _rewrite(root: Path, document: dict) -> None:
    (root / "operations.json").write_text(json.dumps(document), encoding="utf-8")


def _logout_records(document: dict) -> list[dict]:
    return [record for record in document["records"] if record["kind"] == "logout"]


def test_the_outcome_round_trips_and_an_unasked_logout_omits_the_field(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    service = OperationService.open(root)
    context = serving_context()
    accepted = service.begin_logout(
        context, LOGOUT_KEY, "op-logout-1", "receipt-1", issuer_revocation="attempted"
    )
    assert _logout_records(_raw(root))[0]["issuerRevocation"] == "attempted"

    service.record_logout_revocation(context, accepted.operation_id, "revoked")
    service.mark_logout(context, accepted.operation_id, "completed", ())

    state = read_journal(root)
    assert state is not None
    (record,) = [item for item in state.snapshot.records if item.kind == "logout"]
    assert record.issuer_revocation == "revoked"
    assert record.public_issuer_revocation == "revoked"

    other_root = tmp_path / "other" / "onboarding"
    other_root.parent.mkdir(mode=0o700)
    other = OperationService.open(other_root)
    plain = other.begin_logout(context, LOGOUT_KEY, "op-logout-2", "receipt-2")
    assert "issuerRevocation" not in _logout_records(_raw(other_root))[0]
    assert plain.public_issuer_revocation == "not-attempted"


@pytest.mark.parametrize("value", ["bogus", "not-attempted", [], {}, 7, None])
def test_an_invalid_value_fails_closed(tmp_path: Path, value: object) -> None:
    root = _root(tmp_path)
    service = OperationService.open(root)
    service.begin_logout(
        serving_context(), LOGOUT_KEY, "op-logout-1", "receipt-1",
        issuer_revocation="attempted",
    )
    document = _raw(root)
    _logout_records(document)[0]["issuerRevocation"] = value
    _rewrite(root, document)

    if value is None:
        state = read_journal(root)
        assert state is not None
        return
    with pytest.raises(OperationReceiptError) as refused:
        read_journal(root)
    assert refused.value.code == OPERATION_STORE_CORRUPT


def test_the_field_on_a_non_logout_record_fails_closed(tmp_path: Path) -> None:
    root = _root(tmp_path)
    service = OperationService.open(root)
    service.begin_auth(serving_context(), "login", "login-key-0000001", "op-auth-0001")
    document = _raw(root)
    document["records"][0]["issuerRevocation"] = "revoked"
    _rewrite(root, document)

    with pytest.raises(OperationReceiptError) as refused:
        read_journal(root)
    assert refused.value.code == OPERATION_STORE_CORRUPT
