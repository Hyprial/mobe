"""Exercise the negotiated export on a real local mobile listener and subscription hub."""

import tempfile
import threading
import time
from pathlib import Path
from types import MethodType

import pytest

from mobe.core.app.application.messaging.subscription import SubscriptionHub, _SubscriptionMixin
from mobe.core.edge.api.request_catalog.mobile.stream import _quota_for_app
from mobe.core.edge.api.request_catalog.mobile.wire import read_frame, write_frame
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import ipc_errors
from tests.daemon.mobile.support import CLIENT_PUBLIC_A
from tests.daemon.mobile.test_listener_e2e import (
    _assert_closed_without_frame,
    _dial,
    _hello_msg,
    _pair_over_wire,
    _ready_server,
    _rpc_msg,
)
from tests.support.runtime._tmp import mobe_test_tmp_root


@pytest.mark.parametrize('end', ['legacy', 'version', 'revoke', 'stop', 'disconnect'])
def test_listener_subscription_release(end):
    with tempfile.TemporaryDirectory(prefix='ms-', dir=mobe_test_tmp_root()) as root:
        app, server, path, host = _ready_server(Path(root))
        try:
            app._subscriptions = SubscriptionHub()
            app.stop_event = threading.Event()
            app._subscription_state = lambda: ('test-epoch', 'serving')
            app.open_subscription = MethodType(_SubscriptionMixin.open_subscription, app)
            bearer = _pair_over_wire(app, path, host)
            with _dial(path) as client:
                hello = _hello_msg(3, host, bearer)
                if end != 'legacy':
                    hello['capabilities'] = ['server-stream']
                write_frame(client, hello)
                accepted = read_frame(client)
                assert accepted and accepted['ok']
                request = _rpc_msg(4, 'daemon.subscribe', {})
                request['type'] = 'stream-request'
                if end == 'version':
                    request['wire'] = 'mobe-mobile/2'
                write_frame(client, request)
                result = read_frame(client)
                assert result
                if end in ('legacy', 'version'):
                    expected = ipc_errors.METHOD_NOT_FOUND if end == 'legacy' else ipc_errors.VERSION_MISMATCH
                    assert result['code'] == expected
                    _assert_closed_without_frame(client)
                else:
                    assert result['type'] == 'stream-open'
                    data = b''
                    while not data.endswith(b'\n\n'):
                        chunk = client.recv(4096)
                        assert chunk
                        data += chunk
                    assert data.startswith(b'event: reset\n')
                    assert _quota_for_app(app)._total == len(server._binding_streams) == 1
                    if end == 'revoke':
                        METHOD_REGISTRY.invoke(app, 'mobile.pair.revoke', {'clientPublic': CLIENT_PUBLIC_A})
                        _assert_closed_without_frame(client)
                    elif end == 'stop':
                        server.close()
            deadline = time.monotonic() + 2
            while server._workers and time.monotonic() < deadline:
                threading.Event().wait(0.01)
            assert not server._binding_streams
            assert not server._workers
            assert not app._subscriptions._active
            assert _quota_for_app(app)._total == 0
        finally:
            server.close()
