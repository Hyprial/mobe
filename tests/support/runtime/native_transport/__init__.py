from __future__ import annotations

import socket
import time


def warm_native_transport_runtime() -> None:
    try:
        from mobe._core import actors
    except ImportError:
        return

    def open_transport(**kwargs):
        values = dict(
            listen=[],
            connect=[],
            mode="peer",
            lease_ms=30_000,
            keep_alive=4,
            connect_retry_initial_ms=500,
            connect_retry_max_ms=8_000,
            connect_retry_multiplier=2.0,
            multicast_enabled=False,
            gossip_enabled=False,
            shared_memory=False,
        )
        values.update(kwargs)
        return actors.transport.Transport(**values)

    listener = None
    last_error = None
    for _ in range(5):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            endpoint = f"tcp/127.0.0.1:{probe.getsockname()[1]}"
        try:
            listener = open_transport(listen=[endpoint])
        except Exception as error:
            last_error = error
        else:
            break
    if listener is None:
        if last_error is not None:
            raise last_error
        raise AssertionError("native transport listener did not open")

    client = None
    registration = None
    received = []
    try:
        registration = listener.subscribe(
            "mobe/v1/inbox/actor/message",
            lambda *_args: received.append(True),
            0,
        )
        client = open_transport(connect=[endpoint])
        deadline = time.monotonic() + 10.0
        while not received and time.monotonic() < deadline:
            client.put("mobe/v1/inbox/actor/message", b"warmup")
            time.sleep(0.05)
        if not received:
            raise AssertionError("native transport warm-up message was not delivered")
    finally:
        if registration is not None:
            registration.close()
        if client is not None:
            client.close()
        listener.close()
