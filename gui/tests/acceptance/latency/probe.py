"""Opt-in sitecustomize for the isolated daemon and session host only.

Record method names and wall-clock intervals only. Never log arguments, request
bodies, return values or headers. The runner checks containment before pairing
spans and rejects ambiguous matches. No product import path installs this file.
"""

import json
import os
import sys
import threading
import time
from functools import wraps
from pathlib import Path


def install():
    from mobe.core.domain.messaging.conversations.groups.log import GroupLog
    from mobe.core.edge.api.ipc.server import _IpcServerMixin
    from mobe.gui.host.app import HostApp
    from mobe.gui.request.request_http import server
    from mobe.kernel.impl.ipc.gui_host import GuiRuntimeHost

    output = Path(__file__).with_name('spans.jsonl')
    methods = {'conversations.post', 'conversations.history', 'daemon.catalog', 'message.send'}

    def record(stage, method, start):
        end = time.time_ns()
        if method is None or method in methods:
            row = [stage, method, start / 1e6, end / 1e6, threading.get_ident()]
            with output.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row) + '\n')

    def trace(owner, name, stage, method_of=None):
        original = getattr(owner, name)

        @wraps(original)
        def traced(*args, **kwargs):
            method = method_of(*args, **kwargs) if method_of else None
            start = time.time_ns()
            try:
                return original(*args, **kwargs)
            finally:
                record(stage, method, start)

        setattr(owner, name, traced)

    dispatch = HostApp._daemon

    @wraps(dispatch)
    async def host(self, request, route):
        start = time.time_ns()
        try:
            return await dispatch(self, request, route)
        finally:
            if route.method in methods:
                record('host', route.method, start)

    def wire_method(self, line):
        try:
            return json.loads(line).get('method')
        except (ValueError, AttributeError):
            return 'unknown'

    HostApp._daemon = host
    trace(GuiRuntimeHost, '__call__', 'ipc', lambda self, method, *a, **kw: method)
    trace(_IpcServerMixin, '_response', 'handler', wire_method)
    trace(GroupLog, 'append', 'append')
    for name in ('refresh', '_fetch', '_snapshot'):
        if hasattr(server.RequestHttpServer, name):
            trace(server.RequestHttpServer, name, name)
    trace(server, 'build_view', 'build_view')


if os.environ.get('MOBE_NETWORK_ISOLATED') == '1' and (
    os.environ.get('MOBE_GUI_BACKEND_DRIVER') == 'daemon' or 'daemon' in sys.argv
):
    install()
