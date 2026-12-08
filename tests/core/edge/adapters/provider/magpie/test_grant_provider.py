from copy import deepcopy

import pytest

from mobe.core.edge.adapters.provider.magpie.grants import MagpieGrantProviders, provider_id
from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from mobe.core.runtime.ports import ModelProviderError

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
