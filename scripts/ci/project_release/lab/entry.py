"""Prepare a disposable fixture, run the existing adapter, tear both sides down.

Only the controller knows the adapter request. It creates A's marker after the
fixture has finished setup. The fixture sees no marker, assertion or verdict.
"""

from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import os
from pathlib import Path
import sys
import tempfile
import zipfile

from .. import device_lab, paired, source

DESKTOP = device_lab.TWO_GROUPS | {"F06.05"}
ENDPOINT = "MOBE_PRODUCT_LAB_ENDPOINT"


def enabled(code: str) -> bool:
    return code in DESKTOP and bool(os.environ.get(ENDPOINT))


def folder(work):
    return work.parent / "lab-identity"


def register(work, info, side):
    from . import link

    link.endpoint(os.environ[ENDPOINT])
    dest = folder(work)
    dest.mkdir(mode=0o700)
    link.new_identity(dest, paired.session(info, "lab-identity"), side)


def fetch_peer(work, info, side):
    peer = "B" if side == "A" else "A"
    name = f"lab-public-{info['run']}-{info['attempt']}-{peer}"
    artifact = source.artifact({"id": int(info["run"])}, name)
    if artifact["size_in_bytes"] > 8192:
        raise ValueError("oversize device identity")
    dest = folder(work)
    archive = dest / "public.zip"
    source.download(artifact, archive)
    with zipfile.ZipFile(archive) as bundle:
        if (
            bundle.namelist() != ["identity.pem"]
            or bundle.infolist()[0].file_size > 4096
        ):
            raise ValueError("unexpected public device identity")
        with (dest / "peer.pem").open("xb") as out:
            out.write(bundle.read("identity.pem"))


def trust(work, info, side):
    from . import link

    dest = folder(work)
    try:
        return link.context(dest, paired.session(info, "lab-identity"), side)
    finally:
        (dest / "key.pem").unlink(missing_ok=True)


def confirm_stopped(control, pending: set[str]):
    """Synchronize after both actors and local services exit. Abort if the peer is gone."""
    pending.add("peer")
    control.send("stopped", {})
    if control.receive("stopped") != {}:
        raise ValueError("peer did not confirm cleanup")
    pending.remove("peer")


@contextmanager
def prepare(work, info, role, code, progress):
    from . import link, fixtures, channel, rooms

    if str(fixtures.E2E) not in sys.path:
        sys.path.insert(0, str(fixtures.E2E))
    session = paired.session(info, code)
    address = link.endpoint(os.environ[ENDPOINT])
    tls = progress["tls"]
    with link.dial(address, link.slot(session, "control"), role, tls) as peer:
        peer.settimeout(420)
        control = channel.Exchange(peer, session)
        with channel.Services(address, session, role, tls) as services:
            with tempfile.TemporaryDirectory(prefix="lab-login-") as directory:
                if role == "A":
                    setup = fixtures.owner(
                        Path(directory),
                        services,
                        control,
                        work / "test-tools/mobe-tailcat-labrelay",
                    )
                else:
                    setup = fixtures.recipient(Path(directory), services, control)
                with (
                    setup as (accounts, derp),
                    fixtures.roots(work, session, role, progress["pending"]) as (
                        base,
                        manifest,
                    ),
                ):
                    with rooms.ready(
                        control,
                        base,
                        role,
                        accounts,
                        derp,
                        code in device_lab.TWO_GROUPS,
                        progress,
                    ) as (org, groups):
                        progress["step"] = "relay"
                        services.check()
                        progress["step"] = "device"
                        fixtures.write(
                            manifest,
                            dict(
                                session=session,
                                role=role,
                                org=org,
                                groups=groups,
                                labId=base.name.removeprefix("mobe-lab-"),
                            ),
                        )
                        device_lab.locate(
                            work, {"role": role, "session": session}, code
                        )
                        control.send("start", {})
                        fixtures.check(control.receive("start") == {})
                        yield
                        progress["step"] = "relay"
                        peer.settimeout(960)
                        control.send("finished", {})
                        fixtures.check(control.receive("finished") == {})
                        services.check()
                        progress["step"] = "device"
        progress["step"] = "cleanup"
        fixtures.check(not progress["pending"])
        peer.settimeout(240)
        confirm_stopped(control, progress["pending"])


@contextmanager
def quiet_preparation(work, info, role, code, progress, pending):
    """Block the next case before opening a connection.

    The job owns this barrier. Local actors have their own set in progress so
    their private roots can be reclaimed as soon as they have actually exited.
    Only a normal return from prepare proves that both sides stopped and the
    control socket closed. In particular, never release this in a finally.
    """
    pending.add("session")
    with (
        open(os.devnull, "w") as sink,
        redirect_stderr(sink),
        redirect_stdout(sink),
        prepare(work, info, role, code, progress),
    ):
        yield
    if progress["pending"]:
        raise ValueError("unconfirmed device shutdown")
    pending.remove("session")


def probe(work, info, role, tls, pending):
    """Log only environment readiness. Never submit a case result or adapter token."""
    progress = {"step": "relay", "tls": tls, "pending": set()}
    try:
        with quiet_preparation(work, info, role, "lab-preflight", progress, pending):
            shared = progress["sameSpace"]
    except Exception:
        print(f"Device {role} preflight: blocked at {progress['step']}", flush=True)
        return
    print(
        f"Device {role} preflight: login, roster, relay and cleanup OK, shared personal-space={shared}",
        flush=True,
    )


def run(work, info, role, code, launch, tls=None, pending=None):
    """A missing setup or teardown cannot approve a pass or erase a failure.

    Fixture dependencies can put login data in arbitrary exception types.
    Discard their messages and output, reporting only a bounded setup step.
    """
    if code in paired.WITH_PHONE:
        return {"status": "BLOCKED", "reason": "phone"}
    if not enabled(code):
        return {"status": "BLOCKED", "reason": "relay"}
    if pending is None:
        pending = set()
    if pending:
        return {"status": "BLOCKED", "reason": "cleanup"}
    progress = {"step": "relay", "tls": tls, "pending": set()}
    row = None
    try:
        with quiet_preparation(work, info, role, code, progress, pending):
            row = launch()
    except Exception:
        if progress["pending"] or row is not None:
            progress["step"] = "cleanup"
        print(f"Device {role} {code}: blocked at {progress['step']}", flush=True)
        if row and row.get("status") == "FAIL":
            return row
        return {"status": "BLOCKED", "reason": progress["step"]}
    if code == "F27.02" and not progress.get("sameSpace") and row["status"] != "FAIL":
        print(f"Device {role} {code}: no shared personal space", flush=True)
        return {"status": "BLOCKED", "reason": "personal-space"}
    return row
