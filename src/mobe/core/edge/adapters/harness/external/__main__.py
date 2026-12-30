"""Relay bounded, single-flight local frames without exposing the payload to the terminal."""

from contextlib import closing
import os
from pathlib import Path
import sys
from threading import Event, Thread

from mobe.core.runtime.ports import external_wire as wire
from mobe.kernel import connect_local_ipc, listen_local_ipc



def _status(state):
    os.write(1, b"\x1b]7501;state=" + state + b":app=mobe\x1b\\")


def _hints(check):
    expected = wire.PROMPT.encode()
    line = bytearray()
    while data := os.read(0, 4096):
        for byte in data:
            if byte in (10, 13):
                if line == expected:
                    check.set()
                line.clear()
            elif len(line) <= len(expected):
                line.append(byte)


def _link(host, relay, hints):
    def active():
        return not host.peer_disconnected() and not relay.peer_disconnected()

    def forward(sender, receiver, timeout):
        frame = wire.receive(sender, timeout=timeout, ready=active)
        wire.send(receiver, frame)
        return frame

    timeout = wire.PROOF_SECONDS
    while True:
        request = forward(host, relay, timeout)
        if forward(relay, host, wire.PROOF_SECONDS).get("kind") != "challenge":
            return
        forward(host, relay, wire.PROOF_SECONDS)
        answer = wire.receive(relay, timeout=wire.LEASE_SECONDS, ready=active)
        if answer.get("kind") != "result" or request.get("action") == "close":
            wire.send(host, answer)
            return
        if request.get("action") == "open":
            _status(b"idle")
        answer["checkInbox"] = request.get("action") == "open" or hints.is_set()
        if answer["checkInbox"]:
            hints.clear()
        wire.send(host, answer)
        timeout = wire.LEASE_SECONDS


def run(endpoint):
    with closing(listen_local_ipc(wire.host_path(endpoint), backlog=2, exclusive=True)) as server:
        hints = Event()
        Thread(target=_hints, args=(hints,), name="fixed-inbox-prompt", daemon=True).start()
        while True:
            _status(b"blocked")
            host, peer = server.accept()
            with host:
                if not wire.local_user(peer):
                    continue
                try:
                    with connect_local_ipc(endpoint, 2) as relay:
                        _link(host, relay, hints)
                except (OSError, ValueError, EOFError, RecursionError):
                    continue



if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(2)
    try:
        run(Path(sys.argv[1]))
    except (OSError, ValueError):
        raise SystemExit(1) from None
