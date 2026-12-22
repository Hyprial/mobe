# Probe: one status call while an invite-redeem waits for its reply on the sidecar actor. The wire double answers status at once.
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from tests.daemon.forwarding.controller.test_roster_wait import Wire


@pytest.mark.parametrize("op", ["dm-roster", "invite-redeem"])
def test_block(actor_host, op, capsys):
    wire = Wire(actor_host)
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(wire.owner.membership_request, op, {}, timeout=20)
        request = wire.writes.get(timeout=5)
        timer = threading.Timer(14, lambda: wire.result(request, 1))
        timer.start()
        began = time.monotonic()
        try:
            wire.owner.status()
            outcome = "ok"
        except Exception as error:
            outcome = f"{type(error).__name__}: {error}"
        with capsys.disabled():
            print(
                f"\nBLOCK {op}: status {outcome[:60]} after {time.monotonic() - began:.2f}s"
            )
        if op == "dm-roster":
            timer.cancel()
            wire.result(request, 1)
        slow.result(20)
    wire.owner.close()
