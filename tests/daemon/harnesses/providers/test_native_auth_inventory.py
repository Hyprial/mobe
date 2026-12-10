"""HTTP login, replacement and logout operate on the real isolated agent home."""

import json

from tests.daemon.harnesses.providers.test_daemon_provider_login import (
    ACTOR, _files, _target, provider_app as provider_app,
)
from tests.support.runtime._owned_applications import owned_applications as owned_applications


def test_http_import_replace_remove_uses_real_application(provider_app, tmp_path):
    from mobe.core.edge.api.request_http.server import RequestHttpServer
    from tests.shell.request_http.test_agent_reference import _config, _fake_request_once, _post

    app = provider_app
    calls = []
    discovery = _fake_request_once([])

    def dispatch(method, params, **kwargs):
        if method in {"ping", "daemon.catalog"}:
            return discovery(method, params, **kwargs)
        calls.append(method)
        return app.handle(method, params)

    server = RequestHttpServer(_config(tmp_path), request_once=dispatch)
    server.start()
    try:
        status, _ = _post(server, "agent.provider.login", {}, token=None)
        assert status == 401
        assert calls == []
        for harness, names in (("claude", [".credentials.json"]), ("codex", ["auth.json"]), ("pi", ["auth.json", "models-store.json"])):
            for content in (b"synthetic-original", b"synthetic-replacement"):
                status, result = _post(server, "agent.provider.login", {
                    "actor": ACTOR, "provider": harness, "force": True,
                    "files": _files(*((name, content) for name in names)),
                })
                assert status == 200, result
                assert all(_target(app, harness, name).read_bytes() == content for name in names)
                assert "synthetic-" not in json.dumps(result)
            status, result = _post(server, "agent.provider.logout", {"actor": ACTOR, "provider": harness})
            assert status == 200, result
            assert all(not _target(app, harness, name).exists() for name in names)
    finally:
        server.shutdown()
