"""Existing secret authority through isolated HTTP; no provider authentication."""
from mobe.identity import create_user_provider
import json

from mobe.kernel import daemon_request_once
from tests.integration.request_http.conftest import DaemonProcess, running_http
from tests.support.identity.saved_models import seed_model_service

def test_setup_secret_authority_and_unsupported_fence_over_http(isolation, capsys):
    daemon = DaemonProcess(isolation)
    daemon.start()
    try:
        with running_http(isolation) as http:
            key = 'synthetic-isolated-setup-not-a-real-key'
            destination = create_user_provider(isolation.home, "setup-http", {"key": key})
            status, _, listed = http.request('POST', '/daemon/request/agent.secret.provider-list', body={})
            assert status == 200, listed
            assert listed['result'] == {'ok': True, 'entries': [{'entryId': 'setup-http', 'fieldNames': ['key']}]}
            assert key not in json.dumps(listed)

            daemon_request_once('agent.create', {'name': 'setup-worker'}, socket_path=isolation.socket_path, timeout=10)
            grant = {'actor': 'setup-worker', 'grantId': 'setup-http', 'source': 'user-provider',
                     'entryId': 'setup-http', 'fieldName': 'key', 'environmentNames': ['TEST_MODEL_KEY'], 'revision': 1}
            path = '/daemon/request/agent.secret.grant'
            for unsupported in ({'uri': 'wrong', 'createdAtMs': 1}, None, True):
                status, _, denied = http.request('POST', path, body={**grant, 'expectedAgent': unsupported})
                assert (status, denied['code'], denied['dispatch']) == (400, 'INVALID_ARGUMENT', 'not-dispatched')
            before = daemon_request_once('agent.secret.list', {'actor': 'setup-worker'}, socket_path=isolation.socket_path, timeout=10)
            assert before['grants'] == []
            status, _, result = http.request('POST', path, body=grant)
            assert (status, result['dispatch']) == (200, 'dispatched'), result
            assert key not in json.dumps(result)
            after = daemon_request_once('agent.secret.list', {'actor': 'setup-worker'}, socket_path=isolation.socket_path, timeout=10)
            assert result['result']['grant'] in after['grants']
            status, _, repeated = http.request('POST', path, body=grant)
            assert status >= 400
            assert (repeated['code'], repeated['dispatch']) == ('AGENT_ERROR', 'dispatched')
            revoke = {'actor': 'setup-worker', 'grantId': 'setup-http'}
            path = '/daemon/request/agent.secret.revoke'
            status, _, denied = http.request('POST', path, body={**revoke, 'expectedAgent': None})
            assert (status, denied['code'], denied['dispatch']) == (400, 'INVALID_ARGUMENT', 'not-dispatched')
            status, _, denied = http.request('POST', path, body=revoke, token='wrong-token')
            assert (status, denied['dispatch']) == (401, 'not-dispatched')
            status, _, revoked = http.request('POST', path, body=revoke)
            assert status == 200, revoked
            assert revoked['result'] == {'ok': True, 'revoked': True}
            after = daemon_request_once('agent.secret.list', {'actor': 'setup-worker'}, socket_path=isolation.socket_path, timeout=10)
            assert after['grants'] == []
            assert json.loads(destination.read_text()) == {'key': key}
            logs = capsys.readouterr().err
            assert '"event":"started"' in logs
            assert key not in logs
    finally:
        daemon.stop()


def test_saved_model_service_grant_over_real_http(isolation, capsys):
    daemon = DaemonProcess(isolation)
    daemon.start()
    try:
        with running_http(isolation) as http:
            key = "synthetic-route-key"
            route = {"endpoint": "https://model.example/v1", "protocol": "openai-completions", "vendorId": "deepseek"}
            seed_model_service(isolation.home, "route-http", field_name="key", value=key,
                               endpoint=route["endpoint"], protocol=route["protocol"], vendor_id=route["vendorId"])
            daemon_request_once("agent.create", {"name": "route-worker"}, socket_path=isolation.socket_path, timeout=10)
            grant = {"actor": "route-worker", "grantId": "route-http", "source": "user-provider",
                     "entryId": "route-http", "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"], "revision": 1}
            status, _, granted = http.request("POST", "/daemon/request/agent.secret.grant", body=grant)
            assert (status, granted["dispatch"]) == (200, "dispatched"), granted
            status, _, listed = http.request("POST", "/daemon/request/agent.secret.provider-list", body={})
            assert status == 200, listed
            assert listed["result"]["entries"] == [{"entryId": "route-http", "fieldNames": ["key"], "routes": {"key": route}}]
            assert key not in json.dumps([granted, listed])
            logs = capsys.readouterr().err
            assert '"event":"started"' in logs
            assert key not in logs
    finally:
        daemon.stop()
