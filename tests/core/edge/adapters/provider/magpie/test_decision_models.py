"""Configure probes once through ordinary gateway inference. Launch only checks identity."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from mobe.core.edge.adapters.provider.magpie.service import MagpieProvider
from mobe.core.runtime.ports import ModelProviderError


@pytest.mark.parametrize('status', [200, 400, 403, 429, 503])
def test_decision_probe_uses_one_gateway_request(tmp_path, monkeypatch, status):
    model = 'typesafe-2/jev-preview'
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            calls.append(('GET', self.path))
            self.reply(200, {'name': 'magpie', 'pid': 1})

        def do_POST(self):
            calls.append(('POST', self.path))
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert self.headers['Authorization'] == 'Bearer magpie' and payload['model'] == model
            assert list(payload['questions']) == ['check']
            self.reply(status, {'answers': {'check': {'type': 'noul', 'noul': 1}}}
                       if status == 200 else {'error': {'message': 'private upstream detail'}})

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        monkeypatch.setenv('MAGPIE_ADDR', f'127.0.0.1:{server.server_port}')
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            service = MagpieProvider(tmp_path)
            if status == 200:
                service.probe_decision_model(model)
                assert service.prepare_decision_model(model).model_id == model
            else:
                with pytest.raises(ModelProviderError) as exc:
                    service.probe_decision_model(model)
                assert exc.value.gateway_status == status
                assert 'private' not in str(exc.value)
            expected = [('GET', '/'), ('POST', '/v1/systemone')]
            assert calls == expected + ([('GET', '/')] if status == 200 else [])
            assert not list(tmp_path.iterdir())
        finally:
            server.shutdown()
            thread.join()
