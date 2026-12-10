"""The saved-secret catalog uses the remaining HTTP carrier budget."""

from types import SimpleNamespace

from mobe.core.edge.api.request_http.server import RequestHttpServer
from tests.shell.request_http.test_server import _config, _entries, _fake


def test_method_keeps_its_original_carrier_budget(tmp_path, monkeypatch):
    handshake, _ = _fake(_entries())
    observed = []

    def request(method, params, **kwargs):
        if method != 'agent.secret.provider-list':
            return handshake(method, params, **kwargs)
        observed.append(kwargs['timeout'])
        return {'ok': True, 'entries': []}

    server = RequestHttpServer(_config(tmp_path), request_once=request)
    server.start()
    try:
        from mobe.core.edge.api.request_http import server as carrier
        with monkeypatch.context() as patch:
            patch.setattr(carrier, 'time', SimpleNamespace(monotonic=lambda: 102.0))
            result = server._invoke('agent.secret.provider-list', 'original-budget', 100.0, {}, None)
            invalid = server._invoke('agent.secret.provider-list', 'unknown-budget', 100.0,
                                     {'timeoutSeconds': 60}, None)
        assert result.status == 200
        assert observed == [13.0]
        assert invalid.status == 400
    finally:
        server.shutdown()
