"""A refused Pi refresh stays owed and is published at the next daemon epoch."""


def test_pi_unsupported_cache_expires_on_new_daemon_epoch(tmp_path):
    from tests.daemon.harnesses.pi.extension._pi_attach_support import (
        SDK_AVAILABLE, TURN_REFRESH, carrier_for,
    )
    from tests.daemon.harnesses.pi.extension.test_pi_turn_refresh_extension import _wait_until

    assert SDK_AVAILABLE, "Pi protocol rig unavailable; report BLOCKED, not PASS"
    with carrier_for(tmp_path) as carrier:
        carrier.daemon.fail_next(TURN_REFRESH, "METHOD_NOT_FOUND")
        carrier.command({"cmd": "start"})
        carrier.wait_for_frames(TURN_REFRESH, 1)
        _wait_until(lambda: bool(carrier.daemon.refreshes_at("epoch-1")))
        carrier.daemon.epoch = "epoch-2"
        _wait_until(lambda: bool(carrier.daemon.refreshes_at("epoch-2")))
        polls = len(carrier.daemon.frames_for("message.pending.list"))
        _wait_until(lambda: len(carrier.daemon.frames_for("message.pending.list")) >= polls + 8)
        assert len(carrier.daemon.frames_for(TURN_REFRESH)) >= 3
        assert not [m for m in carrier.daemon.methods() if m.startswith("session.")]
