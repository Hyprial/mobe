import inspect
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from unittest.mock import Mock

import pytest

from mobe.core.app import composition
from mobe.core.edge.adapters.provider.magpie import grants as magpie_grants
from mobe.core.edge.adapters.provider.magpie.grants import MagpieGrantGateways, MagpieGrantProviders, provider_id
from mobe.core.edge.adapters.provider.magpie.interface import MagpieMutationPolicy
from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import (
    link_directory,
    private_metadata_violation,
    unlink_directory_link,
    write_private_file_atomic,
)

ORIGIN = ServiceGrantOrigin("org-a", "grantor-b", "grant-c")
PID = provider_id(ORIGIN)
MAPPING = {"loopbackHost": "127.0.0.1", "actualPort": 41000, "generation": 3}
CHAT = "http://127.0.0.1:41000/v1"


def owned(chat=CHAT, **changes):
    row = {"id": PID, "name": PID, "preset": "", "chat": chat, "off": False, "keyList": []}
    row.update(changes)
    return row


class Management:
    def __init__(self, *rows):
        self.rows = [deepcopy(row) for row in rows]
        self.calls = []
        self.save_result = None
        self.delete_keeps = False

    def state(self):
        return {"providers": deepcopy(self.rows), "presets": []}

    def request(self, path, body=None):
        self.calls.append((path, deepcopy(body)))
        if path == "providers":
            return self.state()
        if path == "provider/save":
            if self.save_result is not None:
                return self.save_result
            row = {"id": body["id"], "name": body["name"], "preset": "", "chat": body["chat"], "off": False, "keyList": []}
            self.rows = [r for r in self.rows if r["id"] != body["id"]] + [row]
            return self.state()
        assert path == "provider/delete"
        if not self.delete_keeps:
            self.rows = [r for r in self.rows if r["id"] != body["id"]]
        return self.state()


def test_id_comes_from_the_whole_origin_not_a_display_name():
    assert PID == provider_id(ServiceGrantOrigin("org-a", "grantor-b", "grant-c"))
    others = {
        provider_id(ServiceGrantOrigin("org-x", "grantor-b", "grant-c")),
        provider_id(ServiceGrantOrigin("org-a", "grantor-x", "grant-c")),
        provider_id(ServiceGrantOrigin("org-a", "grantor-b", "grant-x")),
        provider_id(ServiceGrantOrigin("org-agrantor-b", "", "grant-c")),
        provider_id(ServiceGrantOrigin("org-a", "grantor-bgrant-c", "")),
    }
    assert PID not in others and len(others) == 5
    assert PID.startswith("mobe-grant-") and PID == PID.lower()
    assert set(PID) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_absent_provider_is_created_keyless_at_the_mapping():
    management = Management({"id": "vendor", "name": "Vendor", "preset": "vendor", "chat": "", "off": False, "keyList": [{"id": "k"}]})
    receipt = MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)
    assert receipt == {"providerId": PID, "state": "ready"}
    assert management.calls == [
        ("providers", None),
        ("provider/save", {"id": PID, "name": PID, "chat": CHAT, "new": True}),
    ]


def test_same_mapping_again_writes_nothing():
    management = Management(owned())
    receipt = MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)
    assert receipt == {"providerId": PID, "state": "ready"}
    assert management.calls == [("providers", None)]


def test_port_change_updates_the_owned_provider_in_place():
    management = Management(owned("http://127.0.0.1:40000/v1"))
    MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)
    assert management.calls == [
        ("providers", None),
        ("provider/save", {"id": PID, "name": PID, "chat": CHAT}),
    ]
    assert management.rows == [owned()]


@pytest.mark.parametrize(
    "row",
    [
        owned(name="My provider"),
        owned(preset="deepseek"),
        owned(keyList=[{"id": "k", "on": True}]),
        owned("https://api.example.test/v1"),
        owned("http://127.0.0.1:40000/v2"),
        owned("http://192.168.1.2:40000/v1"),
        owned(None),
    ],
    ids=["renamed", "preset", "key", "remote", "path", "lan", "no-chat"],
)
def test_edited_or_foreign_provider_is_a_conflict_and_left_alone(row):
    management = Management(row)
    providers = MagpieGrantProviders(management)
    with pytest.raises(ModelProviderError, match="^conflict$"):
        providers.apply_granted_provider(ORIGIN, MAPPING)
    with pytest.raises(ModelProviderError, match="^conflict$"):
        providers.withdraw(ORIGIN)
    assert [path for path, _ in management.calls] == ["providers", "providers"]
    assert management.rows == [row]


def test_another_provider_holding_the_name_is_a_conflict():
    row = {"id": "user-own", "name": PID, "preset": "", "chat": CHAT, "off": False, "keyList": []}
    management = Management(row)
    with pytest.raises(ModelProviderError, match="^conflict$"):
        MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)
    assert management.calls == [("providers", None)]


OTHER = {"id": "other", "name": "Other", "preset": "", "chat": "", "off": False, "keyList": []}


@pytest.mark.parametrize(
    "before",
    [[], [owned("http://127.0.0.1:40000/v1")]],
    ids=["create", "update"],
)
@pytest.mark.parametrize(
    "result",
    [
        {"providers": [owned(id=PID + "-2")]},
        {"providers": [owned("http://127.0.0.1:40000/v1")]},
        {"providers": [owned("http://127.0.0.1:40000/v1", name="Edited")]},
        {"providers": [owned(name="Edited")]},
        {"providers": [owned(), OTHER]},
        {"providers": []},
        {"providers": None},
        {"providers": [owned()], "fileError": "x"},
    ],
    ids=["renamed-id", "stale-chat", "stale-edited", "edited", "extra-row", "missing", "malformed", "partial"],
)
def test_save_that_does_not_read_back_as_ours_is_unknown(before, result):
    management = Management(*before)
    management.save_result = result
    with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
        MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)


def test_partial_catalog_is_not_read_as_absence():
    management = Management()
    management.request = lambda path, body=None: {"providers": [], "fileError": "x"}
    with pytest.raises(ModelProviderError, match="^gateway_response$"):
        MagpieGrantProviders(management).apply_granted_provider(ORIGIN, MAPPING)


def test_withdraw_deletes_the_owned_provider_and_reads_back():
    management = Management(owned(), {"id": "vendor", "name": "Vendor", "preset": "vendor", "chat": "", "off": False, "keyList": []})
    receipt = MagpieGrantProviders(management).withdraw(ORIGIN)
    assert receipt == {"providerId": PID, "state": "removed"}
    assert management.calls == [("providers", None), ("provider/delete", {"id": PID})]
    assert [row["id"] for row in management.rows] == ["vendor"]


def test_withdraw_of_an_absent_provider_writes_nothing():
    management = Management()
    assert MagpieGrantProviders(management).withdraw(ORIGIN) == {"providerId": PID, "state": "removed"}
    assert management.calls == [("providers", None)]


def test_withdraw_that_still_lists_the_provider_is_unknown():
    management = Management(owned())
    management.delete_keeps = True
    with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
        MagpieGrantProviders(management).withdraw(ORIGIN)


@pytest.mark.parametrize("result", [{"providers": None}, {"providers": [], "fileError": "x"}], ids=["malformed", "partial"])
def test_withdraw_without_a_readable_answer_is_unknown(result):
    management = Management(owned())
    original = management.request
    management.request = lambda path, body=None: result if path == "provider/delete" else original(path, body)
    with pytest.raises(ModelProviderError, match="^outcome_unknown$"):
        MagpieGrantProviders(management).withdraw(ORIGIN)


KEY = ("org-a", "grantor-b", "grant-c")


def ledger_rows(path):
    return json.loads(path.read_text())["owned"] if path.exists() else None


def test_grant_gateways_require_injected_policy(tmp_path):
    policy = inspect.signature(MagpieGrantGateways).parameters["policy"]
    assert policy.kind is inspect.Parameter.KEYWORD_ONLY
    assert policy.default is inspect.Parameter.empty
    ledger = tmp_path / "state" / "gateway-ledger.json"
    with pytest.raises(TypeError):
        inspect.signature(MagpieGrantGateways).bind(Management(), ledger)
    with pytest.raises(TypeError, match="policy is required"):
        MagpieGrantGateways(Management(), ledger, policy=None)


def gateways(management, tmp_path):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    return MagpieGrantGateways(management, ledger, policy=MagpieMutationPolicy(ledger))


def never_held(origin):
    raise AssertionError(f"held asked for {origin}")


def test_ownership_is_recorded_before_the_provider_is_saved(tmp_path):
    management = Management()
    ledger = tmp_path / "state" / "gateway-ledger.json"
    original = management.request

    def request(path, body=None):
        if path == "provider/save":
            assert ledger_rows(ledger) == [list(KEY)]
        return original(path, body)

    management.request = request
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "ready"}
    assert management.rows == [owned()]
    assert ledger_rows(ledger) == [list(KEY)]
    assert private_metadata_violation(ledger, ledger.stat(), mode=0o600) is None


def test_ledger_that_cannot_be_opened_applies_nothing(tmp_path):
    management = Management()
    (tmp_path / "state").write_text("not a directory")
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "unavailable"}
    assert management.calls == []


def test_ledger_that_cannot_be_written_applies_nothing(tmp_path, monkeypatch):
    management = Management()
    ledger = tmp_path / "state" / "gateway-ledger.json"
    writes = []

    def refuse(path, data):
        writes.append(path)
        raise PermissionError(path)

    monkeypatch.setattr("mobe.core.edge.adapters.provider.magpie.grants.write_private_file_atomic", refuse)
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "unavailable"}
    assert writes == [ledger]
    assert management.calls == []
    assert not ledger.exists()


@pytest.mark.parametrize(
    "text",
    ["{", "[]", '{"version": 2, "owned": []}', '{"version": 1, "owned": [["a", "b"]]}', '{"version": 1, "owned": [["a", "b", 3]]}', '{"version": 1}'],
    ids=["broken", "list", "version", "short-row", "number", "no-rows"],
)
def test_unreadable_ledger_touches_nothing(tmp_path, text):
    management = Management(owned())
    ledger = tmp_path / "state" / "gateway-ledger.json"
    ledger.parent.mkdir(mode=0o700)
    ledger.write_text(text)
    ledger.chmod(0o600)
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "unavailable"}
    assert gateways(management, tmp_path).reconcile({}, never_held) == {}
    assert management.calls == []
    assert ledger.read_text() == text


def test_nothing_wanted_and_nothing_owned_asks_nothing(tmp_path):
    management = Management(owned())
    assert gateways(management, tmp_path).reconcile({}, never_held) == {}
    assert management.calls == []
    assert not (tmp_path / "state").exists()


def test_a_pending_mapping_deactivates_the_owned_provider(tmp_path):
    management = Management()
    first = gateways(management, tmp_path)
    first.reconcile({ORIGIN: MAPPING}, never_held)
    assert first.reconcile({ORIGIN: "pending"}, never_held) == {KEY: "pending"}
    assert management.rows == []
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == []
    management.calls.clear()
    assert first.reconcile({ORIGIN: "pending"}, never_held) == {KEY: "pending"}
    assert management.calls == []


def test_after_a_restart_a_grant_no_longer_wanted_is_withdrawn(tmp_path):
    management = Management()
    gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held)
    asked = []

    def held(origin):
        asked.append((origin.org, origin.grantor, origin.grant_id))
        return False

    assert gateways(management, tmp_path).reconcile({}, held) == {KEY: "removed"}
    assert asked == [KEY]
    assert management.rows == []
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == []


def test_a_grant_that_cannot_be_read_now_keeps_its_provider(tmp_path):
    management = Management()
    gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held)
    management.calls.clear()
    assert gateways(management, tmp_path).reconcile({}, lambda origin: True) == {KEY: "held"}
    assert management.calls == []
    assert management.rows == [owned()]
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == [list(KEY)]


def test_a_withdrawal_that_does_not_read_back_stays_pending_and_is_retried(tmp_path):
    management = Management()
    gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held)
    management.delete_keeps = True
    assert gateways(management, tmp_path).reconcile({}, lambda origin: False) == {KEY: "withdrawing"}
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == [list(KEY)]
    management.delete_keeps = False
    assert gateways(management, tmp_path).reconcile({}, lambda origin: False) == {KEY: "removed"}
    assert management.rows == []


def test_a_deactivation_that_does_not_read_back_keeps_ownership(tmp_path):
    management = Management()
    gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held)
    management.delete_keeps = True
    assert gateways(management, tmp_path).reconcile({ORIGIN: "pending"}, never_held) == {KEY: "withdrawing"}
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == [list(KEY)]


def test_an_edited_provider_is_released_not_deleted(tmp_path):
    management = Management()
    gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held)
    management.rows = [owned(name="Mine now")]
    assert gateways(management, tmp_path).reconcile({}, lambda origin: False) == {KEY: "conflict"}
    assert management.rows == [owned(name="Mine now")]
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == []


def test_a_foreign_provider_under_our_id_is_never_claimed(tmp_path):
    management = Management(owned(name="Mine"))
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "conflict"}
    assert management.rows == [owned(name="Mine")]
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == []
    assert gateways(management, tmp_path).reconcile({}, never_held) == {}


def test_an_unknown_save_keeps_ownership_for_the_next_pass(tmp_path):
    management = Management()
    management.save_result = {"providers": None}
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "unavailable"}
    assert ledger_rows(tmp_path / "state" / "gateway-ledger.json") == [list(KEY)]
    management.save_result = None
    assert gateways(management, tmp_path).reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "ready"}
    assert management.rows == [owned()]


class LockSpy:
    def __init__(self):
        self.depth = 0
        self.events = []

    def __enter__(self):
        self.depth += 1
        self.events.append("enter")
        return self

    def __exit__(self, *_):
        self.events.append("exit")
        self.depth -= 1
        return False


def test_policy_protects_owned_and_reserved_names_without_claiming_unrecorded_rows(tmp_path):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    policy = MagpieMutationPolicy(ledger)
    assert not policy.protected("vendor")
    for name in (PID, "mobe-grant-unrecorded", "MOBE-GRANT-mixed"):
        assert policy.protected(name)

    management = Management(owned())
    assert MagpieGrantGateways(management, ledger, policy=policy).reconcile({}, never_held) == {}
    assert management.calls == [] and management.rows == [owned()]

    management = Management()
    gate = MagpieGrantGateways(management, ledger, policy=policy)
    assert gate.reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "ready"}
    assert policy.protected(PID) and policy.protected("mobe-grant-other") and not policy.protected("vendor")

    assert gate.reconcile({}, lambda _: False) == {KEY: "removed"}
    assert ledger_rows(ledger) == []
    assert policy.protected(PID) and not policy.protected("vendor")


@pytest.mark.parametrize(
    "payload",
    ["{", '{"version": 2, "owned": []}', '{"version": 1, "owned": [["only-two"]]}', None],
    ids=["corrupt-json", "newer-version", "bad-row", "parent-file"],
)
def test_policy_fails_closed_when_ledger_is_unreadable(tmp_path, payload):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    if payload is None:
        ledger.parent.write_text("not a directory")
    else:
        ledger.parent.mkdir(mode=0o700)
        ledger.write_text(payload)
        ledger.chmod(0o600)

    policy = MagpieMutationPolicy(ledger)
    for name in (PID, "mobe-grant-other", "vendor"):
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            policy.protected(name)


def test_reconcile_mutations_run_inside_policy_guard_spy(tmp_path):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    spy = LockSpy()
    policy = MagpieMutationPolicy(ledger, lock=spy)
    management = Management()
    original = management.request
    depths = []

    def request(path, body=None):
        depths.append((path, spy.depth))
        return original(path, body)

    management.request = request
    gate = MagpieGrantGateways(management, ledger, policy=policy)
    assert gate.reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "ready"}
    assert gate.reconcile({}, lambda _: False) == {KEY: "removed"}
    assert spy.depth == 0
    assert depths == [("providers", 1), ("provider/save", 1), ("providers", 1), ("provider/delete", 1)]
    assert spy.events == ["enter", "exit", "enter", "exit"]

    policy_spy = Mock()
    policy_spy.guard.return_value = spy
    policy_spy.protected.return_value = False
    conflict_gate = MagpieGrantGateways(
        Management(owned(name="Mine")), tmp_path / "other" / "gateway-ledger.json", policy=policy_spy
    )
    assert conflict_gate.reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "conflict"}
    policy_spy.guard.assert_called_once_with()
    assert spy.depth == 0


def test_composition_wires_shared_per_home_policy_and_isolates_unrelated_homes(tmp_path):
    home_a, home_b = tmp_path / "home-a" / "state", tmp_path / "home-b" / "state"
    accounts_a = composition.build_provider_accounts(home_a)
    gateways_a = composition.build_grant_gateways(home_a)
    gateways_a_alias = composition.build_grant_gateways(home_a / "nested" / "..")
    gateways_b = composition.build_grant_gateways(home_b)
    accounts_b = composition.build_provider_accounts(home_b)

    assert isinstance(accounts_a._policy, MagpieMutationPolicy)
    assert accounts_a._policy is gateways_a._policy is gateways_a_alias._policy
    assert accounts_b._policy is gateways_b._policy
    assert accounts_a._policy is not accounts_b._policy


@pytest.mark.parametrize(
    ("pause_path", "seed", "wanted", "held", "expected"),
    [
        ("provider/save", False, {ORIGIN: MAPPING}, never_held, {KEY: "ready"}),
        ("provider/delete", True, {}, lambda _: False, {KEY: "removed"}),
    ],
    ids=["save", "withdraw"],
)
def test_per_home_guard_serializes_same_home_without_blocking_other_home(
    tmp_path, pause_path, seed, wanted, held, expected
):
    home_a, home_b = tmp_path / "home-a" / "state", tmp_path / "home-b" / "state"
    policy_a = composition.build_provider_accounts(home_a)._policy
    policy_b = composition.build_provider_accounts(home_b)._policy
    ledger_a = home_a / "service-grants" / "gateway-ledger.json"

    mgmt = Management()
    gate = MagpieGrantGateways(mgmt, ledger_a, policy=policy_a)
    if seed:
        assert gate.reconcile({ORIGIN: MAPPING}, never_held) == {KEY: "ready"}

    paused, release, op_ready, op_entered = Event(), Event(), Event(), Event()
    order = []
    original = mgmt.request

    def request(path, body=None):
        if path == pause_path:
            order.append("mutation_enter")
            paused.set()
            assert release.wait(5)
            result = original(path, body)
            order.append("mutation_exit")
            return result
        return original(path, body)

    mgmt.request = request

    def operator():
        op_ready.set()
        with policy_a.guard():
            op_entered.set()
            order.append("same_home_enter")
            assert policy_a.protected(PID) and not policy_a.protected("vendor")
            assert ledger_rows(ledger_a) == ([] if seed else [list(KEY)])
            order.append("same_home_exit")

    with ThreadPoolExecutor(2) as pool:
        reconcile_fut = pool.submit(gate.reconcile, wanted, held)
        try:
            assert paused.wait(5)
            op_fut = pool.submit(operator)
            assert op_ready.wait(5)
            with policy_b.guard():
                order.append("other_home")
            assert not op_entered.wait(0.05)
        finally:
            release.set()
        assert reconcile_fut.result(timeout=5) == expected
        op_fut.result(timeout=5)

    assert order == ["mutation_enter", "other_home", "mutation_exit", "same_home_enter", "same_home_exit"]


def test_policy_uses_one_lazy_snapshot_per_guard_and_refreshes_next_guard(tmp_path, monkeypatch):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    ledger.parent.mkdir(mode=0o700)
    other_origin = ServiceGrantOrigin("org-a", "grantor-b", "grant-other")
    ledger.write_text(json.dumps({"version": 1, "owned": [list(KEY), ["org-a", "grantor-b", "grant-other"]]}))
    ledger.chmod(0o600)

    read = Mock(wraps=magpie_grants._read_ledger)
    derive = Mock(wraps=provider_id)
    monkeypatch.setattr(magpie_grants, "_read_ledger", read)
    monkeypatch.setattr(magpie_grants, "provider_id", derive)

    policy = MagpieMutationPolicy(ledger)
    with policy.guard():
        pass
    assert (read.call_count, derive.call_count) == (0, 0)

    with policy.guard():
        assert not policy.protected("vendor") and not policy.protected("another")
        assert policy.protected(PID) and policy.protected(provider_id(other_origin))
        assert policy.protected("mobe-grant-unrecorded") and not policy.protected("vendor")
    assert (read.call_count, derive.call_count) == (1, 2)

    ledger.write_text("{")
    with pytest.raises(RuntimeError, match="boom"):
        with policy.guard():
            for name in ("vendor", "another", PID):
                with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
                    policy.protected(name)
            raise RuntimeError("boom")
    assert (read.call_count, derive.call_count) == (2, 2)

    ledger.write_text(json.dumps({"version": 1, "owned": []}))
    with policy.guard():
        assert not policy.protected("vendor") and not policy.protected("another") and policy.protected(PID)
    assert (read.call_count, derive.call_count) == (3, 2)

    assert not policy.protected("vendor")
    assert read.call_count == 4


def test_composition_policy_keeps_original_ledger_path_and_rejects_symlink_ledger(tmp_path, request):
    external = tmp_path / "outside" / "gateway-ledger.json"
    external.parent.mkdir(mode=0o700)
    write_private_file_atomic(external, json.dumps({"version": 1, "owned": []}).encode())

    state_dir = tmp_path / "home-a" / "state"
    grants_dir = state_dir / "service-grants"
    grants_dir.mkdir(parents=True, mode=0o700)
    ledger = grants_dir / "gateway-ledger.json"
    try:
        ledger.symlink_to(external)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        grants_dir.rmdir()
        link_directory(external.parent, grants_dir)
        request.addfinalizer(lambda: unlink_directory_link(grants_dir))
    assert ledger.samefile(external)
    assert ledger.resolve() != ledger

    accounts = composition.build_provider_accounts(state_dir)
    gateways_svc = composition.build_grant_gateways(state_dir)
    assert accounts._policy is gateways_svc._policy and accounts._policy._ledger == ledger
    with accounts._policy.guard():
        for name in ("vendor", PID):
            with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
                accounts._policy.protected(name)
