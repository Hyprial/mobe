# Probe: real supervisor and I/O authority, product timeouts. invite-redeem would answer after 60 s (its budget is 65 s); the endpoint poll runs meanwhile.
import threading
import time
from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
from mobe.core.edge.services.forwarding import ForwardingSidecarSupervisor
from tests.daemon.forwarding.supervisor.test_forwarding_supervisor import (
    _Controller,
    _slots,
)


class Slow(_Controller):
    def __init__(self):
        super().__init__()
        self.cut = threading.Event()

    def membership_request(self, op, params, *, timeout=None):
        if self.cut.wait(60):
            raise RuntimeError("sidecar closed during " + op)
        return {}

    def interrupt_for_close(self):
        self.cut.set()


def test_kill(actor_host, generation_scheduler, capsys):
    began = time.monotonic()
    out = []

    def say(text):
        out.append(f"{time.monotonic() - began:5.1f}s {text}")

    made = []

    def factory(_environ, _on_exit):
        made.append(Slow())
        say(f"sidecar start {len(made)}")
        return made[-1]

    sup = ForwardingSidecarSupervisor(
        {},
        event_log=lambda _l, e, **f: say(f"{e} {f.get('reason')} {f.get('failures')}"),
        controller_factory=factory,
        own_io=True,
        scheduler=generation_scheduler,
        actor_host=actor_host,
        slots=_slots,
        endpoints_factory=ForwardingEndpoints,
    )
    sup.ensure_started()

    def redeem():
        try:
            sup.membership_request("invite-redeem", {}, timeout=65)
            say("redeem ok")
        except Exception as e:
            say(f"redeem failed: {e}")

    t = threading.Thread(target=redeem)
    t.start()
    time.sleep(0.2)
    while t.is_alive() and time.monotonic() - began < 62:
        backend = sup.endpoints()
        if backend is not None:
            backend.list_reachable_endpoints()
        time.sleep(1)
    t.join(5)
    sup.close()
    with capsys.disabled():
        print("\n" + "\n".join("KILL " + x for x in out))
