"""Local IPC for network and grant tests with an independently owned short endpoint."""

import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from mobe.kernel import daemon_request_once
from tests.support.runtime._tmp import mobe_test_tmp_root


@contextmanager
def serving_ipc(app, monkeypatch):
    with tempfile.TemporaryDirectory(prefix="share-", dir=mobe_test_tmp_root()) as directory:
        endpoint = Path(directory) / "daemon.sock"
        monkeypatch.setattr(app, "socket_path", endpoint)
        monkeypatch.setattr(app, "_start_maintenance_scheduler", lambda: None)
        thread = threading.Thread(target=app._serve, daemon=True)

        def call(method, params):
            return daemon_request_once(method, params, socket_path=endpoint, timeout=10)

        try:
            app._start_server()
            thread.start()
            yield call
        finally:
            app.stop_event.set()
            if app._server is not None:
                app._server.close()
            if thread.ident is not None:
                thread.join(timeout=5)
            app._close_ipc_clients()
            if app._accept_reserve_fd is not None:
                os.close(app._accept_reserve_fd)
                app._accept_reserve_fd = None
            if app._ipc_request_owner is not None:
                app._ipc_request_owner.close(1.0)
            if app._dispatch_diagnostics is not None:
                app._dispatch_diagnostics.close(1.0)
            assert not thread.is_alive()
