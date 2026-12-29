"""Check that each upgrade result is backed by its own observed stage."""

from http.client import IncompleteRead
import json
import subprocess
from urllib.request import urlopen

import pytest

from contract.e2e.product import desktop_upgrade as upgrade


def test_short_response_stops_before_checksum_verification():
    data = b"x" * 4096
    with upgrade.mirror("stable", "mobe.whl", data, True) as address:
        with urlopen(f"{address}/wheel/stable/mobe.whl", timeout=5) as wheel:
            assert wheel.length == len(data)
            with pytest.raises(IncompleteRead) as caught:
                wheel.read()
            assert caught.value.partial == data[:512]


@pytest.mark.parametrize(
    "log",
    [
        b"uv tool install failed while downloading the packages",
        b"Installing the downloaded packages\nuv tool install failed",
    ],
)
def test_prepare_failure_or_generic_install_failure_is_not_an_interruption(
    tmp_path, monkeypatch, log
):
    trial = upgrade.Trial(tmp_path)
    failed = subprocess.CompletedProcess([], 1, stdout=log, stderr=b"")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: failed)
    assert not trial.install("stable", "mobe.whl", b"candidate", "install")


def test_channel_failure_keeps_evidence_of_successful_first_open(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    install = {"outcome": "BLOCKED"}
    channel = dict.fromkeys(["action", "outcome", "recovery", "57.6"], "BLOCKED")

    def channel_timeout(*args, **kwargs):
        (tmp_path / "desktop-ready").touch()
        (tmp_path / "channels.json").write_text(json.dumps({"action": "FAIL"}))
        raise subprocess.TimeoutExpired("node", 180)

    monkeypatch.setattr(subprocess, "run", channel_timeout)
    trial.desktop(install, channel, "0.5.7")
    assert install["outcome"] == "PASS"
    assert channel == {
        "action": "FAIL",
        "outcome": "BLOCKED",
        "recovery": "BLOCKED",
        "57.6": "BLOCKED",
    }


def test_nonzero_install_retry_fails_without_erasing_the_two_stages(
    tmp_path, monkeypatch
):
    trial = upgrade.Trial(tmp_path)
    install = dict.fromkeys(["action", "outcome", "recovery"], "BLOCKED")
    resume = {"download": "PASS", "install": "FAIL", "recovery": "BLOCKED"}

    def mismatch(command, **kwargs):
        assert command == ["sh", "install.sh"]
        return subprocess.CompletedProcess(
            command,
            1,
            stdout=b"Installing verified mobe.whl from track stable",
            stderr=b"Installed version mismatch: selected 0.5.7, installed 0.5.6.2",
        )

    monkeypatch.setattr(subprocess, "run", mismatch)
    assert not trial.retry("stable", "mobe.whl", b"candidate", install, resume)
    assert install == {"action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED"}
    assert resume == {"download": "PASS", "install": "FAIL", "recovery": "FAIL"}


def test_retry_timeout_does_not_invent_a_failed_install(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    install = {"action": "BLOCKED"}
    resume = {"download": "PASS", "install": "FAIL", "recovery": "BLOCKED"}

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 180)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        trial.retry("stable", "mobe.whl", b"candidate", install, resume)
    assert install == {"action": "BLOCKED"}
    assert resume == {"download": "PASS", "install": "FAIL", "recovery": "BLOCKED"}
