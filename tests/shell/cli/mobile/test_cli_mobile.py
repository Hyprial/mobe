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


_LINK = "mobe://pair?v=1&h=" + _HOST + "&a=tcEXAMPLE&k=nodekey:" + "0" * 64 + "&p=7449&s=" + "x" * 43 + "&e=1794412800000"
_INTRO = '{"kind":"mobe-mobile-intro","port":7449}'
_PAIRING = '{"kind":"mobe-mobile-pairing","secret":"abc"}'


def test_mobile_pair_text_shows_short_code_first_then_a_terminal_qr_and_json_keeps_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return {
            "targetHost": _HOST, "expiresAtMs": 1_794_412_800_000, "generation": 2,
            "shortCode": "48213057", "introCode": _INTRO, "pairingCode": _PAIRING, "pairingLink": _LINK,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    text_res = CliRunner().invoke(_cli_root_app, ["mobile", "pair"])
    assert text_res.exit_code == 0, text_res.output
    lines = text_res.stdout.splitlines()
    assert "4821 3057" in lines[1] and "2026-11-11T16:00:00Z" in lines[2]
    qr_rows = [line for line in lines if "\u2588" in line or "\u2580" in line or "\u2584" in line]
    assert len(qr_rows) >= 20 and all(len(row) == len(qr_rows[0]) for row in qr_rows)
    for token in (_INTRO, _PAIRING, _LINK, "secret"):
        assert token not in text_res.stdout
    assert seen[-1] == ("mobile.pair.create", {})

    json_res = CliRunner().invoke(_cli_root_app, ["mobile", "pair", "--port", "7555", "--json"])
    assert json_res.exit_code == 0
    body = json.loads(json_res.stdout)
    assert body["ok"] is True and (body["introCode"], body["pairingCode"], body["pairingLink"]) == (_INTRO, _PAIRING, _LINK)
    assert seen[-1] == ("mobile.pair.create", {"port": 7555})


def _status(pending: dict[str, Any] | None) -> dict[str, Any]:
    return {"targetHost": _HOST, "generation": 3, "pending": pending, "bindings": []}


_CONFIRMED = {
    "status": "confirmed", "targetHost": _HOST, "clientPublic": _CP,
    "installationName": "Work Phone", "expiresAtMs": 1_794_412_800_000, "generation": 3,
}


def test_mobile_confirm_without_argument_only_lists_the_waiting_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    request_id = _CP[8:16]
    pending: dict[str, Any] | None = {
        "status": "PENDING_CONFIRM", "targetHost": _HOST, "expiresAtMs": 1_794_412_800_000,
        "clientPublic": _CP, "installationName": "Work Phone", "requestId": request_id,
    }

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return _status(pending) if method == "mobile.pair.status" else _CONFIRMED

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    text = CliRunner().invoke(_cli_root_app, ["mobile", "confirm"])
    assert text.exit_code == 0
    assert seen == [("mobile.pair.status", {})]
    for token in ("Work Phone", request_id, "2026-11-11T16:00:00Z", f"mobe mobile confirm {request_id}"):
        assert token in text.stdout
    assert _CP not in text.stdout

    seen.clear()
    listed = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", "--json"])
    assert listed.exit_code == 0 and seen == [("mobile.pair.status", {})]
    assert json.loads(listed.stdout) == {"ok": True, "waiting": [{
        "requestId": request_id, "installationName": "Work Phone", "expiresAtMs": 1_794_412_800_000,
        "command": f"mobe mobile confirm {request_id}",
    }]}

    for waiting in (None, {**pending, "clientPublic": None, "installationName": None, "requestId": None}, {**pending, "status": "CONFIRMED"}):
        pending = waiting
        seen.clear()
        none = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", "--json"])
        assert none.exit_code == 0 and json.loads(none.stdout) == {"ok": True, "waiting": []}
        assert seen == [("mobile.pair.status", {})]
        assert "No phone is waiting" in CliRunner().invoke(_cli_root_app, ["mobile", "confirm"]).stdout


def test_mobile_confirm_with_an_id_or_key_sends_one_write(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return _CONFIRMED

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    by_id = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", _CP[8:16], "--json"])
    assert by_id.exit_code == 0 and json.loads(by_id.stdout)["installationName"] == "Work Phone"
    assert seen == [("mobile.pair.confirm", {"requestId": _CP[8:16]})]
    seen.clear()
    by_key = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", _CP])
    assert by_key.exit_code == 0 and "Work Phone" in by_key.stdout
    assert seen == [("mobile.pair.confirm", {"clientPublic": _CP})]
    seen.clear()
    for bad in ("1234", "ZZZZZZZZ", "nodekey:abc"):
        refused = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", bad, "--json"])
        assert refused.exit_code == 1 and json.loads(refused.stdout)["code"] == "INVALID_ARGUMENT"
    assert seen == []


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
