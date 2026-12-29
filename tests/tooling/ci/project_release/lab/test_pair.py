"""No external services or real accounts. Use only temporary, private state."""

import threading

import pytest

from scripts.ci.project_release.lab import link, switch
from scripts.ci.project_release.lab.entry import enabled


KEY = "b" * 64


@pytest.fixture
def pair(tmp_path):
    a, b = (tmp_path / name for name in ("A", "B"))
    for base, role in ((a, "A"), (b, "B")):
        base.mkdir()
        link.new_identity(base, KEY, role)
        assert not (base / "key.pem").stat().st_mode & 0o077
        assert b"PRIVATE" not in (base / "identity.pem").read_bytes()
    (a / "peer.pem").write_bytes((b / "identity.pem").read_bytes())
    (b / "peer.pem").write_bytes((a / "identity.pem").read_bytes())
    return a, b


@pytest.mark.parametrize(
    "bad", ["wrong-role", "wrong-batch", "wrong-run", "copied-key"]
)
def test_mismatched_identity_is_refused_before_dial(pair, tmp_path, bad):
    a, _ = pair
    if bad == "copied-key":
        (a / "peer.pem").write_bytes((a / "identity.pem").read_bytes())
    elif bad == "wrong-run":
        link.new_identity(tmp_path, "d" * 64, "B")
        (a / "peer.pem").write_bytes((tmp_path / "identity.pem").read_bytes())
    with pytest.raises(ValueError):
        link.context(
            a,
            "c" * 64 if bad == "wrong-batch" else KEY,
            "B" if bad == "wrong-role" else "A",
        )


@pytest.mark.parametrize(
    "addr",
    [
        "",
        "http://example.invalid",
        "user@myhost:443",
        "*:90",
        "any:0",
        "example.com:65536",
        " a:80",
        "a:22/path",
        "host:443\n",
    ],
)
def test_endpoint_is_not_a_command_or_url(addr):
    with pytest.raises(ValueError):
        link.endpoint(addr)


def test_only_declared_cases_and_controlled_entry(monkeypatch):
    monkeypatch.delenv("MOBE_PRODUCT_LAB_ENDPOINT", raising=False)
    assert not enabled("F27.02")
    monkeypatch.setenv("MOBE_PRODUCT_LAB_ENDPOINT", "lab.invalid:443")
    assert enabled("F27.02") and enabled("F26.04") and enabled("F06.05")
    assert not enabled("F30.06") and not enabled("F30.08")
    assert not enabled("team")


def test_switch_rejects_public_binds():
    with pytest.raises(ValueError):
        switch.check_bind("0.0.0.0")
    with pytest.raises(ValueError):
        switch.check_bind("8.8.8.8")


def test_switch_rejects_arbitrary_destinations():
    for data in (b"localhost:443", b"CONNECT foreign.invalid:80", b"A" + b"z" * 64):
        with pytest.raises(ValueError):
            switch.route(data)


def test_credentials_are_not_needed_to_pair_two_disposable_endpoints(pair):
    a, b = pair
    with switch.local() as addr:
        failures = []

        def serve():
            try:
                with link.dial(addr, KEY, "A", link.context(a, KEY, "A"), 7) as channel:
                    assert channel.recv(32) == b"hello"
                    channel.sendall(b"reply")
            except Exception as error:
                failures.append(type(error).__name__)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with link.dial(addr, KEY, "B", link.context(b, KEY, "B"), 7) as channel:
            channel.sendall(b"hello")
            assert channel.recv(32) == b"reply"
        thread.join(8)
        assert not thread.is_alive() and not failures


def test_missing_peer_is_bounded(pair):
    with switch.local() as addr:
        with pytest.raises((TimeoutError, OSError)):
            link.dial(addr, KEY, "A", link.context(pair[0], KEY, "A"), 0.2)
