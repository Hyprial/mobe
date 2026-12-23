"""Fault experiment for #2017. Run as described in README.md.

Only the state actors are replaced. Real owners, effects, file stores, command
results and restart callbacks remain. The negative control forwards even a bad
per-space message to the original handler. The candidate validates it first.
The untagged control is a real node handler failure in both cases.
"""

import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

root = Path.cwd()
sys.path[:0] = [str(root / 'src'), str(root / 'tests/daemon/orgfs/batch_commit')]
home = Path(os.environ['MOBE_HOME'])
assert home.parent.resolve() == Path(os.environ['TMPDIR']).resolve() and home.parent.name.startswith('.o3.')
assert os.environ['MOBE_NETWORK_ISOLATED'] == '1' and not any(home.iterdir())
assert not any(k.startswith(('CLAUDE_', 'ANTHROPIC_')) or 'proxy' in k.lower() for k in os.environ)
mode = sys.argv[1]
assert mode in ('naive', 'guard', 'today')
support = import_module('support')
assert Path(support.__file__ or '').resolve() == root / 'tests/daemon/orgfs/batch_commit/support.py'
assert Path(import_module('mobe').__file__ or '').resolve().is_relative_to(root / 'src')
FileOps, open_runtime = support.FileOps, support.open_runtime
engine = import_module('mobe.core.engine.port.host')
ActorHost, ActorSpec, create_actor_host = engine.ActorHost, engine.ActorSpec, engine.create_actor_host
AdmissionResult = import_module('mobe.core.engine.contracts').AdmissionResult
EffectCompleted = import_module('mobe.core.engine.effects').EffectCompleted
model = import_module('mobe.core.edge.adapters.storage.replicated_spaces.document.model')
_SpaceStateCommand = model._SpaceStateCommand
spawn = ActorHost.spawn


def until(test):
    end = monotonic() + 4
    while not test():
        assert monotonic() < end, 'event timeout'
        sleep(0.005)


def threads():
    if sys.platform == 'darwin':
        return len(subprocess.check_output(['ps', '-M', str(os.getpid())]).splitlines()) - 1
    return len(list(Path('/proc/self/task').iterdir()))


def idle():
    host = create_actor_host()
    try:
        control = host.spawn(ActorSpec('control', lambda: lambda command: None))
        assert control.tell(1) == 'accepted'
        sleep(0.1)
        before = threads()
        cells = [host.spawn(ActorSpec(f'idle-{i}', lambda: lambda command: None)) for i in range(16)]
        sleep(0.2)
        assert all(c.snapshot().queued == c.snapshot().in_flight == 0 for c in cells)
        added = threads() - before
        for cell in cells:
            assert cell.stop(timeout=2)
        sleep(0.2)
        print('idle serial actors=16 thread_delta=', added, 'after_stop_delta=', threads() - before)
    finally:
        assert host.shutdown()


class Route:
    def __init__(self, router, spec):
        self.router = router
        self.index = len(router.routes)
        self.handle = spec.handler_factory()
        self.event = spec.event_sink
        router.routes.append(self)

    def tell(self, item):
        return self.router.cell.tell((self.index, item))

    def snapshot(self):
        return self.router.cell.snapshot()

    def stop(self, timeout):
        return True


class Router:
    def __init__(self):
        self.cell = None
        self.routes = []
        self.rejected = 0

    def create(self, host, spec):
        if not (spec.name.startswith('orgfs-space-') and spec.name.endswith('-state')):
            return spawn(host, spec)
        if self.cell is None:
            self.cell = spawn(host, ActorSpec('node-state', lambda: self.receive, event_sink=self.event))
        return Route(self, spec)

    def receive(self, command):
        index, item = command
        if mode == 'guard' and not isinstance(item, (_SpaceStateCommand, EffectCompleted)):
            self.rejected += 1
            return
        self.routes[index].handle(item)

    def event(self, event):
        if event.kind == 'child_restarted':
            for route in tuple(self.routes):
                route.event(event)


def expect_failure(call):
    try:
        call()
    except Exception as exc:
        return getattr(exc, 'code', type(exc).__name__)
    raise AssertionError('unexpected success')


def inject_io(ops, step):
    if step == 'pending.rename':
        raise OSError('simulated store refusal')


def run(keys=None):
    router = Router()
    def create(host, spec):
        return router.create(host, spec)

    with patch.object(ActorHost, 'spawn', spawn if mode == 'today' else create):
        rt = open_runtime(home / 'store')
        fs = rt.facade
        try:
            if keys is None:
                keys = [fs.create_space(f's{i}').space_id for i in range(3)]
                for key in keys:
                    fs.write_text(key, 'seed.md', 'start')
                phase = 'initial'
            else:
                assert all(fs.read_text(k, 'seed.md')[0] == 'initial-final' for k in keys[1:])
                phase = 'reopened'
            bad = keys[0]
            good = keys[1:]

            def check(value):
                for key in good:
                    fs.write_text(key, 'seed.md', value)
                    assert fs.read_text(key, 'seed.md')[0] == value

            check(phase)
            bad_cell = fs._space_state_owners[bad].runtime
            node = router.cell or bad_cell
            data, store = [], []
            for i in range(6):
                data.append(expect_failure(lambda: fs.write_text(bad, 'seed.md', 'x', create_only=True)))
                with patch.object(FileOps, 'before', inject_io):
                    store.append(expect_failure(lambda: fs.write_text(bad, 'seed.md', 'y')))
                assert fs.read_text(bad, 'seed.md')[0] == 'start'
                check(f'{phase}-{i}')
            assert len(set(data)) == len(set(store)) == 1 and data[0] != store[0]
            assert node.snapshot().failures_in_window == 0
            print(phase, 'data=6', data[0], 'store=6', store[0], 'healthy_pairs=12 failures=0')
            i = -1
            for i in range(6):
                old = node.snapshot().generation
                assert bad_cell.tell(object()) == 'accepted'
                until(lambda: router.rejected > i or node.snapshot().generation > old
                      or node.snapshot().state == 'quarantined')
                if node.snapshot().state == 'quarantined':
                    break
                check(f'{phase}-control-{i}')
            state = node.snapshot()
            print(phase, 'bad_messages=', i + 1, 'rejected=', router.rejected, 'generation=',
                  state.generation, 'failures=', state.failures_in_window, 'state=', state.state)
            if state.state == 'quarantined':
                if mode == 'today':
                    check('initial-final')
                    print('healthy writes after local quarantine=2/2')
                    return keys
                errors = [expect_failure(lambda: fs.write_text(key, 'seed.md', 'failed')) for key in good]
                assert errors == ['unavailable', 'unavailable']
                print('FAIL healthy writes after shared quarantine=0/2', *errors)
                raise SystemExit(1)
            assert router.rejected == 6 and state.failures_in_window == 0
            owner = fs._space_state_owners[bad]
            original_submit = owner.effects.submit
            refused = []

            def checked_submit(request):
                try:
                    if request.payload.operation.node == 'refuse.md':
                        raise OSError('space unavailable before admission')
                except OSError:
                    refused.append(request.operation_id)
                    return AdmissionResult.CLOSED
                return original_submit(request)

            with patch.object(owner.effects, 'submit', checked_submit):
                for _ in range(6):
                    error = expect_failure(lambda: fs.write_text(bad, 'refuse.md', 'x'))
                    assert error == 'unavailable'
                    check(phase + '-admission')
            assert len(set(refused)) == 6 and not owner.commands and not owner.waiters
            assert node.snapshot().failures_in_window == 0
            print(phase, 'pre_submit_errors=6 healthy_pairs=12 outstanding=0 failures=0')
            entered, release, calls, result = Event(), Event(), [], []
            original = fs._execute_space_operation

            def execute(op):
                if getattr(op, 'node', '') == 'once.md':
                    calls.append(1)
                    entered.set()
                    assert release.wait(5)
                return original(op)

            with patch.object(fs, '_execute_space_operation', execute):
                worker = Thread(target=lambda: result.append(fs.write_text(good[0], 'once.md', phase)), daemon=True)
                worker.start()
                try:
                    assert entered.wait(2)
                    assert node.tell(object()) == 'accepted'
                    until(lambda: node.snapshot().generation > state.generation)
                finally:
                    release.set()
                worker.join(5)
            assert not worker.is_alive() and len(result) == len(calls) == 1
            assert fs.read_text(good[0], 'once.md')[0] == phase
            for i in range(6):
                with patch.object(FileOps, 'before', inject_io):
                    assert expect_failure(lambda: fs.write_text(bad, 'seed.md', 'z')) == store[0]
                check(f'{phase}-post-{i}')
            assert node.snapshot().failures_in_window == 1
            print(phase, 'forced_restart=1 in_flight_executions=1 further_store_errors=6 healthy_pairs=12 failures=1')
            with patch.object(FileOps, 'before', inject_io), patch.object(
                fs, '_rematerialize', side_effect=OSError('cannot reconstruct this space')
            ):
                expect_failure(lambda: fs.write_text(bad, 'seed.md', 'blocked'))
            assert fs._registries[bad].broken
            for _ in range(6):
                assert expect_failure(lambda: fs.write_text(bad, 'seed.md', 'blocked')) == 'unavailable'
                check(phase + '-final')
            assert node.snapshot().failures_in_window == 1
            print(phase, 'broken_spaces=1 unavailable=6 healthy_pairs=12 failures=1')
            return keys
        finally:
            rt.close()


print('mode', mode)
if mode == 'today':
    idle()
keys = run()
if mode == 'guard':
    run(keys)
print('PASS', mode)
