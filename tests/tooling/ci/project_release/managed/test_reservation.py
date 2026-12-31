"""The provisioner may attest only to an isolated, complete, idle pair."""

import subprocess
from copy import deepcopy

import pytest

from scripts.ops import product_pair as site


def inventory():
    repo = "Hyprial/mobe"
    flow = repo + "/.github/workflows/project-release.yml@refs/heads/dev"
    return [
        {
            "id": 5,
            "name": "product-pair",
            "visibility": "selected",
            "restricted_to_workflows": True,
            "selected_workflows": [flow],
        },
        {"total_count": 1, "repositories": [{"full_name": repo}]},
        {
            "total_count": 2,
            "runners": [
                {
                    "id": 7,
                    "os": "osx",
                    "ephemeral": True,
                    "status": "online",
                    "busy": False,
                    "labels": [
                        {"name": "macOS", "type": "read-only"},
                        {"name": "product-pair-macos", "type": "custom"},
                    ],
                },
                {
                    "id": 8,
                    "os": "linux",
                    "ephemeral": True,
                    "status": "online",
                    "busy": False,
                    "labels": [{"name": "product-pair-linux", "type": "custom"}],
                },
            ],
        },
    ]


def test_inventory_only_approves_a_dedicated_idle_pair():
    rows = inventory()
    before = deepcopy(rows)
    site.check(*rows)
    assert before == rows


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", 4),
        ("name", "any"),
        ("visibility", "all"),
        ("restricted_to_workflows", False),
        ("selected_workflows", []),
        (
            "selected_workflows",
            ["Hyprial/mobe/.github/workflows/project-release.yml@refs/heads/main"],
        ),
        (
            "selected_workflows",
            [
                "Hyprial/mobe/.github/workflows/project-release.yml@refs/heads/dev",
                "Hyprial/mobe/.github/workflows/gate.yml@refs/heads/dev",
            ],
        ),
    ],
)
def test_reject_broader_group_or_other_ref(field, value):
    g, repos, hosts = inventory()
    g[field] = value
    with pytest.raises(ValueError):
        site.check(g, repos, hosts)


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "offline"),
        ("busy", True),
        ("busy", None),
        ("ephemeral", False),
        ("ephemeral", None),
        ("id", 7),
        ("os", "windows"),
        ("labels", []),
        ("labels", [{"name": "product-pair-linux", "type": "unknown"}]),
        ("labels", [{"name": "product-pair-macos", "type": "custom"}]),
        (
            "labels",
            [
                {"name": "product-pair-linux", "type": "custom"},
                {"name": "sign", "type": "custom"},
            ],
        ),
    ],
)
def test_disallow_unavailable_mislabelled_or_duplicate_runner(field, value):
    g, repos, hosts = inventory()
    hosts["runners"][1][field] = value
    with pytest.raises(ValueError):
        site.check(g, repos, hosts)


def test_missing_ephemeral_status_is_not_a_reservation():
    g, repos, hosts = inventory()
    del hosts["runners"][0]["ephemeral"]
    with pytest.raises(ValueError):
        site.check(g, repos, hosts)


@pytest.mark.parametrize("kind", ["another", "more", "extra", "missing", "empty"])
def test_reject_ambiguous_membership(kind):
    group, repos, hosts = inventory()
    if kind == "another":
        repos["repositories"][0]["full_name"] = "elsewhere/mobe"
    if kind == "more":
        repos["total_count"] = 2
    if kind == "extra":
        hosts["total_count"] = 3
    if kind == "missing":
        hosts["runners"].pop()
    if kind == "empty":
        hosts["runners"].clear()
    with pytest.raises(ValueError):
        site.check(group, repos, hosts)


@pytest.fixture
def calls(monkeypatch):
    for key in ("GITHUB_ACTIONS", "RUNNER_TEMP", "RUNNER_NAME"):
        monkeypatch.delenv(key, raising=False)
    events = []
    docs = iter(inventory())

    def read(path):
        events.append(("read", path))
        return next(docs)

    monkeypatch.setattr(site, "read", read)
    monkeypatch.setattr(site, "publish", lambda value: events.append(("write", value)))
    monkeypatch.setattr(site, "now", lambda: 1801000000)
    return events


def test_default_only_reads_and_publish_only_sets_time(calls):
    assert site.main([]) == 0
    assert calls == [("read", name) for name in ("", "/repositories", "/runners")]


def test_authorized_provisioner_can_advertise_and_withdraw(calls):
    assert site.main(["publish"]) == 0
    assert calls[-1] == ("write", "1801000000")
    calls.clear()
    assert site.main(["withdraw"]) == 0
    assert calls == [("write", "off")]


def test_failed_refresh_withdraws_stale_attestation(calls, monkeypatch, capsys):
    def fail(_):
        raise subprocess.CalledProcessError(1, "private-host")

    monkeypatch.setattr(site, "read", fail)
    assert site.main(["publish"]) != 0
    assert calls == [("write", "off")]
    assert "private-host" not in str(capsys.readouterr())


@pytest.mark.parametrize("op", ["publish", "withdraw"])
def test_publish_error_never_claims_success_or_reveals_output(
    calls, monkeypatch, capsys, op
):
    def fail(value):
        raise subprocess.CalledProcessError(1, "internal site", stderr="private error")

    monkeypatch.setattr(site, "publish", fail)
    assert site.main([op]) == 1
    text = capsys.readouterr().out
    assert "failed" in text and "private" not in text and "internal" not in text


@pytest.mark.parametrize("key", ["GITHUB_ACTIONS", "RUNNER_TEMP", "RUNNER_NAME"])
def test_worker_must_never_access_site_management(calls, monkeypatch, key):
    monkeypatch.setenv(key, "true")
    assert site.main(["publish"]) != 0
    assert site.main(["withdraw"]) != 0
    assert not calls
