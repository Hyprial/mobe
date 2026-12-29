"""Check fixed service forwarding, peer synchronization and setup-only data."""

from concurrent.futures import ThreadPoolExecutor
import socket

import pytest

from scripts.ci.project_release.lab import channel, link, switch


def test_different_session_and_bad_frames_never_enter_setup():
    sender, receiver = socket.socketpair()
    with sender, receiver:
        exchange = channel.Exchange(receiver, "a" * 64)
        other = channel.Exchange(sender, "b" * 64)
        other.send("ready", {})
        with pytest.raises(ValueError):
            exchange.receive("ready")
        sender.sendall((90000).to_bytes(4, "big"))
        with pytest.raises(ValueError):
            exchange.receive("ready")


def test_only_expected_step_and_dictionary_are_accepted():
    left, right = socket.socketpair()
    with left, right:
        first = channel.Exchange(left, "a" * 64)
        second = channel.Exchange(right, "a" * 64)
        first.send("ready", {})
        with pytest.raises(ValueError):
            second.receive("joined")
        first.send("joined", {"device": True})
        assert second.receive("joined") == {"device": True}
        with pytest.raises(ValueError):
            second.send("bad", {"test": "x" * 70000})


def test_matching_links_only_carry_the_owned_services(tmp_path):
    key = "a" * 64
    cert = {}
    for side in ("A", "B"):
        folder = tmp_path / side
        folder.mkdir()
        link.new_identity(folder, key, side)
        cert[side] = folder
    for side, other in (("A", "B"), ("B", "A")):
        (cert[side] / "peer.pem").write_bytes(
            (cert[other] / "identity.pem").read_bytes()
        )
    with (
        switch.local() as address,
        ThreadPoolExecutor(3) as pool,
        socket.socket() as service,
    ):
        service.bind(("127.0.0.1", 0))
        service.listen()
        service.settimeout(8)

        def start(side):
            trust = link.context(cert[side], key, side)
            return channel.Services(address, key, side, trust)

        future = pool.submit(start, "A")
        with start("B") as client, future.result(15) as server:
            for bad in (0, 22, 65536, "8080", True):
                with pytest.raises(ValueError):
                    server.offer(service.getsockname()[1], bad)
            server.offer(service.getsockname()[1], service.getsockname()[1])
            port = client.listen(channel.RELAY)
            for _ in range(3):
                with socket.create_connection(("127.0.0.1", port), timeout=8) as source:
                    source.sendall(b"DERP")
                    target, _ = service.accept()
                    with target:
                        target.settimeout(8)
                        assert target.recv(9) == b"DERP"
                        target.sendall(b"OK")
                        assert source.recv(8) == b"OK"
            assert client.relay_connected and server.relay_connected


def test_no_path_can_be_given_to_the_relay():
    assert channel.valid_service(channel.RELAY)
    assert channel.valid_service(channel.ISSUER)
    for value in (b"S", b"", b"arbitrary", b"127.0.0.1"):
        assert not channel.valid_service(value)
