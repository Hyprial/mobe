"""Unit tests for the ``mobe mobile`` CLI command family."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry

assert mobe.cli.runtime.entry is not None

_CP = "nodekey:" + ("a" * 64)
_HOST = "h.g6emb5da7ocvmy7ms74nhhexwz"


def test_mobile_pair_text_and_json_with_optional_port(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return {
            "targetHost": _HOST, "expiresAtMs": 1_794_412_800_000, "generation": 2,
            "shortCode": "48213057",
            "introCode": '{"kind":"mobe-mobile-intro","port":7449}',
            "pairingCode": '{"kind":"mobe-mobile-pairing","secret":"abc"}',
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    text_res = CliRunner().invoke(_cli_root_app, ["mobile", "pair"])
    assert text_res.exit_code == 0, text_res.output
    for token in (_HOST, "48213057", '{"kind":"mobe-mobile-intro","port":7449}', '{"kind":"mobe-mobile-pairing","secret":"abc"}'):
        assert token in text_res.stdout
    assert seen[-1] == ("mobile.pair.create", {})

    json_res = CliRunner().invoke(_cli_root_app, ["mobile", "pair", "--port", "7555", "--json"])
    assert json_res.exit_code == 0 and json.loads(json_res.stdout)["ok"] is True
    assert seen[-1] == ("mobile.pair.create", {"port": 7555})


def test_mobile_status_confirm_and_revoke(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    replies = {
        "mobile.pair.status": {
            "targetHost": _HOST, "generation": 3,
            "pending": {"status": "PENDING_CONFIRM", "targetHost": _HOST, "expiresAtMs": 1_794_412_800_000, "clientPublic": _CP, "installationName": "Work Phone"},
            "bindings": [{"bindingId": "mb_1", "clientPublic": _CP, "installationName": "Work Phone", "status": "ACTIVE", "createdAtMs": 1_794_412_500_000, "revokedAtMs": None}],
        },
        "mobile.pair.confirm": {
            "status": "confirmed", "targetHost": _HOST, "clientPublic": _CP,
            "installationName": "Work Phone", "expiresAtMs": 1_794_412_800_000, "generation": 3,
        },
        "mobile.pair.revoke": {"revoked": True, "bindingId": "mb_1", "clientPublic": _CP, "generation": 4},
    }

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return replies[method]

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    status_text = CliRunner().invoke(_cli_root_app, ["mobile", "status"])
    assert status_text.exit_code == 0
    for token in ("Work Phone", _CP, "mb_1", "ACTIVE"):
        assert token in status_text.stdout
    assert json.loads(CliRunner().invoke(_cli_root_app, ["mobile", "status", "--json"]).stdout)["ok"] is True

    confirm = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", _CP, "--json"])
    assert confirm.exit_code == 0 and json.loads(confirm.stdout)["status"] == "confirmed"
    assert seen[-1] == ("mobile.pair.confirm", {"clientPublic": _CP})

    revoke_id = CliRunner().invoke(_cli_root_app, ["mobile", "revoke", "--binding-id", "mb_1", "--json"])
    assert revoke_id.exit_code == 0 and json.loads(revoke_id.stdout)["revoked"] is True
    assert seen[-1] == ("mobile.pair.revoke", {"bindingId": "mb_1"})

    revoke_key = CliRunner().invoke(_cli_root_app, ["mobile", "revoke", "--client-public", _CP])
    assert revoke_key.exit_code == 0 and "mb_1" in revoke_key.stdout
    assert seen[-1] == ("mobile.pair.revoke", {"clientPublic": _CP})

    missing = CliRunner().invoke(_cli_root_app, ["mobile", "revoke", "--json"])
    assert missing.exit_code == 1 and json.loads(missing.stdout)["code"] == "INVALID_ARGUMENT"
