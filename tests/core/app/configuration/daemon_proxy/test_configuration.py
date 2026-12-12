"""Per-home routing uses the stored revision and never reflects ambient endpoints."""

import json

import pytest

from mobe.core.app.configuration.daemon_proxy import policy, store
from mobe.kernel import secure_private_directory


def test_broken_endpoint_does_not_expose_url_parser_input():
    with pytest.raises(ValueError) as refused:
        policy.normalize("custom", "http://[invalid-private-value]:3128", [])
    assert "invalid-private-value" not in str(refused.value)


def test_deeply_nested_state_is_an_unavailable_store(tmp_path):
    home = secure_private_directory(tmp_path / "private", create=True)
    path = home / "daemon-proxy.json"
    path.write_text("[" * 2000 + "]" * 2000)
    path.chmod(0o600)
    with pytest.raises(store.StoreUnavailable):
        store.ProxyStore(home, normalize=policy.normalize).read()


def test_one_home_multiple_clients_and_operator_projection(tmp_path):
    from mobe.core.app.configuration.daemon_proxy import DaemonProxy

    home = secure_private_directory(tmp_path / "private", create=True)
    environ = {"HTTPS_PROXY": "http://ambient.example:3210", "NO_PROXY": "ambient.example"}
    first = DaemonProxy(home, environ=environ, system=lambda: {})
    second = DaemonProxy(home, environ={}, system=lambda: {"http": "http://system.example:80"})
    assert first.read_settings() == {"revision": 0, "source": "environment", "mode": "auto", "noProxy": []}
    assert second.read_settings()["source"] == "system"
    saved = first.set(
        expected_revision=0, mode="custom", endpoint="http://LOCALHOST:3128/",
        no_proxy=[".Example.org", ".example.org"],
    )
    assert saved == {
        "revision": 1, "mode": "custom", "source": "custom",
        "endpoint": "http://localhost:3128", "noProxy": [".example.org"],
    }
    assert second.read_settings() == saved
    original = second.snapshot()
    assert original.bypasses("service.example.org")
    assert not original.bypasses("unrelated.example")
    with pytest.raises(store.RevisionConflict) as conflict:
        second.set(expected_revision=0, mode="off", no_proxy=[])
    assert conflict.value.current_revision == 1
    stopped = first.set(expected_revision=1, mode="off", no_proxy=[])
    assert stopped["revision"] == 2 and "endpoint" not in stopped
    assert second.snapshot().value == "direct"
    assert original.value == "http://localhost:3128"
    assert "localhost:3128" not in repr(original)
    reset = second.set(expected_revision=2, mode="auto", no_proxy=[])
    assert reset["revision"] == 3
    assert first.read_settings()["source"] == "environment"
    assert "ambient" not in json.dumps(first.read_settings())
    assert "example" not in (home / "daemon-proxy.json").read_text()


def test_bad_inherited_configuration_reports_unavailable_but_can_be_replaced(tmp_path):
    from mobe.core.app.configuration.daemon_proxy import DaemonProxy

    home = secure_private_directory(tmp_path / "private", create=True)
    proxy = DaemonProxy(home, environ={"HTTPS_PROXY": "invalid"}, system=lambda: {})
    assert proxy.read_settings()["source"] == "unavailable"
    assert proxy.snapshot().value is None
    assert proxy.set(expected_revision=0, mode="off", no_proxy=[])["source"] == "direct"
