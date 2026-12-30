"""Check that each upgrade result is backed by its own observed stage."""

from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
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
    monkeypatch.setattr(upgrade, "run", lambda *a, **kw: failed)
    assert not trial.install("stable", "mobe.whl", b"candidate", "install")


def test_channel_failure_keeps_evidence_of_successful_first_open(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    install = {"outcome": "BLOCKED"}
    channel = dict.fromkeys(["action", "outcome", "recovery", "57.6"], "BLOCKED")

    def channel_timeout(*args, **kwargs):
        (tmp_path / "desktop-ready").touch()
        (tmp_path / "channels.json").write_text(json.dumps({"action": "FAIL"}))
        raise subprocess.TimeoutExpired("node", 180)

    monkeypatch.setattr(upgrade, "run", channel_timeout)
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

    monkeypatch.setattr(upgrade, "run", mismatch)
    assert not trial.retry("stable", "mobe.whl", b"candidate", install, resume)
    assert install == {"action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED"}
    assert resume == {"download": "PASS", "install": "FAIL", "recovery": "FAIL"}


def test_retry_timeout_does_not_invent_a_failed_install(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    install = {"action": "BLOCKED"}
    resume = {"download": "PASS", "install": "FAIL", "recovery": "BLOCKED"}

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 180)

    monkeypatch.setattr(upgrade, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        trial.retry("stable", "mobe.whl", b"candidate", install, resume)
    assert install == {"action": "BLOCKED"}
    assert resume == {"download": "PASS", "install": "FAIL", "recovery": "BLOCKED"}


@pytest.fixture(params=["simulated"] + (["native"] if hasattr(os, "killpg") else []))
def cleanup_session(request, monkeypatch):
    """Exercise session ownership everywhere and real process groups where available."""
    if request.param == "native":
        return None

    child = Mock(pid=42, returncode=None, stdin=BytesIO(), stdout=BytesIO(), stderr=BytesIO())
    child.sent = []
    child.ignore_term = False

    def start(command, **kwargs):
        assert kwargs["start_new_session"] is True
        child.command = command
        return child

    def group(pid):
        assert pid == child.pid
        if child.returncode is not None:
            raise ProcessLookupError
        return pid

    def send(pid, sig):
        group(pid)
        child.sent.append(sig)
        if not (child.ignore_term and sig == signal.SIGTERM):
            child.returncode = -sig

    def wait(timeout):
        if child.returncode is None:
            raise subprocess.TimeoutExpired(child.command, timeout)
        return child.returncode

    child.wait.side_effect = wait
    monkeypatch.setattr(upgrade, "os", SimpleNamespace(
        getpgid=group, getpgrp=lambda: 17, killpg=send, environ=os.environ, pathsep=os.pathsep,
    ))
    monkeypatch.setattr(upgrade, "signal", SimpleNamespace(SIGTERM=signal.SIGTERM, SIGKILL=9))
    monkeypatch.setattr(upgrade, "subprocess", SimpleNamespace(
        Popen=start, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired,
        CompletedProcess=subprocess.CompletedProcess,
    ))
    return child


def test_reader_cleanup_stops_the_inbox_command_before_handover(tmp_path, cleanup_session):
    trial = upgrade.Trial(tmp_path)
    if cleanup_session is not None:
        with trial.reader() as reader:
            assert reader.command[-2:] == [trial.bin, tmp_path / "external-inbox.json"]
        assert reader.sent == [signal.SIGTERM]
        assert reader.stdin.closed
        reader.wait.assert_called_once()
        return
    trial.bin.parent.mkdir()
    stopped = tmp_path / "stopped"
    code = (
        "import pathlib, signal, sys, time\n"
        "def stopped(*args):\n"
        "    pathlib.Path(sys.argv[1]).touch()\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stopped)\n"
        "print('ready', flush=True)\n"
        "time.sleep(3)\n"
    )
    command = shlex.join([sys.executable, "-I", "-c", code, str(stopped)])
    trial.bin.write_text(f'#!/bin/sh\nexec {command}\n')
    trial.bin.chmod(0o700)
    with trial.reader() as reader:
        inbox = tmp_path / "external-inbox.json"
        end = time.monotonic() + 5
        while not inbox.exists() or not inbox.stat().st_size:
            assert time.monotonic() < end
            time.sleep(0.01)
    assert reader.returncode is not None
    assert reader.stdin.closed
    assert stopped.exists()


@pytest.mark.parametrize("private", [False, True])
def test_interruption_escalates_and_waits_before_recording_evidence(tmp_path, monkeypatch, private):
    tools = tmp_path / "tools"
    old = tools / "mobe/lib/python3.12/site-packages/mobe-0.5.6.2.dist-info/METADATA"
    old.parent.mkdir(parents=True)
    old.touch()
    (tmp_path / "prepared").touch()
    candidate = tmp_path / ".mobe-install-trial/tools"
    monkeypatch.setenv("UV_TOOL_DIR", str(candidate if private else tools))
    events = []

    class SlowExit:
        returncode = None

        def __init__(self, *args, **kwargs):
            if private:
                (candidate / "mobe").mkdir(parents=True)
                (candidate / "mobe/pyvenv.cfg").touch()
            else:
                old.unlink()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def poll(self):
            return self.returncode

        def terminate(self):
            events.append("terminate")

        def kill(self):
            events.append("kill")

        def wait(self, timeout):
            assert timeout > 0
            assert not (tmp_path / "interrupted").exists()
            events.append("wait")
            if "kill" not in events:
                raise subprocess.TimeoutExpired("uv", timeout)
            self.returncode = -9
            return self.returncode

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("forwarded an installation after prefetch"))
    monkeypatch.setattr(subprocess, "Popen", SlowExit)
    assert upgrade.interrupt_target(tmp_path, "uv", ["tool", "install", "--offline"]) == 75
    assert events == ["terminate", "wait", "kill", "wait"]
    assert (tmp_path / "interrupted").exists()
    assert old.exists() is private
    if private:
        assert upgrade.interrupt_target(tmp_path, "uv", ["tool", "install"]) == 75
        assert events == ["terminate", "wait", "kill", "wait"]


def test_probe_timeout_reaps_a_term_resistant_child(tmp_path, monkeypatch, cleanup_session):
    if cleanup_session is not None:
        cleanup_session.ignore_term = True
        with upgrade.owned(["probe"]) as child:
            assert child.returncode is None
        assert child.sent == [signal.SIGTERM, upgrade.signal.SIGKILL]
        assert child.wait.call_count == 2
        assert child.returncode == -upgrade.signal.SIGKILL
        return
    monkeypatch.setattr(upgrade, "TERM_GRACE", 0.1)
    marker = tmp_path / "ready"
    code = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "pathlib.Path(sys.argv[1]).touch()\n"
        "time.sleep(8)\n"
    )
    with upgrade.owned([sys.executable, "-I", "-c", code, str(marker)]) as process:
        end = time.monotonic() + 5
        while not marker.exists():
            assert time.monotonic() < end
            time.sleep(0.01)
    assert process.returncode == -signal.SIGKILL
    with pytest.raises(ChildProcessError):
        os.waitpid(process.pid, os.WNOHANG)


def test_failed_reaping_keeps_earlier_evidence_and_blocks_completion(tmp_path, monkeypatch):
    request = {
        "token": "test", "sha": "a" * 40, "batch": "local",
        "cases": {"F33.03": ["download", "install", "recovery", "outcome"]},
    }
    output = tmp_path / "result"
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps(request))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(output))
    monkeypatch.setattr(upgrade.tempfile, "tempdir", str(tmp_path))

    def incomplete(request, results, root, resources):
        results["F33.03"].update(download="PASS", install="FAIL")
        (root / "still-open").touch()
        raise upgrade.CleanupError

    monkeypatch.setattr(upgrade, "exercise", incomplete)
    upgrade.main()
    assert list(tmp_path.glob("upgrade-*/still-open"))
    assert json.loads(output.read_bytes())["results"]["F33.03"] == {
        "download": "PASS", "install": "FAIL", "recovery": "BLOCKED", "outcome": "BLOCKED",
    }


def test_deadline_reserves_teardown_before_another_command(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    trial.deadline = time.monotonic() - 1
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("started too late"))
    with pytest.raises(TimeoutError):
        trial.cli("version")


def test_completed_process_is_reaped_with_both_streams_captured(cleanup_session):
    if cleanup_session is not None:
        def complete(timeout):
            cleanup_session.returncode = 0
            return b"ok\n", b"warning\n"
        cleanup_session.communicate.side_effect = complete
    command = [sys.executable, "-I", "-c", "import sys; print('ok'); print('warning', file=sys.stderr)"]
    result = upgrade.run(command, timeout=15, env={}, check=True)
    if cleanup_session is not None:
        assert cleanup_session.stdout.closed and cleanup_session.stderr.closed
        cleanup_session.wait.assert_called_once()
        assert not cleanup_session.sent
    assert (result.returncode, result.stdout, result.stderr) == (0, b"ok\n", b"warning\n")


def test_recycled_process_number_never_receives_a_signal(monkeypatch):
    process = subprocess.CompletedProcess([], 0)
    process.pid = 42
    monkeypatch.setattr(upgrade, "os", SimpleNamespace(
        getpgrp=lambda: 17, getpgid=lambda pid: pid, killpg=lambda *a: pytest.fail("signaled another session"),
    ))
    with pytest.raises(upgrade.CleanupError):
        upgrade.signal_group(process, process.pid, signal.SIGTERM)


def test_unreaped_command_does_not_become_a_success(monkeypatch):
    monkeypatch.setattr(upgrade, "signal", SimpleNamespace(SIGTERM=signal.SIGTERM, SIGKILL=9))
    signals = []

    class Stuck:
        def wait(self, timeout):
            assert timeout > 0
            raise subprocess.TimeoutExpired("command", timeout)

    monkeypatch.setattr(upgrade, "signal_group", lambda proc, group, sig: signals.append(sig))
    with pytest.raises(upgrade.CleanupError):
        upgrade.reap(Stuck(), 1)
    assert signals == [signal.SIGTERM, upgrade.signal.SIGKILL]


def test_probe_cleanup_failure_does_not_erase_earlier_partial_results(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    install = {"outcome": "BLOCKED"}
    channel = dict.fromkeys(["action", "outcome", "recovery", "57.6"], "BLOCKED")

    def incomplete(*args, **kwargs):
        (tmp_path / "desktop-ready").touch()
        (tmp_path / "channels.json").write_text(json.dumps({"action": "FAIL"}))
        raise upgrade.CleanupError

    monkeypatch.setattr(upgrade, "run", incomplete)
    with pytest.raises(upgrade.CleanupError):
        trial.desktop(install, channel, "0.5.7")
    assert install["outcome"] == "PASS"
    assert channel == {
        "action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED", "57.6": "BLOCKED",
    }


def test_directory_cleanup_failure_preserves_the_report(tmp_path, monkeypatch):
    request = {
        "token": "test", "sha": "a" * 40, "batch": "local",
        "cases": {"F01.02": ["action", "outcome", "recovery"]},
    }
    output = tmp_path / "result"
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps(request))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(output))
    monkeypatch.setattr(upgrade.tempfile, "tempdir", str(tmp_path))

    def complete(request, results, root, resources):
        results["F01.02"].update(action="PASS", outcome="PASS", recovery="PASS")

    def deny(root):
        assert root.parent == tmp_path
        raise PermissionError

    monkeypatch.setattr(upgrade, "exercise", complete)
    with monkeypatch.context() as context:
        context.setattr(upgrade.shutil, "rmtree", deny)
        upgrade.main()
    assert json.loads(output.read_bytes())["results"]["F01.02"] == {
        "action": "PASS", "outcome": "BLOCKED", "recovery": "PASS",
    }


def test_final_version_probe_requires_verified_exit(tmp_path, monkeypatch):
    trial = upgrade.Trial(tmp_path)
    channel = dict.fromkeys(["action", "outcome", "recovery", "57.6"], "BLOCKED")
    (tmp_path / "channels.json").write_text(json.dumps({"57.6": "PASS"}))

    def incomplete(*args, **kwargs):
        raise upgrade.CleanupError

    monkeypatch.setattr(upgrade, "run", lambda *a, **kw: None)
    monkeypatch.setattr(trial, "cli", incomplete)
    with pytest.raises(upgrade.CleanupError):
        trial.desktop({}, channel, "0.5.7")
    assert channel["57.6"] == "BLOCKED"


@pytest.mark.parametrize("error", [TimeoutError(), subprocess.TimeoutExpired("version", 40)])
def test_old_tool_timeout_preserves_observed_stages_and_leaves_the_rest_blocked(
    tmp_path, monkeypatch, error
):
    request = {
        "token": "test", "sha": "a" * 40, "batch": "local",
        "cases": {"F33.03": ["action", "outcome", "recovery", "download", "install"]},
    }
    output = tmp_path / "result"
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps(request))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(output))
    monkeypatch.setattr(upgrade.tempfile, "tempdir", str(tmp_path))

    def timeout(*args):
        raise error

    def interrupted(request, results, root, resources):
        trial = upgrade.Trial(root)
        trial.record.parent.mkdir(parents=True)
        trial.record.write_bytes(b"receipt")
        monkeypatch.setattr(trial, "cli", timeout)
        resume = results["F33.03"]
        resume["download"] = "PASS"
        resume["install"] = "PASS" if trial.old_usable(b"receipt", ()) else "FAIL"

    monkeypatch.setattr(upgrade, "exercise", interrupted)
    upgrade.main()
    assert json.loads(output.read_bytes())["results"]["F33.03"] == {
        "download": "PASS", "install": "BLOCKED", "action": "BLOCKED",
        "outcome": "BLOCKED", "recovery": "BLOCKED",
    }


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_wrong_old_tool_is_still_a_failure(tmp_path, monkeypatch, missing):
    trial = upgrade.Trial(tmp_path)
    trial.record.parent.mkdir(parents=True)
    trial.record.write_bytes(b"receipt")

    def version(*args):
        if missing:
            raise FileNotFoundError
        return {"packageVersion": "0.5.7"}

    monkeypatch.setattr(trial, "cli", version)
    assert not trial.old_usable(b"receipt", ())


def test_run_timeout_reaps_a_same_group_descendant(tmp_path, cleanup_session):
    if cleanup_session is not None:
        cleanup_session.communicate.side_effect = subprocess.TimeoutExpired("sh", 2)
        with pytest.raises(subprocess.TimeoutExpired):
            upgrade.run(["sh", "-c", "probe"], env={"HOME": str(tmp_path)}, timeout=2)
        assert cleanup_session.sent == [signal.SIGTERM]
        cleanup_session.wait.assert_called_once()
        assert cleanup_session.stdout.closed and cleanup_session.stderr.closed
        return
    marker = tmp_path / "terminated"
    code = (
        "import pathlib, signal, sys, time\n"
        "def stop(*args):\n"
        "    pathlib.Path(sys.argv[1]).touch()\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "time.sleep(10)\n"
    )
    child = shlex.join([sys.executable, "-I", "-c", code, str(marker)])
    with pytest.raises(subprocess.TimeoutExpired):
        upgrade.run(["sh", "-c", child + "; exit 0"], env={"HOME": str(tmp_path)}, timeout=2)
    assert marker.exists()


def test_deferred_offer_requires_two_fresh_checks_and_catches_download(tmp_path):
    filename = "mobe-0.5.7-cp312-abi3-macosx_13_0_arm64.whl"
    offered = filename.replace("0.5.7", "999.0.0")
    marker = tmp_path / "defer-offer"
    with upgrade.mirror("stable", filename, b"installed", False, tmp_path) as address:
        base = f"{address}/wheel/stable"
        for stage, version in (("first", "999.0.0"), ("second", "999.0.1")):
            marker.write_text(stage)
            with urlopen(f"{base}/SHA256SUMS", timeout=5) as response:
                digest, name = response.read().decode().split()
            assert name == filename.replace("0.5.7", version)
            assert digest != sha256(b"installed").hexdigest()
            assert (tmp_path / f"defer-{stage}").exists()
        assert not (tmp_path / "defer-download").exists()
        with pytest.raises(HTTPError) as caught:
            urlopen(f"{base}/{offered}", timeout=5)
        assert caught.value.code == 404
        assert (tmp_path / "defer-download").exists()
        marker.unlink()
        with urlopen(f"{base}/SHA256SUMS", timeout=5) as response:
            assert response.read().decode().split()[1] == filename


@pytest.mark.parametrize(
    ("problem", "expected"),
    [("ok", "PASS"), ("changed", "FAIL"), ("download", "FAIL"), ("missing", "FAIL"), ("timeout", "BLOCKED"), ("receipt", "FAIL"), ("unreadable", "BLOCKED")],
)
def test_defer_requires_unchanged_installation_and_group_message(tmp_path, monkeypatch, problem, expected):
    trial = upgrade.Trial(tmp_path)
    trial.record.parent.mkdir(parents=True)
    trial.record.write_text(json.dumps({"track": "stable"}))
    saved = dict.fromkeys(["action", "outcome", "recovery"], "BLOCKED")
    observed = dict.fromkeys(saved, "PASS")
    (tmp_path / "defer.json").write_text(json.dumps(observed))
    if problem == "download":
        (tmp_path / "defer-download").touch()
    if problem == "receipt":
        trial.record.unlink()
    if problem == "unreadable":
        trial.record.write_text("invalid")
    if problem == "changed":
        trial.record.write_text(json.dumps({"track": "internal"}))

    def cli(*args):
        if problem == "timeout":
            raise subprocess.TimeoutExpired("version", 1)
        if args[0] == "version":
            return {"packageVersion": "0.5.7"}
        assert args[:2] == ("message", "history")
        assert "g.original" in args
        return {"entries": [] if problem == "missing" else [{"message": "升级前的群消息"}, {"message": "暂缓更新后继续聊天"}]}

    monkeypatch.setattr(trial, "cli", cli)
    trial.defer_results(saved, "g.original", "0.5.7", {"track": "stable"})
    assert saved["action"] == "PASS"
    assert saved["outcome"] == expected
    assert saved["recovery"] == "PASS"


@pytest.mark.parametrize("partial", [True, False])
def test_download_is_a_failure_even_with_incomplete_desktop_report(tmp_path, partial):
    trial = upgrade.Trial(tmp_path)
    saved = dict.fromkeys(["action", "outcome", "recovery"], "BLOCKED")
    (tmp_path / "defer-download").touch()
    if partial:
        (tmp_path / "defer.json").write_text("{")
    trial.defer_results(saved, "g.original", "0.5.7", {})
    assert saved == {"action": "BLOCKED", "outcome": "FAIL", "recovery": "BLOCKED"}


@pytest.mark.parametrize("unclean", [True, False])
def test_interrupted_deferral_keeps_download_failure_and_isolates_channel(tmp_path, monkeypatch, unclean):
    trial = upgrade.Trial(tmp_path)
    trial.record.parent.mkdir(parents=True)
    trial.record.write_text("{}")
    saved = dict.fromkeys(["action", "outcome", "recovery"], "BLOCKED")
    marker = tmp_path / "defer-offer"

    def interrupted(*args, **kwargs):
        marker.write_text("first")
        (tmp_path / "defer-download").touch()
        if unclean:
            raise upgrade.CleanupError
        raise subprocess.TimeoutExpired("node", 10)

    monkeypatch.setattr(upgrade, "run", interrupted)
    monkeypatch.setattr(trial, "cli", lambda *args: pytest.fail("do not launch a CLI during cleanup"))
    if unclean:
        with pytest.raises(upgrade.CleanupError):
            trial.defer({}, saved, "g.original", "0.5.7")
    else:
        trial.defer({}, saved, "g.original", "0.5.7")
    assert marker.exists() is unclean
    assert saved["outcome"] == "FAIL"


@pytest.mark.parametrize("change", ["missing", "id", "actor", "duplicate", "extra"])
def test_group_data_must_survive_the_retry_and_interruption(tmp_path, monkeypatch, change):
    trial = upgrade.Trial(tmp_path)
    trial.group_id = "g.original"
    old = {"message": "升级前的群消息", "messageId": "old", "from": upgrade.ACTOR}
    history = [old]

    def cli(*args, env=None, timeout=40):
        del env, timeout
        if args[0] == "agent":
            return {"agents": [{"actor": "external", "uri": "test-agent"}]}
        if args[1] == "conversation":
            return {"conversations": [{"peer": "test-agent", "conversationId": "dm"}, {"conversationId": "g.original"}]}
        if "g.original" in args:
            assert args[-1] == upgrade.ACTOR
            return {"entries": history}
        return {"entries": [{"messageId": "before", "message": "before upgrade"}]}

    monkeypatch.setattr(trial, "cli", cli)
    snapshot = trial.snapshot()
    history[:] = {
        "missing": [],
        "id": [old | {"messageId": "new"}],
        "actor": [old | {"from": "other"}],
        "duplicate": [old, old],
        "extra": [old, {"message": "暂缓更新后继续聊天"}],
    }[change]
    assert (trial.snapshot() == snapshot) is (change == "extra")
