"""One disposable local daemon, two test principals and a repository-pinned hc."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from mobe.kernel import connect_local_ipc, hc_core_socket_path, host_hc_release_target
from mobe.identity import DeviceRecord, write_device_record
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.runtime.environment import UNIT_USER_ID, transport_choice
from mobe.core.app.terminals.acquisition import (
    extract_hc_archive,
    installed_hc_executable,
    load_bundled_hc_lock,
)
from .host import Host, Installation


OWNER, NODE = "connector-test", "local-a"
OPERATOR = "user:u." + UNIT_USER_ID


def provision(d, public, archive):
    for name in ("user", "tmp", "home", "state"):
        (d / name).mkdir(mode=0o700)
    home = d / "home"
    commit_test_account(
        home, owner=OWNER, issuer="https://issuer.example.test", user_id=UNIT_USER_ID
    )
    write_device_record(
        home,
        DeviceRecord(
            NODE,
            OWNER,
            "nodekey:test-server",
            "nodekey:test-client",
            key_generation=2,
            device_uid=uuid.uuid4().hex,
            name="Isolated",
        ),
    )
    (d / "verified").write_bytes(public)
    lock = load_bundled_hc_lock()
    target = host_hc_release_target()
    pin = lock.target(target)
    package = archive.read_bytes()
    if len(package) != pin.size or hashlib.sha256(package).hexdigest() != pin.sha256:
        raise ValueError("Archive does not match this checkout's hc lock")
    checked = d / "archive.tar.gz"
    checked.write_bytes(package)
    extract_hc_archive(checked, target, home, lock.version)
    return installed_hc_executable(lock.version, home)


def settings(d):
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "XDG_STATE_HOME": str(d / "user" / "state"),
        "XDG_CONFIG_HOME": str(d / "user" / "config"),
        "XDG_DATA_HOME": str(d / "user" / "data"),
        "XDG_CACHE_HOME": str(d / "user" / "cache"),
    }
    env.update(
        HOME=str(d / "user"),
        TMPDIR=str(d / "tmp"),
        MOBE_HOME=str(d / "home"),
        HARNESS_STATE_DIR=str(d / "state"),
        MOBE_NETWORK_ISOLATED="1",
        MOBE_ZENOH_LISTEN="",
        MOBE_ZENOH_CONNECT="",
        MOBE_PEER_DISCOVERY="0",
        MOBE_NODE_ID=NODE,
        MOBE_LINKS_BYPASS="0",
        MOBE_SENDER_AUTH_MODE="enforce",
        MOBE_SERVICE_AUTOINSTALL="0",
        MOBE_TEST_TMP_ROOT=str(d),
        **transport_choice(),
    )
    return env


def child(*, signed=False):
    from mobe.core.app.daemon_wiring.onboarding.launch import build_daemon_application
    from mobe.core.app.application.actors.communications import Offers
    from tests.support.org_registry_claim import registry_claim_fixture

    d = Path.cwd().resolve()
    assert d.parent == Path("/tmp").resolve() and d.name.startswith("e45-")
    assert d.stat().st_mode & 0o077 == 0
    assert all(
        (d / child).resolve().parent == d and not (d / child).is_symlink()
        for child in ("home", "tmp", "user", "state", "verified")
    )
    assert Path(os.environ["MOBE_HOME"]).resolve() == d / "home"
    assert (
        os.environ["MOBE_NETWORK_ISOLATED"] == "1"
        and os.environ["MOBE_SENDER_AUTH_MODE"] == "enforce"
    )
    registry_claim_fixture().start()
    app = build_daemon_application(d / "state", d / "state" / "daemon.sock")
    from tests.daemon.application.actors.model_configuration.test_gateway import (
        Provider,
    )

    class StandIn(Provider):
        def list_models(self):
            if (d / "gone").exists():
                return ()
            return super().list_models()

    app.model_provider = StandIn()
    key = (d / "verified").read_bytes()
    if signed:
        from .installation import trust_test_publisher

        trust_test_publisher(key)
    else:
        app._communication_offers = Offers(
            lambda name: {"lab-one": key[:32], "lab-two": key[32:]}.get(name)
        )
    marker = d / "interrupt-inventory"
    if marker.is_file():
        from unittest.mock import patch
        from mobe.core.app.application.actors.communications.operator import handover

        inventory = handover._deliveries

        def interrupt_once(application, agent):
            if agent.actor == "alpha" and marker.is_file():
                marker.unlink()
                raise handover.unavailable()
            return inventory(application, agent)

        with patch.object(handover, "_deliveries", interrupt_once):
            app.run()
        return
    app.run()


def until(f, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            x = f()
            if x:
                return x
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        time.sleep(0.1)
    raise TimeoutError(f.__name__)


class Trial:
    worker = "--worker"

    def __init__(self, d, archive):
        self.d = d
        self.hosts = {
            "alpha": Installation("alpha", "lab-one"),
            "beta": Installation("beta", "lab-two"),
        }
        self.exe = provision(
            self.d, b"".join(host.public for host in self.hosts.values()), archive
        )
        self.env = settings(d)
        self.env["PATH"] = str(d) + ":" + self.env["PATH"]
        cli = d / "claude"
        cli.write_text(
            "#!"
            + sys.executable
            + "\n"
            + Path(__file__).with_name("standin.py").read_text()
        )
        cli.chmod(0o700)
        self.log = d / "service.log"
        self.p = None

    def start(self):
        with self.log.open("a") as out:
            self.p = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("__main__.py").resolve()),
                    self.worker,
                ],
                cwd=self.d,
                env=self.env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )

        def ready():
            assert self.p.poll() is None, "daemon exited"
            reply = self.rpc("ping")
            assert reply["zenoh"]["isolated"]
            return reply["running"] and not reply.get("restorePending")

        until(ready, 50)
        print("daemon isolated and ready")

    def stop(self):
        if self.p and self.p.poll() is None:
            self.p.terminate()
            self.p.wait(26)
        self.p = None

    def cleanup(self):
        self.stop()
        sock = hc_core_socket_path(self.d / "home")
        if sock.exists():
            assert sock.is_relative_to(self.d)
            subprocess.run(
                [str(self.exe), "server", "stop", "--json"],
                env={**self.env, "HC_SOCKET": str(sock)},
                cwd=self.d,
                capture_output=True,
                timeout=12,
            )

    def rpc(self, method, **kw):
        req = {"version": 1, "id": uuid.uuid4().hex, "method": method, "params": kw}
        with connect_local_ipc(
            self.d / "state" / "daemon.sock", timeout=35.0
        ) as stream:
            stream.sendall(json.dumps(req).encode() + b"\n")
            raw = bytearray()
            while b"\n" not in raw:
                part = stream.recv(65536)
                if not part:
                    raise RuntimeError("daemon closed the socket")
                raw.extend(part)
        reply = json.loads(raw.partition(b"\n")[0])
        if reply.get("error"):
            err = reply["error"]
            raise AssertionError((method, err["code"]))
        return reply["result"]

    def cli(self, *args, body=None, structured=True):
        run = subprocess.run(
            [
                str(Path(sys.executable).with_name("mobe")),
                "agent",
                *args,
                *(["--json"] if structured else []),
            ],
            env=self.env,
            cwd=self.d,
            input=json.dumps(body) if body else "",
            capture_output=True,
            text=True,
            timeout=60,
        )
        if run.returncode:
            payload = json.loads(run.stdout) if run.stdout.startswith("{") else {}
            code = payload.get("code", payload.get("error"))
            if isinstance(code, dict):
                code = code.get("code")
            if code != "TARGET_NOT_FOUND":
                raise AssertionError((args[0], run.returncode))
            raise AssertionError(code)
        if not structured:
            return run.stdout
        return json.loads(run.stdout)

    def enroll(self, name, host):
        installation = self.hosts[name]
        body = installation.proposal()
        assert host == body["host"]
        label = self.cli(
            "connector",
            "prepare",
            name,
            "--operation",
            "preview-" + name,
            body=body,
            structured=False,
        )
        assert (
            "Account " in label
            and "No changes made" in label
            and "challenge" not in label
        )
        offer = self.cli(
            "connector", "prepare", name, "--operation", "start-" + name, body=body
        )
        assert (
            not offer["legacy"]
            and not offer["stopsMember"]
            and offer["account"] == "u." + UNIT_USER_ID
        )
        params = installation.confirm(offer, "start-" + name, "u." + UNIT_USER_ID, NODE)
        ack = self.cli(
            "start", "external", "--name", name, "--connector-stdin", body=params
        )
        assert ack["accepted"] and "sessionRef" not in ack
        print(name, "launched; hc evidence", ack["running"])
        return offer["version"]

    def status(self, name):
        return self.rpc("agent.connector.status", name=name)

    @contextmanager
    def stream(self, name):
        endpoint = until(lambda: self.status(name).get("endpoint"))
        assert Path(endpoint).resolve().is_relative_to(self.d)

        def dial():
            return connect_local_ipc(Path(endpoint), timeout=4)

        with until(dial) as stream:
            yield stream

    @contextmanager
    def connect(self, name):
        with self.stream(name) as stream:
            bot = Host(stream, self.hosts[name])
            out = bot.ask("open")
            assert out.get("checkInbox") and out["result"]["connected"], out.get("kind")
            assert self.status(name)["state"] == "online"
            print(name, "proof and online")
            yield bot


def run(f, archive, *, interrupt_inventory=False, trial_type=Trial):
    with tempfile.TemporaryDirectory(prefix="e45-", dir=Path("/tmp").resolve()) as tmp:
        trial = trial_type(Path(tmp), archive)
        try:
            if interrupt_inventory:
                (trial.d / "interrupt-inventory").touch()
            trial.start()
            f(trial)
            print(f"PASS {f.__name__}")
        finally:
            trial.cleanup()
