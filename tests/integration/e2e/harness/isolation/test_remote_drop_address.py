"""Remote slot recovery must exercise the registry's official recipient identity."""

from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


SCENARIO = runpy.run_path(
    str(Path(__file__).resolve().parents[5] / "contract/e2e/run-remote-drop-no-rebuild.py")
)
ADDRESS = "agent:remote-drop-bob:remote-drop-b:a.0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("uri", [ADDRESS, "agent:owner:node:remote-drop-driver", None])
def test_remote_delivery_uses_only_the_published_id_address(uri):
    sent_targets = []

    class Daemon:
        node_id = "remote-drop-b"

        def ps(self):
            return {"daemon": {"owner": "remote-drop-bob"}, "pendingMessages": [{"messageId": "m1"}]}

        def command(self, *args, **kwargs):
            if args[:2] == ("agent", "list"):
                return {"agents": [{"actor": SCENARIO["DRIVER"], "uri": uri}]}
            if args[:2] == ("message", "ack"):
                return {"acknowledged": True}
            sent_targets.append(args[args.index("--to") + 1])
            return {"messageId": "m1"}

    daemon = Daemon()
    if uri == ADDRESS:
        assert SCENARIO["_send_and_ack"](daemon, daemon, "probe") == "m1"
        assert sent_targets == [ADDRESS]
    else:
        with pytest.raises(AssertionError, match="id address"):
            SCENARIO["_send_and_ack"](daemon, daemon, "probe")
        assert sent_targets == []


@pytest.mark.parametrize("failure", ["endpoint", "login", "wait"])
def test_relay_and_daemons_are_reaped_after_incomplete_setup(tmp_path, monkeypatch, failure):
    run = SCENARIO["_run"]
    blocked = SCENARIO["PrerequisiteUnavailable"]
    calls = []

    def unavailable(*args):
        raise blocked("fixture unavailable")

    def wait_stopped():
        calls.append("wait")
        if failure == "wait":
            raise OSError("wait failed")

    role = SimpleNamespace(stop=lambda: calls.append("stop"), wait_stopped=wait_stopped)
    settings = SimpleNamespace(login=unavailable)
    monkeypatch.setitem(run.__globals__, "_build_sidecars", lambda _: ("sidecar", "relay", "sha"))
    monkeypatch.setitem(run.__globals__, "free_tcp_endpoint", unavailable if failure == "endpoint" else lambda: "")
    monkeypatch.setitem(run.__globals__, "mobe_executable", lambda: "mobe")
    monkeypatch.setitem(run.__globals__, "IsolatedDaemon", lambda *a, **kw: role)
    monkeypatch.setitem(run.__globals__, "_TAILCAT", {
        "_start_labrelay": lambda _: ("relay", {}),
        "_stop_labrelay": calls.append,
    })
    with pytest.raises(AssertionError if failure == "wait" else blocked):
        run(tmp_path, settings)
    assert calls == (["relay"] if failure == "endpoint" else ["stop", "wait", "stop", "wait", "relay"])
