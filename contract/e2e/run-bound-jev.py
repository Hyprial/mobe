"""Run a bound Jev through an isolated Magpie and a loopback TypeSafe fixture."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from _daemon_runner import IsolatedDaemon
from mobe.core.edge.adapters.provider.magpie.gateway import Gateway
from mobe.core.runtime.ports import ModelProviderError


class DecisionEndpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append((self.path, body['model'], self.headers.get('Authorization') == 'Bearer synthetic-upstream'))
        reply = json.dumps({
            'model': body['model'], 'answers': {'check': {'type': 'noul', 'noul': 0.9}},
            'usage': {'input_tokens': 1, 'output_tokens': 1},
        }).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass


def turn(daemon, actor, model=None):
    payload = {'state': 'synthetic check', 'questions': {'check': {'type': 'noul', 'instructions': 'Is this a check?'}}}
    if model:
        payload['model'] = model
    sent = daemon.command('message', 'send', '--from', 'user:e2e', '--to', actor,
                          '--summary', 'Decision check', json.dumps(payload), '--json')
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for log in daemon.root.rglob('jev-decider.jsonl'):
            for line in log.read_text().splitlines():
                if sent['messageId'] in line:
                    event = json.loads(line)['event']
                    if event in ('worker.turn.completed', 'worker.turn.failed'):
                        return event
        time.sleep(0.1)
    raise TimeoutError('decision turn did not reach a terminal event')


def exercise(daemon, workspace, calls):
    daemon.start()
    model = 'typesafe/jev-latest'
    started = daemon.command('agent', 'start', 'jev', '--name', 'decider', '--cwd', str(workspace), '--model', model, '--json')
    assert started['ok'] and started['running']
    actor = daemon.request('agent.home-census', {'actor': 'decider'})['agents'][0]['uri']
    assert calls == [('/v1/systemone', 'jev-latest', True)]
    assert turn(daemon, actor) == 'worker.turn.completed'
    assert turn(daemon, actor, 'jev-preview') == 'worker.turn.completed'
    assert turn(daemon, actor, 'other/jev-preview') == 'worker.turn.failed'
    assert calls == [('/v1/systemone', 'jev-latest', True)] * 2 + [('/v1/systemone', 'jev-preview', True)]
    assert turn(daemon, actor, 'not-registered') == 'worker.turn.failed'
    assert len(calls) == 3
    status = daemon.request('agent.model.status', {'name': 'decider'})
    binding = status['binding']
    changed = daemon.request('agent.model.configure', {
        'name': 'decider', 'operationId': 'choose-preview',
        'expectedBindingRevision': binding['bindingRevision'], 'expectedCellRevision': status['cell']['revision'],
        'configuration': {'harness': 'jev', 'mode': 'headless', 'model': 'typesafe/jev-preview'},
    })
    assert changed['binding']['bindingRevision'] == binding['bindingRevision'] + 1
    assert turn(daemon, actor) == 'worker.turn.completed'
    assert calls[-2:] == [('/v1/systemone', 'jev-preview', True)] * 2 and len(calls) == 5
    print('PASS one probe per binding, default, allowed override, foreign and unregistered override refusals, reconfigured default')


def run(root, binary, executable):
    for name in ('home', 'config', 'cache', 'data', 'tmp', 'runtime', 'bin', 'workspace'):
        (root/name).mkdir(mode=0o700)
    (root/'bin/magpie').symlink_to(binary)
    (root/'config/magpie').mkdir(mode=0o700)
    (root/'config/magpie/settings.json').write_text('{"noStats":true}')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {
        'HOME': str(root/'home'), 'XDG_CONFIG_HOME': str(root/'config'), 'XDG_RUNTIME_DIR': str(root/'runtime'),
        'XDG_CACHE_HOME': str(root/'cache'), 'XDG_DATA_HOME': str(root/'data'), 'TMPDIR': str(root/'tmp'),
        'PATH': os.pathsep.join((str(root/'bin'), str(executable.parent), os.defpath)),
        'MAGPIE_ADDR': f'127.0.0.1:{port}', 'MAGPIE_NO_STATS': '1', 'MAGPIE_NO_HANDOVER': '1',
        'MAGPIE_NO_ACCOUNTS': '1', 'NO_PROXY': '127.0.0.1,localhost', 'HTTP_PROXY': 'http://127.0.0.1:1',
        'HTTPS_PROXY': 'http://127.0.0.1:1', 'PYTHONDONTWRITEBYTECODE': '1',
    }
    with patch.dict(os.environ, env, clear=True):
        daemon = IsolatedDaemon(executable, root/'daemon', 'decision-node')
    with ThreadingHTTPServer(('127.0.0.1', 0), DecisionEndpoint) as upstream:
        upstream.calls = []
        for args in [('provider', 'add', 'typesafe', 'synthetic-upstream'),
                     ('provider', 'set', 'typesafe', f'decide=http://127.0.0.1:{upstream.server_port}/v1')]:
            subprocess.run([binary, *args], cwd=root, env=env, capture_output=True, check=True, timeout=12)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        with subprocess.Popen([binary, 'serve'], env=env, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                gateway = Gateway('127.0.0.1', port, proc.pid)
                deadline = time.monotonic() + 8
                while True:
                    try:
                        gateway.verify()
                        break
                    except ModelProviderError:
                        if time.monotonic() >= deadline or proc.poll() is not None:
                            raise
                        time.sleep(0.1)
                try:
                    exercise(daemon, root/'workspace', upstream.calls)
                finally:
                    daemon.stop()
            finally:
                proc.terminate()
                try:
                    proc.wait(4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                upstream.shutdown()
                thread.join(2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--magpie', type=Path, required=True)
    parser.add_argument('--mobe', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory), args.magpie.resolve(strict=True), args.mobe.absolute())
