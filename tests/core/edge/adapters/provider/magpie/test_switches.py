"""Deterministic tests for changes to Magpie providers and keys."""

import http.client
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.provider.magpie import admin, gateway
from mobe.core.edge.adapters.provider.magpie.accounts import MagpieAccounts
from mobe.core.edge.adapters.provider.magpie.admin import MagpieManagement
from mobe.core.edge.adapters.provider.magpie.gateway import Gateway
from mobe.core.edge.adapters.provider.magpie.grants import MagpieMutationPolicy, OwnedOrigin, provider_id
from mobe.core.runtime.ports import ModelProviderError

PINNED = "0.1.6098"
UNSEEN = "99.0.0-next"


@pytest.fixture
def policy(tmp_path):
    return MagpieMutationPolicy(tmp_path / "ledger.json")


def _row(ident="vendor", *, off=False, keys=(("k1", True), ("k2", True)), accounts=(("acct-1", True),), name=None):
    row = {
        "id": ident, "off": off, "headers": {"Authorization": "secret-header"},
        "keyList": [{"id": k, "on": on, "masked": "secret-mask"} for k, on in keys],
        "account": {"agent": "sub-agent", "logins": [{"user": u, "on": on, "token": "secret-token"} for u, on in accounts]},
    }
    return {**row, "name": name} if name is not None else row


class MockManagement:
    def __init__(self, rows=None, *, version=PINNED, handler=None):
        self.rows, self.version, self.handler, self.calls = ([_row()] if rows is None else deepcopy(rows)), version, handler, []

    def open_session(self, *, connect_only=False):
        return SimpleNamespace(version=self.version, request=self.request)

    def snapshot(self):
        return {"providers": deepcopy(self.rows), "gateway": {"status": "raw-internal"}}

    def request(self, path, body=None, *, connect_only=False):
        self.calls.append((path, deepcopy(body)))
        if self.handler is not None and (reply := self.handler(self, path, body)) is not None:
            return reply
        if path == "providers":
            return self.snapshot()
        target = next((r for r in self.rows if r["id"] == body["id"]), None)
        if target is None:
            raise ModelProviderError("target_not_found")
        if path.startswith("provider/"):
            target["off"] = path.endswith("/off")
        else:
            key = next((k for k in target.get("keyList", []) if k["id"] == body["ref"]), None)
            if key is None:
                raise ModelProviderError("target_not_found")
            key["on"] = path.endswith("/on")
        return self.snapshot()


@pytest.fixture
def fake_http(monkeypatch, tmp_path):
    def build(handler, receipt_factory=None):
        requests = []

        class Conn:
            def __init__(self, *_a, **_kw):
                self._next = None

            def request(self, method, path, body=None, headers=None):
                requests.append((method, path, body))
                self._next = handler(method, path, body)

            def getresponse(self):
                if isinstance(self._next, Exception):
                    raise self._next
                status, payload = self._next
                raw = json.dumps(payload).encode() if isinstance(payload, (dict, list)) else (payload.encode() if isinstance(payload, str) else payload)
                return SimpleNamespace(status=status, read=lambda n=-1: raw if n is None or n < 0 else raw[:n])

            def close(self):
                return None

        monkeypatch.setattr(gateway.http.client, "HTTPConnection", Conn)
        if receipt_factory is None:
            return requests
        p = tmp_path / "admin.json"
        p.write_text(json.dumps({"phase": "active", "name": "mobe-" + ("b" * 32), "secret": "mobe-admin-" + ("a" * 64)}))
        p.chmod(0o600)
        monkeypatch.setattr(admin, "discover", lambda *, require_receipt: receipt_factory())
        monkeypatch.setattr(admin, "command", lambda *a, **kw: pytest.fail("unexpected CLI"))
        provider = SimpleNamespace(directory=tmp_path, ready=lambda *, connect_only: (receipt_factory(), ()))
        return MagpieManagement(provider), requests

    return build


def test_permissions_catalog_and_guard_serialization(tmp_path):
    ledger_id = provider_id(OwnedOrigin("org-1", "grantor-1", "grant-1"))
    ledger, corrupt = tmp_path / "grants.json", tmp_path / "corrupt.json"
    ledger.write_text(json.dumps({"version": 1, "owned": [["org-1", "grantor-1", "grant-1"]]}))
    corrupt.write_text("{bad")
    ledger.chmod(0o600)
    corrupt.chmod(0o600)
    mgmt = MockManagement([_row("vendor"), _row(ledger_id, name=ledger_id), _row("mobe-grant-syn"), _row("ambig", name="MOBE-GRANT-x")])
    accounts = MagpieAccounts(mgmt, policy=MagpieMutationPolicy(ledger))
    by_id = {e["provider"]: e for e in accounts.catalog()["capabilities"]}
    assert by_id["vendor"]["canSetEnabled"] and all(k["canSetEnabled"] for k in by_id["vendor"]["keys"])
    assert all(not a["canSetEnabled"] for a in by_id["vendor"]["accounts"])
    for blocked in (ledger_id, "mobe-grant-syn", "ambig"):
        assert not by_id[blocked]["canSetEnabled"] and all(not x["canSetEnabled"] for x in (*by_id[blocked]["keys"], *by_id[blocked]["accounts"]))
    mgmt.calls.clear()
    with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
        MagpieAccounts(mgmt, policy=MagpieMutationPolicy(corrupt)).set_enabled(
            provider="vendor", scope="provider", enabled=False
        )
    for target, acct in ((ledger_id, accounts), ("mobe-grant-syn", accounts)):
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            acct.set_enabled(provider=target, scope="provider", enabled=False)
    assert mgmt.calls == []
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.set_enabled(provider="ambig", scope="key", keyId="k1", enabled=False)
    assert all(path == "providers" for path, _ in mgmt.calls)

    mgmt.calls.clear()
    lock, protected, held, release = Lock(), set(), Event(), Event()
    guarded = MagpieAccounts(mgmt, policy=SimpleNamespace(guard=lambda: lock, protected=lambda p: p in protected))

    def hold():
        with lock:
            held.set()
            assert release.wait(5)
            protected.add("vendor")

    with ThreadPoolExecutor(2) as pool:
        t1 = pool.submit(hold)
        assert held.wait(5)
        t2 = pool.submit(guarded.set_enabled, provider="vendor", scope="provider", enabled=False)
        release.set()
        t1.result(timeout=5)
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            t2.result(timeout=5)
    assert mgmt.calls == []


@pytest.mark.parametrize("version", [None, "", "0.1.4000", "0.1.6099", UNSEEN])
def test_every_version_offers_and_makes_changes(policy, version):
    def save(mgmt, path, body):
        if path == "provider/save":
            mgmt.rows[0].update(chosen=body["models"], unlisted=body["unlisted"])
            for model in mgmt.rows[0]["models"]:
                model["on"] = model["id"] in body["models"]
            return mgmt.snapshot()

    mgmt = MockManagement([_editable()], version=version, handler=save)
    port = MagpieAccounts(mgmt, policy=policy)
    cap = port.catalog()["capabilities"][0]
    assert cap["canSetEnabled"] and all(k["canSetEnabled"] for k in cap["keys"])
    target = {"provider": "vendor", "scope": "provider", "enabled": False}
    assert port.set_enabled(**target) == target
    settings = {"mode": "selected", "models": ["large"], "fallback": [], "unlisted": True}
    assert port.update_entry(**_update_args(port), action="save", settings=settings)["action"] == "save"


def test_a_missing_switch_field_sends_nothing(policy):
    for field, params in (
        ("provider", {"scope": "provider"}), ("key", {"scope": "key", "keyId": "k1"}),
    ):
        row = _row()
        del (row if field == "provider" else row["keyList"][0])["off" if field == "provider" else "on"]
        mgmt = MockManagement([row], version=UNSEEN)
        with pytest.raises(ModelProviderError, match="^change_unsupported$"):
            MagpieAccounts(mgmt, policy=policy).set_enabled("vendor", enabled=False, **params)
        assert mgmt.calls == [("providers", None)]


@pytest.mark.parametrize("scope", ["provider", "key"])
def test_missing_switch_state_does_not_block_another_provider(policy, scope):
    incomplete = _editable()
    if scope == "provider":
        del incomplete["off"]
        target = {"scope": "provider"}
    else:
        del incomplete["keyList"][0]["on"]
        target = {"scope": "key", "keyId": "first"}
    mgmt = MockManagement([incomplete, _row("other")])
    port = MagpieAccounts(mgmt, policy=policy)

    assert {row["provider"] for row in port.list_accounts()["providers"]} == {"vendor", "other"}
    catalog = port.catalog(include_directory=True)
    assert {row["provider"] for row in catalog["directory"]["providers"]} == {"vendor", "other"}
    caps = {row["provider"]: row for row in catalog["capabilities"]}
    incomplete_cap = caps["vendor"] if scope == "provider" else caps["vendor"]["keys"][0]
    assert not incomplete_cap["canSetEnabled"]
    assert caps["other"]["canSetEnabled"]
    with pytest.raises(ModelProviderError, match="^change_unsupported$"):
        port.set_enabled("vendor", enabled=False, **target)
    assert all(path == "providers" for path, _ in mgmt.calls)
    assert port.set_enabled("other", scope="provider", enabled=False)["enabled"] is False
    assert mgmt.rows[1]["off"] is True


@pytest.mark.parametrize(("field", "mode"), [
    ("chosen", "all"), ("fallback", "all"), ("unlisted", "all"), ("models", "all"),
    ("noModels", "usage"), ("bestInFamily", "best"), ("freeOnly", "free"),
])
def test_a_missing_edit_field_sends_nothing(policy, field, mode):
    row = _editable()
    row.update(noModels=False, bestInFamily=False, freeOnly=False)
    del row[field]
    mgmt = MockManagement([row], version=UNSEEN)
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="^change_unsupported$"):
        port.update_entry(**_update_args(port), action="save", settings={
            "mode": mode, "models": [], "fallback": [], "unlisted": True,
        })
    assert all(path == "providers" for path, _ in mgmt.calls)


@pytest.mark.parametrize("change", [{"id": "small", "images": True}, {"id": "small", "efforts": ["low"]}])
def test_a_missing_model_field_sends_nothing(policy, change):
    mgmt = MockManagement([_editable()], version=UNSEEN)
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="^change_unsupported$"):
        port.update_entry(**_update_args(port), action="save", settings={
            "mode": "all", "models": [], "fallback": [], "unlisted": False, "preferences": [change],
        })
    assert all(path == "providers" for path, _ in mgmt.calls)


_CUSTOM = {"label": "Sample", "protocol": "chat", "baseUrl": "https://sample/v1", "models": ["demo"]}
_SAVE = {"mode": "selected", "models": ["large"], "fallback": [], "unlisted": False}
_WRITES = {
    "switch": lambda port: port.set_enabled("vendor", scope="provider", enabled=False),
    "key": lambda port: port.set_enabled("vendor", scope="key", keyId="first", enabled=False),
    "save": lambda port: port.update_entry(**_update_args(port), action="save", settings=_SAVE),
    "remove": lambda port: port.update_entry(**_update_args(port), action="remove", confirm=True),
    "create": lambda port: port.update_entry("sample", action="create", custom=_CUSTOM),
}


@pytest.mark.parametrize("write", _WRITES)
@pytest.mark.parametrize(("reply", "expected"), [
    ((404, b'{"error":"this action is not in the management API"}'), "change_unsupported"),
    ((405, b"Method Not Allowed"), "outcome_unknown"),
    ((400, b"refused"), "request_refused"),
    ((200, b"<html>"), "outcome_unknown"),
    ((200, {"status": "ok"}), "outcome_unknown"),
    ((200, {"providers": [{"id": "vendor", "state": "new shape"}]}), "outcome_unknown"),
    ("unchanged", "outcome_unknown"),
])
def test_every_change_is_judged_by_what_magpie_answers(fake_http, policy, write, reply, expected):
    def handler(method, path, body):
        if path == "/":
            return 200, {"name": "magpie", "pid": 901, "version": PINNED}
        if method == "POST" and reply != "unchanged":
            return reply
        return 200, {"providers": [_editable()], "gateway": {}}

    mgmt, requests = fake_http(handler, lambda: Gateway("localhost", 3425, 901))
    with pytest.raises(ModelProviderError) as caught:
        _WRITES[write](MagpieAccounts(mgmt, policy=policy))
    assert caught.value.reason == expected
    assert sum(method == "POST" for method, _, _ in requests) == 1


def test_invalid_inputs_never_reach_magpie(policy):
    mgmt = MockManagement()
    for kwargs in (
        {"provider": "../bad", "scope": "provider", "enabled": False},
        {"provider": "a" * 129, "scope": "provider", "enabled": False},
        {"provider": "vendor", "scope": "provider", "enabled": 0},
        {"provider": "vendor", "scope": "provider", "enabled": False, "keyId": "k1"},
        {"provider": "vendor", "scope": "key", "enabled": False},
        {"provider": "vendor", "scope": "key", "enabled": False, "keyId": " \n"},
        {"provider": "vendor", "scope": "key", "enabled": False, "keyId": "k" * 513},
        {"provider": "vendor", "scope": "account", "enabled": False},
    ):
        with pytest.raises(ModelProviderError, match="^invalid_target$"):
            MagpieAccounts(mgmt, policy=policy).set_enabled(**kwargs)
    with pytest.raises(TypeError):
        MagpieAccounts(mgmt, policy=policy).set_enabled(provider="vendor", scope="account", accountId="acct-1", enabled=False)
    assert mgmt.calls == []


def test_switches_duplicate_click_disabled_parent_and_missing_target(policy):
    mgmt = MockManagement([_row("vendor", off=False, keys=(("k1", True), ("k2", True)))])
    accounts = MagpieAccounts(mgmt, policy=policy)
    for params, path, body in (
        ({"provider": "vendor", "scope": "provider", "enabled": False}, "provider/off", {"id": "vendor"}),
        ({"provider": "vendor", "scope": "key", "keyId": "k1", "enabled": False}, "keys/off", {"id": "vendor", "ref": "k1", "hours": 0}),
        ({"provider": "vendor", "scope": "key", "keyId": "k1", "enabled": True}, "keys/on", {"id": "vendor", "ref": "k1"}),
        ({"provider": "vendor", "scope": "provider", "enabled": True}, "provider/on", {"id": "vendor"}),
    ):
        mgmt.calls.clear()
        assert accounts.set_enabled(**params) == accounts.set_enabled(**params) == params
        assert mgmt.calls == [("providers", None), (path, body), ("providers", None), ("providers", None)]
    mgmt.calls.clear()
    for missing in ({"provider": "absent", "scope": "provider", "enabled": False}, {"provider": "vendor", "scope": "key", "keyId": "x", "enabled": False}):
        with pytest.raises(ModelProviderError, match="^target_not_found$"):
            accounts.set_enabled(**missing)
    assert all(path == "providers" for path, _ in mgmt.calls)


@pytest.mark.parametrize(("phase", "field", "value", "expected"), [
    ("before_write", "pid", 402, "gateway_identity"),
    ("before_write", "port", 3426, "gateway_identity"),
    ("before_write", "version", "0.1.6097", "gateway_identity"),
    ("before_write", "name", "other", "gateway_identity"),
    ("readback", "pid", 402, "outcome_unknown"),
    ("readback", "version", "0.1.6099", "outcome_unknown"),
])
def test_changed_gateway_identity(fake_http, phase, field, value, expected, policy):
    rows, state, reads = [_row("vendor")], {"pid": 401, "port": 3425, "version": PINNED, "name": "magpie"}, [0]

    def handler(method, path, body):
        if path == "/":
            return 200, {"name": state["name"], "pid": state["pid"], "version": state["version"]}
        if path == "/v1/magpie/admin/providers":
            reads[0] += 1
            if phase == "before_write" and reads[0] == 2:
                state[field] = value
            return 200, {"providers": deepcopy(rows), "gateway": {}}
        rows[0]["off"] = True
        if phase == "readback":
            state[field] = value
        return 200, {"providers": deepcopy(rows), "gateway": {}}

    mgmt, requests = fake_http(handler, lambda: Gateway("localhost", state["port"], state["pid"]))
    with pytest.raises(ModelProviderError, match=f"^{expected}$"):
        MagpieAccounts(mgmt, policy=policy).set_enabled(provider="vendor", scope="provider", enabled=False)
    assert phase != "before_write" or not any(m == "POST" for m, _, _ in requests)
    fake_http(lambda *_: (404, b"unrelated"))
    with pytest.raises(ModelProviderError, match="^gateway_identity$"):
        Gateway("localhost", 3425, 100).verify()


@pytest.mark.parametrize(("stage", "reply", "expected"), [
    ("write", (204, b"raw-secret"), "outcome_unknown"),
    ("write", (500, b"raw-secret"), "outcome_unknown"),
    ("write", (400, b"raw-secret"), "request_refused"),
    ("write", (401, b"raw-secret"), "authorization_rejected"),
    ("write", (404, b"raw-secret"), "change_unsupported"),
    ("write", http.client.RemoteDisconnected("lost"), "outcome_unknown"),
    ("write", TimeoutError("timeout"), "outcome_unknown"),
    ("write", (200, b"{truncated"), "outcome_unknown"),
    ("write", (200, {"status": "ok"}), "outcome_unknown"),
    ("write", (200, {"providers": [], "fileError": "/private/path"}), "outcome_unknown"),
    ("readback", ConnectionRefusedError("offline"), "outcome_unknown"),
    ("readback", (500, b"raw-secret"), "outcome_unknown"),
    ("readback", (200, {"providers": []}), "outcome_unknown"),
    ("readback", (200, {"providers": [_row("vendor", off="yes")]}), "outcome_unknown"),
])
def test_raw_status_and_lost_replies(fake_http, stage, reply, expected, policy):
    rows, wrote = [_row("vendor")], [False]

    def handler(method, path, body):
        if path == "/":
            return 200, {"name": "magpie", "pid": 601, "version": PINNED}
        if path == "/v1/magpie/admin/providers":
            return reply if (stage == "readback" and wrote[0]) else (200, {"providers": deepcopy(rows), "gateway": {}})
        wrote[0] = True
        if stage == "write":
            return reply
        rows[0]["off"] = True
        return 200, {"providers": deepcopy(rows), "gateway": {}}

    mgmt, _ = fake_http(handler, lambda: Gateway("localhost", 3425, 601))
    with pytest.raises(ModelProviderError) as caught:
        MagpieAccounts(mgmt, policy=policy).set_enabled(provider="vendor", scope="provider", enabled=False)
    assert caught.value.reason == expected and caught.value.gateway_status is None
    assert "secret" not in str(caught.value) and "/private" not in str(caught.value)


@pytest.mark.parametrize("scope", ["provider", "key"])
@pytest.mark.parametrize("missing_at", ["reply", "readback", None])
def test_disabling_requires_switch_state_in_reply_and_readback(policy, scope, missing_at):
    path = "provider/off" if scope == "provider" else "keys/off"
    field = "off" if scope == "provider" else "on"
    key = {"keyId": "k1"} if scope == "key" else {}
    wrote = False

    def target(row):
        return row if scope == "provider" else row["keyList"][0]

    def reply(mgmt, action, body):
        nonlocal wrote
        if action == path:
            target(mgmt.rows[0])[field] = scope == "provider"
            wrote = True
            stage = "reply"
        else:
            assert action == "providers"
            stage = "readback" if wrote else "before"
        state = mgmt.snapshot()
        if stage == missing_at:
            del target(state["providers"][0])[field]
        return state

    mgmt = MockManagement(handler=reply)
    port = MagpieAccounts(mgmt, policy=policy)
    if missing_at is None:
        assert port.set_enabled("vendor", scope=scope, enabled=False, **key) == {
            "provider": "vendor", "scope": scope, "enabled": False, **key,
        }
    else:
        with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
            port.set_enabled("vendor", scope=scope, enabled=False, **key)
    assert wrote
    assert sum(action == path for action, _ in mgmt.calls) == 1


def test_last_key_in_use_and_cross_target_mismatches(fake_http, policy):
    rows = [_row("vendor", keys=(("k1", True),))]

    def last_key_handler(method, path, body):
        if path == "/":
            return 200, {"name": "magpie", "pid": 701, "version": PINNED}
        if path == "/v1/magpie/admin/providers":
            return 200, {"providers": deepcopy(rows), "gateway": {}}
        assert path == "/v1/magpie/admin/keys/off" and json.loads(body) == {"id": "vendor", "ref": "k1", "hours": 0}
        return 400, b"cannot turn off k1: that's the only key in use\n"

    mgmt, requests = fake_http(last_key_handler, lambda: Gateway("localhost", 3425, 701))
    with pytest.raises(ModelProviderError) as caught:
        MagpieAccounts(mgmt, policy=policy).set_enabled(provider="vendor", scope="key", keyId="k1", enabled=False)
    assert caught.value.reason == "last_key_in_use" and "only key in use" not in str(caught.value)
    assert [p for _, p, _ in requests if p.startswith("/v1/magpie/admin/")][-1] == "/v1/magpie/admin/keys/off"
    with pytest.raises(ModelProviderError, match="^target_not_found$"):
        MagpieAccounts(MockManagement([_row("alpha", keys=(), accounts=(("k1", False),))]), policy=policy).set_enabled(provider="alpha", scope="key", keyId="k1", enabled=False)
    for case, params in (
        ("other_and_sibling", {"provider": "alpha", "scope": "key", "keyId": "k1", "enabled": False}),
        ("parent_for_key", {"provider": "alpha", "scope": "key", "keyId": "k1", "enabled": False}),
        ("stale_readback", {"provider": "alpha", "scope": "provider", "enabled": False}),
    ):
        wrote = [False]

        def mismatch_handler(mgr, path, body, case=case, wrote=wrote):
            if case == "other_and_sibling" and path == "keys/off":
                mgr.rows[1]["keyList"][0]["on"] = mgr.rows[0]["keyList"][1]["on"] = False
                return mgr.snapshot()
            if case == "parent_for_key" and path == "keys/off":
                mgr.rows[0]["off"] = True
                return mgr.snapshot()
            if case == "stale_readback" and path == "provider/off":
                wrote[0] = True
                return {"providers": [_row("alpha", off=True), _row("beta", off=True, keys=(("k1", False),))]}
            return mgr.snapshot() if (case == "stale_readback" and path == "providers" and wrote[0]) else None

        with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
            MagpieAccounts(MockManagement([_row("alpha"), _row("beta", off=True, keys=(("k1", False),))], handler=mismatch_handler), policy=policy).set_enabled(**params)


def _editable():
    return {
        "id": "vendor", "name": "Example", "off": False, "ready": True,
        "chat": "synthetic", "chosen": ["small"], "unlisted": False,
        "models": [{"id": "small", "on": True}, {"id": "large", "on": False}],
        "fallback": [], "keyList": [{"id": "first", "on": True, "masked": "private"}],
    }


def _update_args(port):
    row = port.catalog(include_directory=True)["directory"]["providers"][0]
    return {"provider": row["provider"], "expectedRevision": row["revision"]}


def test_reordering_fallback_preserves_best_mode_and_existing_picks(policy):
    def save(mgmt, path, body):
        if path == "provider/save":
            row = mgmt.rows[0]
            row.update(fallback=body["fallback"])
            if "models" in body:
                row["chosen"] = body["models"]
            if "bestInFamily" in body:
                row["bestInFamily"] = body["bestInFamily"]
            return mgmt.snapshot()

    chosen = ["small", "large"]
    row = _editable()
    row.update(bestInFamily=True, chosen=chosen, fallback=["vendor/small", "vendor/large"])
    mgmt = MockManagement([row], version=UNSEEN, handler=save)
    port = MagpieAccounts(mgmt, policy=policy)
    fallback = ["vendor/large", "vendor/small"]
    settings = {"mode": "best", "models": chosen, "fallback": fallback, "unlisted": False}

    assert port.update_entry(**_update_args(port), action="save", settings=settings)["action"] == "save"
    saved = port.catalog(include_directory=True)["directory"]["providers"][0]
    assert (saved["mode"], saved["selected"], saved["fallback"]) == ("best", chosen, fallback)


@pytest.mark.parametrize("off_at", ["reply", "readback"])
def test_selected_model_still_off_leaves_save_unconfirmed(policy, off_at):
    def save(mgmt, path, body):
        row = mgmt.rows[0]
        if path == "provider/save":
            row["chosen"] = body["models"]
            if off_at == "readback":
                row["models"][0]["on"] = False
                row["models"][1]["on"] = True
            return mgmt.snapshot()
        if path == "providers" and row["chosen"] == ["large"]:
            row["models"][1].update(on=False, noAPI=True)
            return mgmt.snapshot()

    row = _editable()
    if off_at == "reply":
        row["models"][1]["noAPI"] = True
    mgmt = MockManagement([row], handler=save)
    port = MagpieAccounts(mgmt, policy=policy)
    args = _update_args(port)

    with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
        port.update_entry(**args, action="save", settings=_SAVE)
    assert mgmt.rows[0]["chosen"] == ["large"]
    assert mgmt.rows[0]["models"][1]["on"] is False
    assert sum(path == "provider/save" for path, _ in mgmt.calls) == 1


@pytest.mark.parametrize("given", [True, False])
def test_model_effort_selection_restores_reasoning_and_image_defaults(policy, given):
    def handle(mgmt, path, body):
        if path != "provider/save":
            return None
        assert body["modelPrefs"]["small"] == {
            "name": "", "reasonless": False, "efforts": ["high"], "ownImages": True,
        }
        model = mgmt.rows[0]["models"][0]
        model.update(name=model.pop("default"), reasonless=False, kept=["high"], imageSet=False, images=False)
        return mgmt.snapshot()

    row = _editable()
    row["models"][0].update(
        name="Short", default="Small", images=True, imageSet=True, efforts=["low", "high"], given=given, reasonless=True,
    )
    mgmt = MockManagement([row], handler=handle)
    port = MagpieAccounts(mgmt, policy=policy)
    args = _update_args(port)
    prefs = {"id": "small", "name": "", "resetImages": True, "efforts": ["high"]}
    settings = {"mode": "selected", "models": ["small"], "fallback": [], "unlisted": False, "preferences": [prefs]}
    assert port.update_entry(**args, action="save", settings=settings)["action"] == "save"
    with pytest.raises(ModelProviderError, match="stale_directory"):
        port.update_entry(**args, action="save", settings=settings)


def test_model_preferences_use_one_save_preserve_other_outputs_and_check_observed_values(policy):
    def handle(mgmt, path, body):
        if path != "provider/save":
            return None
        assert body["modelPrefs"] == {"small": {"name": "Brief", "images": True, "efforts": ["high"]}}
        assert body["outputs"] == {"large": 48, "small": 128}
        first = mgmt.rows[0]
        first["outputs"] = body["outputs"]
        first["models"][0].update(name="Brief", default="Small", images=True, imageSet=True, kept=["high"], output=128)
        reply = mgmt.snapshot()
        first["models"][0]["kept"] = ["low"]
        return reply

    row = _editable()
    row["outputs"] = {"large": 48}
    row["models"][0].update(name="Small", images=False, efforts=["low", "high"])
    mgmt = MockManagement([row], handler=handle)
    port = MagpieAccounts(mgmt, policy=policy)
    model = port.catalog(include_directory=True)["directory"]["providers"][0]["models"][0]
    assert model["selectedEfforts"] == ["low", "high"]
    prefs = {"id": "small", "name": "Brief", "images": True, "efforts": ["high"], "output": 128}
    settings = {"mode": "selected", "models": ["small"], "fallback": [], "unlisted": False, "preferences": [prefs]}
    with pytest.raises(ModelProviderError, match="outcome_unknown"):
        port.update_entry(**_update_args(port), action="save", settings=settings)
    assert sum(path == "provider/save" for path, _ in mgmt.calls) == 1


@pytest.mark.parametrize("change", [
    {"id": "absent", "output": 1}, {"id": "small", "output": False}, {"id": "small", "headers": {}},
    {"id": "small", "efforts": ["unsupported"]}, {"id": "small", "name": "  "}, {"id": "small", "images": 0},
])
def test_model_preferences_reject_invalid_or_unlisted_changes_before_writing(policy, change):
    row = _editable()
    row["models"][0]["efforts"] = ["low"]
    mgmt = MockManagement([row])
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="invalid_target"):
        port.update_entry(**_update_args(port), action="save", settings={
            "mode": "all", "models": [], "fallback": [], "unlisted": False, "preferences": [change],
        })
    assert all(path == "providers" for path, _ in mgmt.calls)


def test_settings_save_preserves_auth_and_checks_the_ordered_readback(policy):
    def handle(mgmt, path, body):
        if path == "provider/save":
            assert body["models"] == ["large"]
            assert body["fallback"] == ["other/demo", "vendor/small"]
            assert body["chat"] == mgmt.rows[0]["chat"]
            assert body["contexts"] == {"*": 4096, "large": 16384}
            mgmt.rows[0]["contexts"] = body["contexts"]
            assert not {"headers", "key", "keyList", "account", "keys"}.intersection(body)
            mgmt.rows[0].update(chosen=body["models"], fallback=body["fallback"], unlisted=body["unlisted"])
            for item in mgmt.rows[0]["models"]:
                item["on"] = item["id"] in body["models"]
            return mgmt.snapshot()

    other = {"id": "other", "off": False, "ready": True, "models": [{"id": "demo", "on": True}]}
    mgmt = MockManagement([_editable(), other], handler=handle)
    mgmt.rows[0]["contexts"] = {"*": 4096}
    port = MagpieAccounts(mgmt, policy=policy)
    args = _update_args(port)
    settings = {
        "mode": "selected", "models": ["large"], "unlisted": True,
        "fallback": ["other/demo", "vendor/small"],
        "windows": [{"id": "large", "tokens": 16384}],
    }
    assert port.update_entry(**args, action="save", settings=settings) == {"provider": "vendor", "action": "save"}
    assert [path for path, _ in mgmt.calls] == ["providers", "providers", "provider/save", "providers"]
    with pytest.raises(ModelProviderError, match="stale_directory"):
        port.update_entry(**args, action="remove", confirm=True)
    assert all(path != "provider/delete" for path, _ in mgmt.calls)


def test_directory_update_refuses_uncertain_targets_and_missing_confirmation(policy):
    mgmt = MockManagement([_editable()])
    port = MagpieAccounts(mgmt, policy=policy)
    args = _update_args(port)
    with pytest.raises(ModelProviderError, match="invalid_target"):
        port.update_entry(**args, action="remove")
    for key, value in (("headers", {"Authorization": "private"}), ("clientKey", "private")):
        mgmt.rows[0][key] = value
        row = port.catalog(include_directory=True)["directory"]["providers"][0]
        assert not row["canEditModels"] and "private" not in json.dumps(row)
        with pytest.raises(ModelProviderError, match="edit_unavailable"):
            port.update_entry(**_update_args(port), action="save", settings={
                "mode": "all", "models": [], "unlisted": False, "fallback": [],
            })
        del mgmt.rows[0][key]
    mgmt.rows[0]["name"] = "MOBE-GRANT-x"
    with pytest.raises(ModelProviderError, match="managed_provider"):
        port.update_entry(**args, action="remove", confirm=True)
    assert all(path == "providers" for path, _ in mgmt.calls)


def test_remove_requires_absence_in_both_reply_and_fresh_read(policy):
    def handle(mgmt, path, body):
        if path == "provider/delete":
            assert body == {"id": "vendor"}
            return {"providers": []}

    mgmt = MockManagement([_editable()], handler=handle)
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="outcome_unknown"):
        port.update_entry(**_update_args(port), action="remove", confirm=True)
    assert sum(path == "provider/delete" for path, _ in mgmt.calls) == 1


def test_custom_creation_is_new_only_and_never_returns_the_request(policy):
    def save(mgmt, path, body):
        if path == "provider/save":
            assert body["new"] is True and body["id"] == "sample"
            assert body["baseAPI"] == "chat" and body["models"] == ["demo"]
            mgmt.rows.append({
                "id": "sample", "name": "Sample", "off": False, "chat": body["chat"], "chosen": body["models"],
            })
            return mgmt.snapshot()

    mgmt = MockManagement([], handler=save)
    port = MagpieAccounts(mgmt, policy=policy)
    label = "Sample"
    custom = {"label": label, "protocol": "chat", "baseUrl": f"https://{label.lower()}/v1", "models": ["demo"]}
    assert port.update_entry("sample", action="create", custom=custom) == {"provider": "sample", "action": "create"}
    with pytest.raises(ModelProviderError, match="already_configured"):
        port.update_entry("sample", action="create", custom=custom)
    assert sum(path == "provider/save" for path, _ in mgmt.calls) == 1


@pytest.mark.parametrize("changed", ["address", "models", "lost-provider"])
def test_custom_creation_requires_matching_model_and_address_readback(policy, changed):
    label = "Sample"
    custom = {"label": label, "protocol": "chat", "baseUrl": f"https://{label.lower()}/v1", "models": ["demo"]}

    def handle(mgmt, path, body):
        if path != "provider/save":
            return None
        mgmt.rows.append({
            "id": "sample", "name": label, "off": False, "chat": body["chat"], "chosen": body["models"],
        })
        reply = deepcopy(mgmt.snapshot())
        if changed == "address":
            mgmt.rows[-1]["chat"] += "/other"
        elif changed == "models":
            mgmt.rows[-1]["chosen"] = ["other"]
        else:
            mgmt.rows.pop(0)
        return reply

    mgmt = MockManagement([_editable()], handler=handle)
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="outcome_unknown"):
        port.update_entry("sample", action="create", custom=custom)
    assert sum(path == "provider/save" for path, _ in mgmt.calls) == 1


@pytest.mark.parametrize("url", ["file:///tmp/no", "https://a@b", "https://", "https://a?k", "http://remote"])
def test_custom_invalid_endpoint_never_sends_a_management_request(policy, url):
    mgmt = MockManagement([])
    port = MagpieAccounts(mgmt, policy=policy)
    with pytest.raises(ModelProviderError, match="invalid_target"):
        port.update_entry("sample", action="create", custom={
            "label": "Sample", "protocol": "chat", "baseUrl": url, "models": [],
        })
    assert not mgmt.calls


@pytest.mark.parametrize(("reply", "reason", "detail"), [
    (TimeoutError("timed out"), "gateway_response", "timeout"),
    ((200, {"providers": [], "gateway": {}, "fileError": "x"}), "gateway_response", "directory_file_error"),
    ((401, b"raw-secret"), "authorization_rejected", None),
])
def test_picker_reads_keep_the_failed_step_through_the_admin_session(fake_http, policy, reply, reason, detail):
    calls = []

    def handler(method, path, body):
        if path == "/":
            return 200, {"name": "magpie", "pid": 801, "version": PINNED}
        calls.append(path)
        if len(calls) == 1:
            return 200, {"providers": [], "gateway": {}}
        return reply

    mgmt, _ = fake_http(handler, lambda: Gateway("localhost", 3425, 801))
    with pytest.raises(ModelProviderError) as caught:
        MagpieAccounts(mgmt, policy=policy).model_choices("codex")
    assert (caught.value.reason, caught.value.detail) == (reason, detail)
    assert calls == ["/v1/magpie/admin/providers"] * 2
