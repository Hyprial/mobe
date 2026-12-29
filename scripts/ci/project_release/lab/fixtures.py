"""Single-use E2E-033 identities, relay and short per-actor daemon homes.

Runs inside the verified wheel environment. Only the synthetic member signs
in twice. The issuing service, creator and private keys stay on the first host.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import socket
import stat
import sys
import time

from .. import catalog, device_lab
from . import channel

E2E = catalog.ROOT / "contract/e2e"


def check(value):
    if not value:
        raise ValueError("invalid product fixture")


def write(path, data):
    with os.fdopen(
        os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "w"
    ) as out:
        json.dump(data, out)


@contextmanager
def supervise(daemon, name: str, pending: set[str]):
    """Start tracking before login. Neither stop nor wait alone proves exit."""
    check(name not in pending)
    pending.add(name)
    try:
        yield
    finally:
        try:
            daemon.stop()
        finally:
            daemon.wait_stopped(timeout=30)
        pending.remove(name)


@contextmanager
def roots(work: Path, session: str, role: str, pending: set[str]):
    """Never follow a stale scope or use a home picked by a caller.

    Remove the discovery entry on exit. If any actor might still own state,
    leave the private directory for the disposable VM to reclaim.
    """
    check(role in ("A", "B") and re.fullmatch("[a-f0-9]{64}", session))
    check(not pending)
    folder = work
    for part in ("device-lab", session, role):
        folder /= part
        folder.mkdir(mode=0o700, exist_ok=part != role)
        device_lab.private(folder, stat.S_IFDIR)
    base = Path("/tmp").resolve() / ("mobe-lab-" + secrets.token_hex(12))
    base.mkdir(mode=0o700)
    try:
        for actor in ("member", "sender") if role == "A" else ("member",):
            location = base / actor
            location.mkdir(mode=0o700)
            write(
                location / "scope.json", dict(role=role, session=session, actor=actor)
            )
        yield base, folder / "scope.json"
    finally:
        try:
            shutil.rmtree(folder)
        finally:
            if not pending:
                shutil.rmtree(base)


def bootstrap(document: dict, ca: str) -> dict:
    """Only the second disposable account can travel over the pinned session."""
    origin = re.fullmatch(r"https://127\.0\.0\.1:([1-9][0-9]{0,4})", document["origin"])
    if not origin:
        raise ValueError("not a local issuer")
    check(len(document["accounts"]) == 2)
    member = document["accounts"][1]
    check(set(member) == {"username", "email", "password"})
    return {"port": channel.port(int(origin[1])), "ca": ca, "member": member}


def verify_devices(sender, left, right):
    check(sender["owner"] != left["owner"] == right["owner"])
    check(
        all(
            isinstance(record[k], str) and record[k]
            for record in (sender, left, right)
            for k in ("owner", "deviceId")
        )
    )
    check(len({record["deviceId"] for record in (sender, left, right)}) == 3)


def load_accounts(directory, ca, origin, count):
    from _org_network_membership_auth import load_verified_invite_accounts

    accounts = load_verified_invite_accounts(
        {
            "MOBE_E2E_ISSUER": origin,
            "MOBE_E2E_CA_FILE": str(ca),
            "MOBE_E2E_ACCOUNTS_FILE": str(directory / "accounts.json"),
        },
        count=count,
    )
    accounts.require_reachable()
    return accounts


@contextmanager
def owner(directory, services, control, binary):
    signin = runpy.run_path(str(E2E / "run-with-signin-stand-in.py"))
    grant = runpy.run_path(str(E2E / "run-service-grant.py"))
    issuer = signin["stand_in"]()
    ca, cert, key = signin["write_certificates"](directory)
    with signin["Server"](issuer, cert, key):
        accounts_file = directory / "accounts.json"
        signin["write_accounts"](accounts_file, issuer)
        details = bootstrap(json.loads(accounts_file.read_text()), ca.read_text())
        accounts = load_accounts(directory, ca, issuer.origin, 2)
        relay, derp = grant["_start_relay"](str(binary))
        try:
            check(derp["host"] == channel.LOCAL and derp["insecureForTests"] is True)
            services.offer(details["port"], derp["derpPort"])
            control.send("setup", details)
            yield accounts, derp
        finally:
            grant["TAILCAT"]["_stop_labrelay"](relay)
            for stream in (relay.stdin, relay.stdout, relay.stderr):
                if stream:
                    stream.close()
            check(relay.returncode == 0)


@contextmanager
def recipient(directory, services, control):
    """Match the signed issuer URL. Reserve an inert STUN port since only TCP crosses."""
    details = control.receive("setup")
    check(set(details) == {"port", "ca", "member"})
    port = channel.port(details["port"])
    check(services.listen(channel.ISSUER, port) == port)
    origin = f"https://127.0.0.1:{port}"
    ca = directory / "issuer.pem"
    ca.write_text(details["ca"])
    write(
        directory / "accounts.json", dict(origin=origin, accounts=[details["member"]])
    )
    accounts = load_accounts(directory, ca, origin, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((channel.LOCAL, 0))
        yield (
            accounts,
            dict(
                host=channel.LOCAL,
                derpPort=services.listen(channel.RELAY),
                stunPort=udp.getsockname()[1],
                insecureForTests=True,
            ),
        )


def wait(read, ready, timeout=80):
    """Retry reads only. Never retry an invitation, join or post."""
    from _service_grant_runtime import ScenarioFailure

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            value = read()
            if ready(value):
                return value
        except ScenarioFailure:
            pass
        time.sleep(0.5)
    raise TimeoutError("fixture read did not converge")


@contextmanager
def actor(base, name, accounts, derp, index, pending):
    import mobe
    from _service_grant_runtime import ServiceGrantDaemon, require_role_profile
    from _tailcat_isolation import require_tailcat_forwarding_isolation
    from _service_grant_scenario import TAILCAT

    prefix = Path(sys.prefix).resolve()
    package = Path(mobe.__file__).resolve().parent
    check(package.is_relative_to(prefix))
    binary = package / "_bin/mobe-tailcat"
    check(binary.is_file() and os.access(binary, os.X_OK))
    daemon = ServiceGrantDaemon(
        prefix / "bin/mobe", base / name, name, tailcat_forwarding=True
    )
    daemon.prepare_role_environment()
    with supervise(daemon, name, pending):
        identity = accounts.login(
            daemon, index, str(binary), derp, protected=set(), protect_identity=False
        )
        check(json.loads(daemon.env["MOBE_TAILCAT_DERP"]) == derp)
        require_role_profile(daemon, accounts.profile)
        daemon.start()
        wait(
            lambda: TAILCAT["_read_address"](daemon),
            bool,
            TAILCAT["ADDRESS_WAIT_SECONDS"],
        )
        require_tailcat_forwarding_isolation(daemon)
        yield (
            daemon,
            dict(owner=identity.device.owner, deviceId=identity.device.device_id),
        )
