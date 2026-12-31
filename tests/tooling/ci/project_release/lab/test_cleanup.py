"""Unconfirmed daemon shutdown must not lose either its root or a real failure."""

from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
import shutil
import sys

import pytest
import yaml

from scripts.ci.project_release import catalog, device_jobs, paired
from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release.lab import entry, fixtures
from tests.tooling.ci.project_release.devices.test_device_jobs import (
    GOOD,
    identity,
    inventory,
)


class Daemon:
    """Stub only. Tests can remove its retained root without a live process."""

    def __init__(self, fault):
        self.calls = []
        self.fault = fault

    def stop(self):
        self.calls.append("stop")
        if self.fault == "stop":
            raise RuntimeError("private-account")

    def wait_stopped(self, timeout):
        self.calls.append(("wait", timeout))
        if self.fault == "timeout":
            raise TimeoutError("private-account")


@pytest.mark.parametrize("fault", ["stop", "timeout", "ok"])
@pytest.mark.parametrize("failed", ["member", "sender"])
def test_all_actors_checked_and_only_confirmed_roots_deleted(tmp_path, fault, failed):
    pending = set()
    first, second = "member", "sender"
    daemons = {n: Daemon(fault if n == failed else "ok") for n in (first, second)}
    root = None
    try:
        with pytest.raises(
            (TimeoutError, RuntimeError) if fault != "ok" else LookupError
        ):
            with fixtures.roots(tmp_path, "c" * 64, "A", pending) as (root, scope):
                fixtures.write(scope, {"labId": root.name})
                with ExitStack() as stack:
                    for name, daemon in daemons.items():
                        stack.enter_context(fixtures.supervise(daemon, name, pending))
                    assert pending == {"member", "sender"}
                    raise LookupError("adapter interrupted")
        assert not scope.exists()
        assert all(d.calls == ["stop", ("wait", 30)] for d in daemons.values())
        if fault == "ok":
            assert not root.exists() and not pending
        else:
            assert pending == {failed}
            assert root.is_dir() and not root.stat().st_mode & 0o077
            assert (root / failed / "scope.json").exists()
            with pytest.raises(ValueError):
                with fixtures.roots(tmp_path, "d" * 64, "A", pending):
                    pytest.fail("started another fixture")
    finally:
        if root and root.exists():
            shutil.rmtree(root)


def two_case_worker(monkeypatch, tmp_path, role):
    info = identity()
    first = inventory(monkeypatch)
    second = replace(first, code="F26.04")
    monkeypatch.setattr(catalog, "load", lambda _: [first, second])
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9443")
    monkeypatch.setattr(entry, "trust", lambda *_: object())
    monkeypatch.setenv("PAIR_ROLE", role)
    for k, field in (
        ("GITHUB_SHA", "controller"),
        ("GITHUB_RUN_ID", "run"),
        ("GITHUB_RUN_ATTEMPT", "attempt"),
    ):
        monkeypatch.setenv(k, info[field])
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    work = tmp_path / "product-release"
    work.mkdir()
    cli.save(work / "installed.json", info["installed"])
    monkeypatch.setattr(device_jobs, "read_plan", lambda _: {"identity": info})
    monkeypatch.setattr(sys, "argv", ["device_jobs", "run"])
    return info, first, second, work


@pytest.mark.parametrize("fault", ["stop", "timeout"])
@pytest.mark.parametrize("outcome", ["PASS", "FAIL"])
def test_worker_quarantines_and_retains_real_failures(
    monkeypatch, tmp_path, capsys, fault, outcome
):
    info, first, second, work = two_case_worker(monkeypatch, tmp_path, "A")
    visited = []

    @contextmanager
    def prepare(work, meta, role, code, progress):
        visited.append(code)
        progress["sameSpace"] = True
        with fixtures.supervise(Daemon(fault), "member", progress["pending"]):
            yield

    def launch(*args, **kwargs):
        return {
            first.code: {
                "status": outcome,
                "checks": {**GOOD["checks"], "action": outcome},
            }
        }

    monkeypatch.setattr(entry, "prepare", prepare)
    monkeypatch.setattr(device_jobs.execute, "run_file", launch)
    assert device_jobs.main() == 1
    assert visited == [first.code]
    assert "receipt=true" in (tmp_path / "out").read_text().splitlines()
    data = (work / "receipt.json").read_text()
    assert "private-account" not in data + capsys.readouterr().out
    result = json.loads(data)
    assert set(result["cases"]) == {first.code}
    expected = "FAIL" if outcome == "FAIL" else "BLOCKED"
    assert paired.evaluate(first, info, {"A": result})["status"] == expected
    monkeypatch.setenv("PAIR_JOBS_RESULT", "failure")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    dest = work / "receipts/device-55-3-A"
    dest.mkdir(parents=True)
    shutil.copyfile(work / "receipt.json", dest / "receipt.json")
    data = {"identity": info, "single": {first.code: GOOD, second.code: GOOD}}
    assert device_jobs.collect(work, data) == 1
    report = cli.read(work / "report/verdict.json")
    assert report["verdict"] == "BLOCKED"
    assert report["cases"][first.code]["status"] == expected
    assert report["cases"][second.code]["status"] == "BLOCKED"


def test_upload_uses_validated_receipt_even_when_key_cleanup_fails():
    doc = yaml.load(
        (catalog.ROOT / ".github/workflows/project-release.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    steps = doc["jobs"]["devices"]["steps"]
    (run,) = [s for s in steps if "device_jobs run" in s.get("run", "")]
    (cleanup,) = [s for s in steps if "key.pem" in s.get("run", "")]
    (upload,) = [
        s for s in steps if s.get("with", {}).get("path", "").endswith("/receipt.json")
    ]
    assert steps.index(run) < steps.index(cleanup) < steps.index(upload)
    assert cleanup["if"].startswith("always()") and "continue-on-error" not in cleanup
    assert upload.get("if") == "always() && steps.device.outputs.receipt == 'true'"
    assert run["id"] == "device" and "continue-on-error" not in run
    assert upload["with"]["path"] == "${{ runner.temp }}/product-release/receipt.json"
    assert upload["with"]["name"].endswith("-${{ env.PAIR_ROLE }}")
    assert doc["jobs"]["aggregate"]["env"]["PAIR_JOBS_RESULT"] == (
        "${{ needs.acceptance.outputs.managed == 'true' && (needs.managed-macos.result == 'success' && "
        "needs.managed-linux.result == 'success' && 'success' || 'failure') || "
        "needs.devices.result }}"
    )


@pytest.mark.parametrize("fault", ["stop", "timeout"])
def test_launch_error_keeps_unconfirmed_private_home(
    tmp_path, monkeypatch, fault, capsys
):
    """Exercise the real fixture stack, including a failure before actor yields."""
    from contextlib import nullcontext
    from types import SimpleNamespace as NS
    from scripts.ci.project_release.lab import link, channel

    bases = []
    daemon = Daemon(fault)
    daemon.prepare_role_environment = lambda: None

    def construct(executable, root, name, **kwargs):
        bases.append(root.parent)
        return daemon

    def fail_login(*args, **kwargs):
        raise RuntimeError("private-account")

    binary = tmp_path / "_bin/mobe-tailcat"
    binary.parent.mkdir()
    binary.touch(mode=0o700)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "mobe", NS(__file__=str(tmp_path / "__init__.py")))
    monkeypatch.setitem(
        sys.modules,
        "_service_grant_runtime",
        NS(ServiceGrantDaemon=construct, require_role_profile=None),
    )
    monkeypatch.setitem(
        sys.modules, "_tailcat_isolation", NS(require_tailcat_forwarding_isolation=None)
    )
    monkeypatch.setitem(sys.modules, "_service_grant_scenario", NS(TAILCAT={}))
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9443")
    monkeypatch.setattr(
        link, "dial", lambda *_: nullcontext(NS(settimeout=lambda _: None))
    )
    monkeypatch.setattr(channel, "Services", lambda *_: nullcontext(None))
    monkeypatch.setattr(
        fixtures, "recipient", lambda *_: nullcontext((NS(login=fail_login), {}))
    )
    try:
        result = entry.run(
            tmp_path, identity(), "B", "F26.04", lambda: pytest.fail("launched")
        )
        assert result["status"] == "BLOCKED"
        assert len(bases) == 1 and bases[0].is_dir()
        assert not bases[0].stat().st_mode & 0o077
        assert daemon.calls == ["stop", ("wait", 30)]
        assert "private-account" not in str(result) + capsys.readouterr().out
        assert not list(tmp_path.rglob("scope.json"))
    finally:
        for base in bases:
            if base.exists():
                shutil.rmtree(base)


@pytest.mark.parametrize("reply", [{}, {"stopped": False}, None])
def test_peer_must_finish_shutdown_before_another_case(reply):
    pending = set()

    class Peer:
        def send(self, step, data):
            assert step == "stopped" and data == {} and pending

        def receive(self, step):
            assert step == "stopped"
            if reply is None:
                raise ConnectionError("peer did not confirm shutdown")
            return reply

    if reply == {}:
        entry.confirm_stopped(Peer(), pending)
        assert not pending
    else:
        with pytest.raises((ConnectionError, ValueError)):
            entry.confirm_stopped(Peer(), pending)
        assert pending
        with pytest.raises(ValueError):
            with fixtures.roots(None, "f" * 64, "A", pending):
                pytest.fail("continued after peer cleanup failure")


@pytest.mark.parametrize("invalid", ["batch", "write"])
def test_unverified_or_unwritten_receipt_cannot_enable_upload(
    tmp_path, monkeypatch, invalid
):
    monkeypatch.delenv(entry.ENDPOINT, raising=False)
    info = identity()
    for name, field in (
        ("GITHUB_SHA", "controller"),
        ("GITHUB_RUN_ID", "run"),
        ("GITHUB_RUN_ATTEMPT", "attempt"),
    ):
        monkeypatch.setenv(name, info[field])
    work = tmp_path / "product-release"
    work.mkdir()
    cli.save(work / "installed.json", info["installed"])
    inventory(monkeypatch, registered=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("PAIR_ROLE", "B")
    monkeypatch.setattr(sys, "argv", ["device_jobs", "run"])
    monkeypatch.setattr(device_jobs, "read_plan", lambda _: {"identity": info})
    if invalid == "batch":
        info["batch"] = "0" * 64
    else:
        (work / "receipt.json").mkdir()
    assert device_jobs.main() == 1
    assert not (tmp_path / "output").exists()


class ControlPeer:
    """Loop real Exchange frames back, with a fault at one protocol boundary."""

    def __init__(self, fault, events):
        self.fault, self.events = fault, events
        self.buffer = b""

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        session, step, _ = json.loads(data[4:])
        self.events.append(step)
        if self.fault == "finished-send" and step == "finished":
            raise BrokenPipeError("private-account")
        if self.fault == step:
            return
        if self.fault == "wrong-session" and step == "stopped":
            payload = json.dumps([session[::-1], step, {}]).encode()
            data = len(payload).to_bytes(4, "big") + payload
        self.buffer = data

    def recv(self, n):
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data


@pytest.mark.parametrize("role", ["A", "B"])
@pytest.mark.parametrize("outcome", ["FAIL", "PASS"])
@pytest.mark.parametrize(
    "fault",
    [
        "finished-send",
        "finished",
        "service-check",
        "service-exit",
        "stopped",
        "wrong-session",
        "socket-exit",
        "ok",
    ],
)
def test_real_prepare_requires_shutdown_before_the_next_case(
    tmp_path, monkeypatch, capsys, fault, outcome, role
):
    """Keep prepare, Exchange, home discovery, room lifetime and the actual worker."""
    from contextlib import nullcontext
    import socket
    from scripts.ci.project_release.lab import channel, link, rooms

    info, first, second, work = two_case_worker(monkeypatch, tmp_path, role)
    events, homes = [], []
    monkeypatch.setattr(sys, "path", list(sys.path))

    @contextmanager
    def dial(*args):
        events.append("open")
        yield ControlPeer(fault, events)
        if fault == "socket-exit":
            raise ConnectionError("private-account")
        events.append("closed")

    class Services:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def check(self):
            if events[-1] == "finished" and fault == "service-check":
                raise ConnectionError("private-account")

        def __exit__(self, *args):
            events.append("services-exit")
            if fault == "service-exit":
                raise OSError("private-account")

    @contextmanager
    def actor(base, name, accounts, derp, index, pending):
        homes.append(base)
        home = base / name
        (home / "home").mkdir(mode=0o700)
        (home / "state").mkdir(mode=0o700)
        path = home / "state/daemon.sock"
        with fixtures.supervise(Daemon("ok"), name, pending):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(path))
                path.chmod(0o600)
                yield object(), {}
        events.append("actor-exit")

    def launch(test, cases, *args, **kwargs):
        events.append(cases[0].code)
        return {
            cases[0].code: {
                "status": outcome,
                "checks": {**GOOD["checks"], "action": outcome},
            }
        }

    monkeypatch.setattr(link, "dial", dial)
    monkeypatch.setattr(channel, "Services", Services)
    monkeypatch.setattr(fixtures, "owner", lambda *_: nullcontext((None, {})))
    monkeypatch.setattr(fixtures, "recipient", lambda *_: nullcontext((None, {})))
    monkeypatch.setattr(fixtures, "actor", actor)
    monkeypatch.setattr(rooms, "create", lambda *_: ("org", ["one", "two"]))
    monkeypatch.setattr(rooms, "accept", lambda *_: ("org", ["one", "two"]))
    monkeypatch.setattr(rooms, "check_rooms", lambda *_: None)
    monkeypatch.setattr(rooms, "home", lambda *_: "shared")
    monkeypatch.setattr(device_jobs.execute, "run_file", launch)
    code = device_jobs.main()
    assert first.code in events
    assert homes and not any(base.exists() for base in homes)
    assert not list(work.rglob("scope.json"))
    receipt = cli.read(work / "receipt.json")
    assert "receipt=true" in (tmp_path / "out").read_text().splitlines()
    assert "private-account" not in str(receipt) + capsys.readouterr().out
    cases = receipt["cases"]
    if fault == "ok":
        assert code == 0 and set(cases) == {first.code, second.code}
        assert all(result["status"] == outcome for result in cases.values())
        assert (
            events.count("open")
            == events.count("stopped")
            == events.count("closed")
            == 2
        )
        boundary = events.index("closed")
        assert (
            events.index("actor-exit")
            < events.index("services-exit")
            < events.index("stopped")
            < boundary
        )
        assert events[boundary + 1] == "open" and second.code in events
    else:
        assert code == 1 and events.count("open") == 1
        assert set(cases) == {first.code} and second.code not in events
        expected = "FAIL" if outcome == "FAIL" else "BLOCKED"
        assert cases[first.code]["status"] == expected
        assert paired.evaluate(first, info, {role: receipt})["status"] == expected
