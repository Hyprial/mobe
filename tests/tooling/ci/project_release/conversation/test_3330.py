"""Exercise the isolated release fixtures without starting an installed daemon."""

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def suite(monkeypatch):
    product = Path(__file__).resolve().parents[5] / "contract/e2e/product"
    monkeypatch.syspath_prepend(str(product.parent))
    monkeypatch.syspath_prepend(str(product))
    return importlib.import_module("suite_3330")


def test_second_model_never_reuses_a_preset_and_checks_the_local_destination(suite):
    observed = []
    model = SimpleNamespace(openai_base_url="http://127.0.0.1:1234/v1", port=1234)

    def cli(*args):
        observed.append(args[:4])
        return SimpleNamespace(check_returncode=lambda: observed.append("added"))

    gateway = SimpleNamespace(
        presets={"mobe-e2e-second"}, cli=cli, expect=lambda *args: observed.append(args),
        require_safe=lambda: observed.append("safe"),
    )
    with pytest.raises(ValueError):
        suite.second_provider(gateway, model)
    assert not observed
    gateway.presets = {"other"}
    suite.second_provider(gateway, model)
    assert observed == [
        ("provider", "add", "mobe-e2e-second", "url=http://127.0.0.1:1234/v1"),
        "added", ("mobe-e2e-second", 1234), "safe",
    ]


def test_handoff_uses_original_revision_and_existing_member(suite, monkeypatch):
    before = {"revision": 12, "members": [{"role": "harness", "ref": "worker"}], "params": {"keep": 1}}
    writes = []

    def request(peer, method, params):
        assert peer == "local" and params["name"] == "Code"
        if method == "agent.cell.get":
            return {"cell": before}
        assert method == "agent.cell.update"
        writes.append(params)

    monkeypatch.setattr(suite, "daemon_request", request)
    assert suite.handoff("local") == "worker"
    update, = writes
    assert update["expectedRevision"] == 12
    assert update["members"] == [
        *before["members"], {"role": "harness", "ref": "review"}, {"role": "harness", "ref": "backup"},
    ]
    assert update["params"] == {
        "keep": 1, "cell.entry": "worker",
        "cell.connections": [{"from": "worker", "to": "review", "on": "done"}],
    }


def test_share_only_one_worker_between_two_identities(suite, monkeypatch):
    calls = []
    monkeypatch.setattr(suite, "start_worker", lambda node, name: calls.append((node, name)))

    def request(peer, method, params):
        calls.append((peer, method, params))
        if method == "agent.org.list":
            return {"orgs": [{"spaceId": "shared", "listed": False}, {"spaceId": "local", "listed": True}]}
        return {}

    monkeypatch.setattr(suite, "daemon_request", request)
    suite.share_worker("first", "group-shared")
    assert calls == [
        ("first", "Code"),
        ("first", "agent.org.list", {"name": "Code"}),
        ("first", "agent.org.add", {"name": "Code", "org": "shared"}),
        ("first", "agent.org.remove", {"name": "Code", "org": "local"}),
    ]


def test_validation_keeps_a_bound_entry_and_a_real_connection(suite, monkeypatch):
    calls = []
    monkeypatch.setattr(suite, "handoff", lambda peer: "lead")

    def request(peer, method, params):
        calls.append((method, params))
        if method == "agent.model.status":
            return {"member": "lead", "binding": None, "cell": {"revision": 7}}
        assert method == "agent.model.configure"
        return {"binding": {"bindingRef": "active"}}

    monkeypatch.setattr(suite, "daemon_request", request)
    assert suite.validation_entry("local") == "lead"
    status, configure = calls
    assert status == ("agent.model.status", {"name": "Code", "member": "lead"})
    assert configure[1]["expectedCellRevision"] == 7
    assert configure[1]["expectedBindingRevision"] == 0
    assert configure[1]["member"] == "lead"
    assert configure[1]["configuration"]["harness"] == "pi"
