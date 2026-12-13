"""Differential parity between Python ``contract_mock`` and daemon ``SchemaValidator``.

Decision record (schema-pattern-end-anchor addendum 1, 2026-12-11):
- ``contract/daemon-request/contract_mock`` cannot import ``mobe``
  (``test_no_product_import_is_used_by_the_mock``), so it carries a local
  Draft 2020-12 validator implementing the same ECMA-262 ``$`` end-anchor rule.
- This test pins that local validator to the shared daemon fixture
  ``gui/tests/contract-mock/pattern-parity.fixture.json`` across every pattern
  and every input, plus direct ``_validator`` and ``Envelope`` checks on
  trailing line feeds.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from contract_mock import ContractError, load_contract
from contract_mock.contract import _validator
from contract_mock.envelope import Envelope

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "gui" / "tests" / "contract-mock" / "pattern-parity.fixture.json"


def test_python_mock_validator_matches_daemon_pattern_parity_fixture() -> None:
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    patterns = document["patterns"]
    assert patterns
    mismatches: list[tuple[str, str, str, str]] = []
    for entry in patterns:
        pattern = entry["pattern"]
        inputs = entry["inputs"]
        expected = entry["verdicts"]
        validator = _validator({"type": "string", "pattern": pattern}, f"pattern:{pattern}")
        for text, want in zip(inputs, expected, strict=True):
            got = "1" if validator.is_valid(text) else "0"
            if got != want:
                mismatches.append((pattern, text, want, got))
    assert mismatches == []


def test_python_mock_validator_rejects_trailing_newline_on_anchored_field() -> None:
    schema = {
        "type": "object",
        "properties": {
            "deviceId": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$",
            }
        },
        "required": ["deviceId"],
        "additionalProperties": False,
    }
    validator = _validator(schema, "probe")
    assert validator.is_valid({"deviceId": "abc"})
    assert not validator.is_valid({"deviceId": "abc\n"})


def test_python_mock_envelope_rejects_trailing_newline_in_error_code() -> None:
    envelope = Envelope(load_contract())
    with pytest.raises(ContractError):
        envelope.error("req-0123456789abcdef", "INVALID_ARGUMENT\n", "bad")
