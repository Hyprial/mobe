# Probe for #1754: holds the status reply back 0.1 s so the actor must wait while the roster thread is the reader.
import threading
from tests.daemon.forwarding.controller import test_roster_wait as base


class SlowStatus(base.Wire):
    def send(self, request):
        self.threads.append(threading.current_thread())
        self.writes.put(request)
        if request["op"] == "status":
            threading.Timer(0.1, lambda: self.emit(event="state", peers=[])).start()


def test_probe(actor_host, monkeypatch):
    monkeypatch.setattr(base, "Wire", SlowStatus)
    base.test_busy_remote_roster_keeps_single_writer_and_distinct_reads(actor_host)
