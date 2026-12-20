"""Unit tests for the ``mobe mobile`` CLI command family."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services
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


def test_mobile_confirm_without_argument_confirms_the_waiting_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    pending: dict[str, Any] = {"status": "PENDING_CONFIRM", "targetHost": _HOST, "expiresAtMs": 1_794_412_800_000, "clientPublic": _CP, "installationName": "Work Phone"}

    def fake_request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append((method, dict(params or {})))
        return _status(pending) if method == "mobile.pair.status" else _CONFIRMED

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    yes = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", "--yes", "--json"])
    assert yes.exit_code == 0 and json.loads(yes.stdout)["installationName"] == "Work Phone"
    assert seen[-2:] == [("mobile.pair.status", {}), ("mobile.pair.confirm", {"clientPublic": _CP})]

    seen.clear()
    monkeypatch.setattr(get_services(), "_stdin_isatty", lambda: True)
    declined = CliRunner().invoke(_cli_root_app, ["mobile", "confirm"], input="n\n")
    assert declined.exit_code == 1 and "Work Phone" in declined.stderr
    assert [m for m, _ in seen] == ["mobile.pair.status"]

    accepted = CliRunner().invoke(_cli_root_app, ["mobile", "confirm"], input="y\n")
    assert accepted.exit_code == 0 and "Work Phone" in accepted.stdout
    assert seen[-1] == ("mobile.pair.confirm", {"clientPublic": _CP})

    seen.clear()
    monkeypatch.setattr(get_services(), "_stdin_isatty", lambda: False)
    piped = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", "--json"])
    assert piped.exit_code == 1 and json.loads(piped.stdout)["code"] == "CONFIRMATION_REQUIRED"
    assert [m for m, _ in seen] == ["mobile.pair.status"]

    for waiting in (None, {**pending, "clientPublic": None, "installationName": None}, {**pending, "status": "CONFIRMED"}):
        pending = waiting
        seen.clear()
        none = CliRunner().invoke(_cli_root_app, ["mobile", "confirm", "--yes", "--json"])
        assert none.exit_code == 1 and json.loads(none.stdout)["code"] == "TARGET_NOT_FOUND"
        assert [m for m, _ in seen] == ["mobile.pair.status"]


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
