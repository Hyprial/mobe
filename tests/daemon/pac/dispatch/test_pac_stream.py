"""Real signal/pipe primitives for follow shutdown; no actor/launcher stubs."""

from __future__ import annotations

import errno
import io
import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from mobe.cli.output import emit
from mobe.cli.output.result import CliStream
from mobe.core.domain.pac.graphs import events
from mobe.core.domain.pac.graphs.events import OutputWatch, follow_lifetime
from mobe.kernel import manysys


def test_idle_pipe_eof_is_observed_without_writing_a_heartbeat():
    reader, writer = os.pipe()
    stream = os.fdopen(writer, "w")
    watch = OutputWatch(stream)
    try:
        assert watch.closed() is False
        os.close(reader)
        reader = None
        assert watch.closed() is True
    finally:
        watch.close()
        stream.close()
        if reader is not None:
            os.close(reader)


def test_regular_log_file_is_not_a_closed_consumer(tmp_path):
    with (tmp_path / "stream.log").open("w") as stream:
        watch = OutputWatch(stream)
        try:
            assert watch.closed() is False
        finally:
            watch.close()


def test_follow_overrides_ignored_signals_and_restores_parent_policy(monkeypatch):
    kinds = (signal.SIGINT, signal.SIGTERM)
    original = {kind: signal.getsignal(kind) for kind in kinds}
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    try:
        for kind in kinds:
            signal.signal(kind, signal.SIG_IGN)
        with follow_lifetime(True):
            assert all(callable(signal.getsignal(kind)) for kind in kinds)
        assert all(signal.getsignal(kind) == signal.SIG_IGN for kind in kinds)
        with follow_lifetime(False) as watcher:
            assert watcher is None
            assert all(signal.getsignal(kind) == signal.SIG_IGN for kind in kinds)
    finally:
        for kind, handler in original.items():
            signal.signal(kind, handler)


def test_output_watch_uses_kernel_pipe_probe_without_poll_or_kqueue(monkeypatch):
    reader, writer = os.pipe()
    calls = []
    monkeypatch.setattr(events, "select", SimpleNamespace())

    def probe(fd):
        calls.append(fd)
        return len(calls) == 2

    monkeypatch.setattr(manysys, "output_pipe_closed", probe, raising=False)
    try:
        with os.fdopen(writer, "w") as stream:
            watch = OutputWatch(stream)
            try:
                assert not watch.closed()
                assert watch.closed()
            finally:
                watch.close()
        assert calls == [writer, writer]
    finally:
        os.close(reader)


@pytest.mark.parametrize("pipe_closed", [True, False])
def test_stream_einval_is_only_silenced_when_the_pipe_is_closed(monkeypatch, pipe_closed):
    failure = OSError(errno.EINVAL, "write failed")

    def write(_text):
        raise failure

    silenced = []
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(write=write, fileno=lambda: 42))
    monkeypatch.setattr(manysys, "output_pipe_closed", lambda fd: fd == 42 and pipe_closed, raising=False)
    monkeypatch.setattr(emit, "_silence_stdout", lambda: silenced.append(True))
    stream = CliStream(iter([{"type": "snapshot"}]))
    if pipe_closed:
        emit.emit_result(stream, json_output=True)
        assert silenced == [True]
    else:
        with pytest.raises(OSError) as raised:
            emit.emit_result(stream, json_output=True)
        assert raised.value is failure
        assert not silenced


@pytest.mark.parametrize("mode", ["legacy-helper", "cli-emitter"])
def test_broken_pipe_does_not_fail_again_during_interpreter_flush(mode):
    program = '''
import errno
import sys
from mobe.cli.output.emit import emit_result
from mobe.cli.output.result import CliStream
from mobe.core.domain.pac.graphs.events import silence_broken_pipe
from mobe.kernel import manysys
print("ready", flush=True)
sys.stdin.readline()
if sys.argv[1] == "cli-emitter":
    emit_result(CliStream(iter([{"type": "snapshot"}])), json_output=True)
else:
    try:
        print("reader is now closed", flush=True)
    except OSError as error:
        if not isinstance(error, BrokenPipeError) and not (
            error.errno == errno.EINVAL and manysys.output_pipe_closed(sys.stdout.fileno())
        ):
            raise
        silence_broken_pipe()
    else:
        raise AssertionError("write to closed reader succeeded")
'''
    with subprocess.Popen([sys.executable, "-c", program, mode], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            child.stdout.close()
            child.stdin.write("continue\n")
            child.stdin.flush()
            code = child.wait(timeout=5)
            stderr = child.stderr.read()
            assert code == 0, stderr
            assert stderr == ""
        finally:
            if child.poll() is None:
                child.kill()
