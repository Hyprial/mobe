from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

import pytest

from mobe.core.edge.api.request_catalog.provider_accounts import tools
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors


def test_exact_operator_tool_surface_and_retry_policy():
    policies = {
        "user.provider.tools.inspect": (False, "safe"),
        "user.provider.tools.install": (True, "never"),
        "user.provider.tools.operation": (False, "safe"),
        "user.provider.tools.cancel": (True, "never"),
    }
    registered = {
        spec.name: spec for spec in METHOD_REGISTRY.specs
        if spec.name.startswith("user.provider.tools.")
    }
    assert registered.keys() == policies.keys()
    for name, spec in registered.items():
        assert spec.http_exposed and spec.http_binding is not None
        assert spec.audience == ("local-operator",)
        assert (spec.mutates, spec.retry) == policies[name]


def test_operator_only_and_fixed_arguments(monkeypatch):
    name = "user.provider.tools.inspect"
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(SimpleNamespace(), name, {"tool": "pi"}, trusted_message_origin="agent")
    assert refused.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    with pytest.raises(DaemonRequestError):
        METHOD_REGISTRY.invoke(SimpleNamespace(), name, {"tool": "other"}, trusted_message_origin="ipc")
    with pytest.raises(DaemonRequestError):
        METHOD_REGISTRY.invoke(SimpleNamespace(), "user.provider.tools.install",
                               {"tool": "magpie", "approve": False}, trusted_message_origin="ipc")
    assert METHOD_REGISTRY.invoke(SimpleNamespace(), name, {"tool": "pi"},
                                  trusted_message_origin="ipc")["state"] == "missing"


def test_read_only_probe_separates_compatibility_and_gateway(monkeypatch):
    monkeypatch.setattr(tools, "resolve", lambda tool: "/bin/" + tool)
    outputs = iter(["magpie 0.1.5692", "the magpie service is not running",
                    "0.1.1", "the magpie service is running", "99.0.0", "secret raw text"])
    monkeypatch.setattr(tools, "read", lambda *args: next(outputs))
    gateway = tools.inspect("magpie")
    assert gateway["version"] == "0.1.5692" and gateway["service"] == "stopped"
    assert gateway["compatibility"] == "supported"
    assert tools.inspect("magpie")["compatibility"] == "unsupported"
    assert tools.inspect("pi")["compatibility"] == "unsupported"
    result = tools.inspect("codex")
    assert result["state"] == "failed" and "secret" not in str(result)


@pytest.fixture
def install(tmp_path, monkeypatch):
    target = tmp_path / "magpie"
    monkeypatch.setattr(tools, "destination", lambda: target)
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    monkeypatch.setattr(tools, "release", lambda: ("linux-amd64", 4, sha256(b"test").hexdigest()))
    monkeypatch.setattr(tools, "download", lambda _: BytesIO(b"test"))
    return target


def test_atomic_verified_install_and_no_overwrite(install):
    job = tools.Install()
    job.run()
    assert job.snapshot()["phase"] == "installed" and install.read_bytes() == b"test"
    assert job.snapshot()["received"] == 4
    install.write_bytes(b"existing")
    retry = tools.Install()
    retry.run()
    assert retry.snapshot()["phase"] == "failed" and install.read_bytes() == b"existing"


@pytest.mark.parametrize("data", [b"bad!", b"x", b"overflow"])
def test_bad_digest_or_size_never_published(install, monkeypatch, data):
    monkeypatch.setattr(tools, "download", lambda _: BytesIO(data))
    job = tools.Install()
    job.run()
    assert job.snapshot()["phase"] == "failed" and not list(install.parent.iterdir())


def test_cancel_cleans_staging_and_allows_retry(install, monkeypatch):
    job = tools.Install()

    def stream(_):
        job.cancel()
        return BytesIO(b"test")

    monkeypatch.setattr(tools, "download", stream)
    job.run()
    assert job.snapshot()["phase"] == "canceled" and not list(install.parent.iterdir())
    monkeypatch.setattr(tools, "download", lambda _: BytesIO(b"test"))
    retry = tools.Install()
    retry.run()
    assert retry.snapshot()["phase"] == "installed"


def test_redirect_rejects_untrusted_destination():
    for url in ("http://release-assets.githubusercontent.com/file", "https://example.invalid/x"):
        with pytest.raises(ValueError):
            tools.ReleaseRedirect().redirect_request(None, None, 302, "", {}, url)
