"""Exercise pre-login proxy selection and the first login on one wire host."""

from contextlib import ExitStack
import multiprocessing

import pytest

from mobe.core.app.application.onboarding.bootstrap.wire import BootstrapWireHost
from mobe.identity import AuthProfile
from mobe.kernel import daemon_request_once
from tests.daemon.onboarding.first_login.first_login_support import driven_options
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome

from .support import (
    REMOTE_ISSUER,
    RecordingHttpProxy,
    SyntheticIssuerResponder,
    patch_no_system_proxy_and_remote_dns,
)


def _serve(home, state, ready):
    with pytest.MonkeyPatch.context() as patch:
        patch_no_system_proxy_and_remote_dns(patch)
        options = driven_options()
        options["profile_resolver"] = lambda _: AuthProfile(REMOTE_ISSUER, "mobe")
        host = BootstrapWireHost.open(home, state_dir=state, gateway_options=options)
        try:
            ready.set()
            assert host.serve() == "promote"
        finally:
            host.close()


def test_save_over_ipc_routes_first_login_on_the_running_bootstrap_host(monkeypatch):
    with ExitStack() as stack:
        root = OwnerlessHome()
        stack.callback(root.cleanup)
        monkeypatch.delenv("MOBE_OWNER", raising=False)
        monkeypatch.setenv("MOBE_HOME", str(root.home))
        monkeypatch.setenv("HARNESS_STATE_DIR", str(root.state))
        ambient = stack.enter_context(RecordingHttpProxy(SyntheticIssuerResponder()))
        selected = stack.enter_context(RecordingHttpProxy(SyntheticIssuerResponder()))
        for key in ("http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(key, ambient.url)
            monkeypatch.setenv(key.upper(), ambient.url)
        for key in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(key, "localhost")
        context = multiprocessing.get_context("spawn")
        ready = context.Event()
        child = context.Process(target=_serve, args=(root.home, root.state, ready))
        child.start()
        try:
            assert ready.wait(30)
            saved = daemon_request_once(
                "daemon.proxy.set",
                {"expectedRevision": 0, "mode": "custom", "endpoint": selected.url, "noProxy": []},
                socket_path=root.socket, timeout=10,
            )
            assert saved["revision"] == 1
            assert not selected.requests and not ambient.requests
            begun = daemon_request_once(
                "auth.login.begin",
                {"intent": "login", "operationKey": "first-proxied-login", "until": "serving"},
                socket_path=root.socket, timeout=10,
            )
            assert begun["state"] == "pending"
            child.join(timeout=20)
            assert child.exitcode == 0
        finally:
            if child.is_alive():
                child.kill()
                child.join(timeout=10)
            child.close()
        assert ambient.requests == []
        assert selected.requests == [
            ("GET", f"{REMOTE_ISSUER}/.well-known/openid-configuration"),
            ("POST", f"{REMOTE_ISSUER}/api/device"),
            ("POST", f"{REMOTE_ISSUER}/api/token"),
            ("GET", f"{REMOTE_ISSUER}/api/userinfo"),
        ]
