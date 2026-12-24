"""A stop of the Codex app-server that failed can be repeated, and says so until the program has ended (#2779).

Every program is a real child. ``group`` ends it through its process group, ``tree`` through
``terminate_process_tree``, which only Windows uses in the product.
"""

import os
import subprocess
import sys

import pytest

from mobe.core.edge.adapters.harness.codex.app_server import CodexInteractiveAppServer

pytestmark = pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs POSIX process groups")

DEAF = """
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)
print("ready", flush=True)
time.sleep(120)
"""
PLAIN = "import time; print('ready', flush=True); time.sleep(120)"
PARENT = """
import subprocess, sys
print(subprocess.Popen(["sleep", "120"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).pid, flush=True)
sys.stdin.read()
"""


class _Rig:
    def __init__(self, monkeypatch, tmp_path, way):
        self.way, self.deadly, self.signals, self.programs = way, True, [], []
        self.killpg = os.killpg
        monkeypatch.setattr(os, "killpg", self.signal)
        self.socket = tmp_path / "app.sock"
        self.server = CodexInteractiveAppServer(self.socket, cwd=tmp_path)

    def signal(self, group, number):
        if number:
            self.signals.append((group, number))
        if self.deadly or not number:
            self.killpg(group, number)

    def spawn(self, script):
        program = subprocess.Popen(
            [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        )
        self.programs.append(program)
        self.said = program.stdout.readline()
        return program

    def run(self, script):
        """The server owns a program as after its start."""

        self.program = self.server._process = self.spawn(script)
        self.kill = self.program.kill
        self.program.kill = lambda: self.kill() if self.deadly else None
        self.socket.write_text("")
        if self.way == "tree":
            self.server._group = None
        else:
            self.server._group.register(self.program.pid)

    def close(self):
        for program in self.programs:
            try:
                self.killpg(program.pid, 9)
            except ProcessLookupError:
                pass
            program.wait(5)
            program.stdin.close()
            program.stdout.close()


@pytest.fixture
def rigs(monkeypatch, tmp_path):
    created = []

    def build(way):
        created.append(_Rig(monkeypatch, tmp_path, way))
        return created[-1]

    yield build
    for rig in created:
        rig.close()


@pytest.mark.parametrize("way", ["group", "tree"])
def test_a_second_stop_fails_too_while_the_program_lives(rigs, way):
    rig = rigs(way)
    rig.run(DEAF)
    rig.deadly = False
    for _ in range(2):
        sent = len(rig.signals)
        with pytest.raises(subprocess.TimeoutExpired):
            rig.server.stop()
        assert len(rig.signals) > sent
        assert rig.program.poll() is None and rig.server.pid == rig.program.pid
        assert rig.socket.exists()
    rig.deadly = True
    rig.server.stop()
    assert rig.program.poll() is not None and rig.server.pid is None
    assert not rig.socket.exists()
    rig.server.stop()


def test_a_program_that_the_server_left_in_its_group_is_no_end(rigs):
    rig = rigs("group")
    rig.run(PARENT)
    rig.program.stdin.close()
    rig.program.wait(5)
    rig.deadly = False
    for _ in range(2):
        with pytest.raises(RuntimeError, match="still has running programs"):
            rig.server.stop()
        assert rig.socket.exists()
    rig.deadly = True
    rig.server.stop()
    assert not rig.socket.exists()


@pytest.mark.parametrize("way", ["group", "tree"])
def test_another_program_with_the_same_pid_is_not_signalled(rigs, way):
    rig = rigs(way)
    rig.run(DEAF)
    rig.deadly = False
    with pytest.raises(subprocess.TimeoutExpired):
        rig.server.stop()
    rig.kill()
    rig.program.wait(5)
    stranger = rig.spawn(PLAIN)
    rig.program.pid = stranger.pid
    if way == "group":
        rig.server._group._pid = stranger.pid
    rig.deadly, sent = True, len(rig.signals)
    rig.server.stop()
    assert stranger.poll() is None and len(rig.signals) == sent
    assert not rig.socket.exists()


@pytest.mark.parametrize("way", ["group", "tree"])
def test_a_stop_that_works_ends_the_program_at_once(rigs, way):
    rig = rigs(way)
    rig.run(PLAIN)
    rig.server.stop()
    assert rig.program.poll() is not None and rig.server.pid is None
    assert not rig.socket.exists()
