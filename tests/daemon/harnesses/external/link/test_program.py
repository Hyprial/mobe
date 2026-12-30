"""A real local program relays proofs, never a second agent or a worker API."""

from contextlib import contextmanager
import os
from select import select
from subprocess import DEVNULL, PIPE, Popen
from time import sleep

import pytest

from mobe.kernel import connect_local_ipc

from .test_wire import Harness, Host, directory, wait_for

pytestmark = pytest.mark.skipif(os.name == "nt", reason="requires an authenticated local terminal peer PID")


@contextmanager
def program(instance):
    from mobe.core.runtime.harness import external

    with Popen(external.wire.command(instance.path), cwd=instance.path.parent, stdin=PIPE,
               stdout=PIPE, stderr=DEVNULL, env={}) as proc:
        try:
            instance.bind_program(proc.pid)
            assert select([proc.stdout], [], [], 4)[0]
            assert proc.poll() is None
            assert proc.stdout.read1(128) == b"\x1b]7501;state=blocked:app=mobe\x1b\\"
            yield proc.stdin
        finally:
            proc.terminate()
            proc.wait(5)
            assert b"private" not in proc.stdout.read()


@contextmanager
def plugin(instance):
    from mobe.core.runtime.harness import external

    with connect_local_ipc(external.wire.host_path(instance.path), 3) as stream:
        yield Host(stream, instance.key)


def test_only_a_constant_prompt_is_forwarded():
    with directory() as root, Harness(root / "daemon") as instance, program(instance) as stdin:
        assert not instance.relay.online()
        with plugin(instance) as host:
            assert host.ask("open")["checkInbox"] is True
            assert host.ask("renew")["checkInbox"] is False
            stdin.write(b"private: someone wants something\n")
            stdin.flush()
            sleep(.1)
            assert host.ask("renew")["checkInbox"] is False
            stdin.write(b"Check your Mobe inbox.\n")
            stdin.flush()
            wait_for(lambda: host.ask("renew")["checkInbox"])
            assert not instance.calls
            assert host.ask("list")["result"] == {"value": "list"}
        wait_for(lambda: not instance.relay.online())
        with plugin(instance) as host:
            assert host.ask("open")["checkInbox"] is True
            assert host.ask("close")["result"] == {"connected": False}
        assert not instance.relay.online()


def test_daemon_rebind_requires_a_fresh_proof_even_for_the_same_hc_process():
    with directory() as root:
        instance = Harness(root / "daemon")
        with program(instance):
            with instance, plugin(instance) as host:
                assert host.ask("open")["result"]["connected"]
                first = host.challenges[0]["connection"]
            replacement = Harness(instance.path)
            replacement.bind_program(instance.pid)
            with replacement, plugin(replacement) as host:
                assert not replacement.relay.online()
                assert host.ask("open")["result"]["connected"]
                assert first != host.challenges[0]["connection"]


def test_closed_local_operator_cannot_prove_a_program_launch():
    with directory() as root, Harness(root / "bridge") as instance, program(instance):
        assert os.getpid() != instance.pid
        with instance.connect() as peer:
            with pytest.raises((EOFError, ConnectionError)):
                peer.ask("open")
        with plugin(instance) as host:
            assert host.ask("open")["result"]["connected"]
            assert host.ask("list")["result"] == {"value": "list"}
            assert host.ask("bogus", agent="any")["code"] == "DENIED"
        assert not instance.relay.online()
