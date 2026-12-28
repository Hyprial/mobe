# Decision record (signed device list with the real sidecar, 2026-12-24, #2699):
# - Binaries come from ``resolve_sidecar_binaries``, as for the Personal Tailnet P0
#   tests: MOBE_TAILCAT_BINARY with MOBE_TAILCAT_LABRELAY, or a build with MOBE_GO or
#   the go on PATH. With neither the module is skipped with that reason;
#   MOBE_REQUIRE_REAL_SIDECAR=1 turns the skip into a failure.
# - Each device is one real sidecar process behind the real controller, wire checks
#   and TailnetService. All meet at one relay on this host. The network is set up as
#   in ``forwarding/membership/repin_smoke.py``. No daemon is started: only the
#   content of the organization and the signing key are synthetic.
# - On Windows the inbound target is a loopback TCP address, as in the product; nobody
#   listens there. The relay is started here, because reading its first line with
#   ``select`` works only for sockets on Windows.
# - One test signs with the key file of ``UserKey.Store`` through the daemon's own two
#   functions, so the way from the stored key to the member's check is covered whole.
# - ``calls`` records what went over stdio and changes nothing.
"""The signed device list between real sidecars, through the daemon's own interface."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import contextlib
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.netendpoints.reconciliation import roster_issue
from mobe.core.app.application.netendpoints.reconciliation.roster_content import RosterContent
from mobe.core.app.composition.cell_delivery.owner import roster_signer, sign_roster_rows
from mobe.core.domain.cells.kinds.org.signed_roster import read_row
from mobe.core.edge.adapters.transport.network.interface import ensure_device_key
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.forwarding.controller import ForwardingSidecarController
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION
from mobe.core.runtime.ports import AllLocal, Scope
from mobe.identity import DeviceRecord, UserKey, address_path, device_key_path, write_device_record
from mobe.kernel import machine_identity
from tests.daemon.org.network.personal_tailnet_p0._real_sidecar import resolve_sidecar_binaries
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.tailnet_membership import make_tailnet_service

from .roster_sidecar import public, signed_rosters
from .test_roster_issue import ACTIVE, DEVICE_REMOVED, ROOT, device, gone, numbers

WAIT_SECONDS = 90.0
CONTROL_PORT = 7448
DEVICE_UID = "12345678123442348234123456789abc"


@pytest.fixture(scope="module")
def sidecar_binaries(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    return resolve_sidecar_binaries(tmp_path_factory.mktemp("signed-roster-bin"))


def wait_for(what: str, check: Callable[[], bool]) -> None:
    """Poll until ``check`` holds; an error of the sidecar counts as not yet."""
    deadline, last = time.monotonic() + WAIT_SECONDS, None
    while time.monotonic() < deadline:
        try:
            if check():
                return
            last = None
        except ForwardingSidecarError as error:
            last = f"{error.code}: {error}"
        time.sleep(0.25)
    pytest.fail(f"{what}: not within {WAIT_SECONDS:g} seconds; last error: {last}")


def start_relay(cleanup: contextlib.ExitStack, binary: str) -> dict[str, Any]:
    """Start the relay of this host and return the configuration that it prints first."""
    relay = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def stop() -> None:
        relay.stdin.close()
        try:
            relay.wait(5.0)
        except subprocess.TimeoutExpired:
            relay.kill()
            relay.wait()
        relay.stdout.close()

    cleanup.callback(stop)
    lines: list[str] = []
    reader = Thread(target=lambda: lines.append(relay.stdout.readline()), daemon=True)
    reader.start()
    reader.join(15.0)
    assert lines and lines[0], "the relay printed no configuration within 15 seconds"
    return json.loads(lines[0])["derp"]


class Device:
    """One device: its home, its sidecar process and the daemon's work on the list."""

    def __init__(self, root: Path, name: str, owner: str, binary: str, derp: dict[str, Any], env: dict[str, str]):
        self.name, self.owner, self.home = name, owner, root / name
        self.home.mkdir(mode=0o700)
        key_file = device_key_path(self.home)
        key_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.keys = ensure_device_key(self.home, owner=owner, device_id=name, name="roster-" + name, environ=env)
        private = self.home / "tailnet"
        private.mkdir(mode=0o700, exist_ok=True)
        self._command, self._env = [binary, "forward"], env
        self._up = {
            "v": FORWARD_PROTOCOL_VERSION, "op": "up", "keyFile": str(key_file),
            "membershipStore": str(private / "membership.json"), "owner": owner, "deviceId": name,
            "controlPort": CONTROL_PORT, "addressFile": str(address_path(self.home)),
            "inboundTarget": "tcp:127.0.0.1:9" if os.name == "nt" else "unix:" + str(private / "absent.sock"), "peerPort": 7447, "slots": [], "derp": derp,
            "signedRoster": True,
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.log: list[tuple[str, dict[str, Any]]] = []
        self.content = RosterContent((), (ROOT,), ())
        self.controller: ForwardingSidecarController | None = None
        self.start()
        self.service = make_tailnet_service(self.home, rpc=self._request)
        self.target = self.service.bind(Scope(local_scope_id=ROOT, tailnet_id=ROOT, owns_network=True))
        self.app = SimpleNamespace(
            mobe_home=self.home, _tailnet_service=self.service, device=self,
            _log=lambda level, component, event, **fields: self.log.append((event, fields)),
        )
        self.renew()

    def _request(self, op, params, *, timeout=None):
        self.calls.append((op, params))
        return self.controller.membership_request(op, params, timeout=timeout)

    def start(self) -> None:
        self.controller = ForwardingSidecarController(self._command, self._up, environ=self._env, timeout=60.0)

    def close(self) -> None:
        controller, self.controller = self.controller, None
        if controller is not None:
            controller.close()

    def restart(self) -> None:
        """A new pinning suspends the organization until the sidecar starts again."""
        with pytest.raises(ForwardingSidecarError) as caught:
            self.read()
        assert caught.value.code == "MEMBERSHIP_NOT_INITIALIZED"
        self.close()
        self.start()

    def renew(self, label: str = "owner-1") -> None:
        """Start the daemon's work on the list again, with nothing remembered."""
        self.rosters, self._now = signed_rosters(self.app, label), 0.0

    @property
    def puts(self) -> list[dict[str, Any]]:
        return [params for op, params in self.calls if op == "signed-roster-put"]

    def cycle(self, *devices) -> int:
        """Run one cycle and return how many times the list was handed over."""
        if devices:
            self.content = RosterContent(tuple(devices), (ROOT,), ())
        before = len(self.puts)
        self._now += 31.0
        self.rosters.run(now=self._now)
        return len(self.puts) - before

    def read(self) -> tuple[str | None, dict[str, dict[str, Any]]]:
        view = self.service.read_signed_roster(self.target, 10.0)
        return view.signer, {row["device"]: row for row in map(read_row, view.rows)}

    def table(self):
        [table] = self.service.status(AllLocal(), deadline=10.0).tailnets
        return table

    def pin(self) -> dict[str, Any]:
        return {
            "owner": self.owner, "deviceId": self.name, "masterPublic": self.keys.client_public,
            "serverPublic": self.keys.server_public, "address": address_path(self.home).read_text().strip(),
        }

    def initialize(self, manager: Device, members: list[dict[str, Any]]) -> None:
        self._request("membership-init", {
            "operationId": "initial-" + self.name, "tailnetId": ROOT,
            "authority": manager.pin() | {"controlPort": CONTROL_PORT}, "members": members,
            "migration": {"source": "directory-0.5.5", "sourceDigest": "a" * 64, "completed": True},
        })

    def pin_again(self, manager: Device) -> None:
        """Pin the same managing device again; the revision may rise while a device reports its keys."""
        for attempt in range(10):
            [table] = self._request("membership-status", {"tailnetId": ROOT})["tailnets"]
            [row] = [row for row in table["members"] if row["deviceId"] == manager.name]
            authority = {name: row[name] for name in ("owner", "deviceId", "masterPublic", "serverPublic", "address")}
            try:
                self._request("authority-repin", {
                    "operationId": f"repin-{attempt}", "tailnetId": ROOT,
                    "authority": authority | {"controlPort": CONTROL_PORT},
                    "expectedRevision": table["revision"], "confirmed": True,
                })
                return
            except ForwardingSidecarError as error:
                if error.code != "REVISION_CONFLICT":
                    raise
        pytest.fail("the revision of the device table did not settle")

    def row(self, **fields):
        """This device as the organization reports it, with its real keys."""
        return device(
            self.name, "u." + self.owner, masterPublic=self.keys.client_public, serverPublic=self.keys.server_public,
            **fields,
        )


@pytest.fixture
def network(sidecar_binaries, monkeypatch) -> Iterator[Callable[..., list[Device]]]:
    """``network(a=owner, b=owner)`` starts these devices; the first is the managing device of all."""
    monkeypatch.setattr(roster_issue, "org_roster_devices", lambda app, _root: app.device.content)
    binary, relay_binary = sidecar_binaries
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("MOBE_", "HARNESS_")) and not name.lower().endswith("_proxy")}
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    devices: list[Device] = []
    with contextlib.ExitStack() as cleanup:
        root = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="hr-sr-", dir=mobe_test_tmp_root())))
        derp = start_relay(cleanup, relay_binary)
        env |= {"MOBE_TAILCAT_BINARY": binary, "MOBE_TAILCAT_DERP": json.dumps(derp)}

        def start(**owners: str) -> list[Device]:
            for name, owner in owners.items():
                devices.append(Device(root, name, owner, binary, derp, env))
                cleanup.callback(devices[-1].close)
            manager, *others = devices
            manager.initialize(manager, [
                each.pin() | {"clientPublicByServer": {}, "state": "active", "revision": 1} for each in devices
            ])
            for each in others:
                each.initialize(manager, [])
                wait_for("the member's device table", lambda each=each: each.service.status(
                    each.target, deadline=20.0, refresh=True).tailnets[0].member_ready)
            return devices

        yield start


def refusal(member: Device, **given) -> str:
    with pytest.raises(ForwardingSidecarError) as caught:
        member.service.put_signed_roster(member.target, 10.0, **given)
    return caught.value.code


def test_a_long_list_goes_over_in_two_full_requests_and_comes_back_in_pages(network):
    [manager] = network(a="alice")
    wanted = [manager.row(invite=None), *(device(f"x{number:04}") for number in range(1500))]
    assert manager.read() == (None, {})
    assert manager.cycle(*wanted) == 1
    sent = len(json.dumps(manager.puts[0], separators=(",", ":")))
    assert 0.95 * (1 << 20) < sent < 1 << 20
    assert manager.cycle() == 1
    assert sum(len(put["rows"]) for put in manager.puts) == len(wanted)
    manager.calls.clear()
    signer, rows = manager.read()
    pages = [params for op, params in manager.calls if op == "signed-roster-get"]
    assert len(pages) > 1 and "after" not in pages[0] and all(page["after"] in rows for page in pages[1:])
    assert signer == public("owner-1")
    assert set(rows) == {each.row.device for each in wanted}
    assert {numbers(row) for row in rows.values()} == {(ACTIVE, 1, 1)}
    assert manager.cycle() == 0
    assert manager.log == []


def test_a_member_obtains_the_key_and_the_list_from_the_managing_device(network):
    manager, member = network(a="alice", b="bob")
    others = manager.row(invite=None), member.row()
    assert manager.cycle(*others, device("x")) == 1
    assert member.read() == (None, {})
    assert member.cycle() == 1
    assert member.puts == [{"tailnetId": ROOT, "rows": []}]
    wait_for("the first list", lambda: member.read() == manager.read())
    signer, rows = member.read()
    assert signer == public("owner-1") and set(rows) == {"a", "b", "x"}
    assert member.cycle() == 0

    assert manager.cycle(*others, gone("x")) == 1
    wait_for("a later removal", lambda: member.read() == manager.read())
    assert numbers(member.read()[1]["x"]) == (DEVICE_REMOVED, 1, 2)
    assert manager.log == member.log == []


def test_a_member_accepts_a_list_signed_with_the_stored_key(network):
    manager, member = network(a="alice", b="bob")
    key_home = manager.home / "signing"
    key_home.mkdir(mode=0o700)
    write_device_record(key_home, DeviceRecord(
        "test-node", "alice", "nodekey:server", "nodekey:client", device_uid=DEVICE_UID, name="a",
    ))
    store = UserKey.Store(state_dir=key_home / "state", owner="alice", subject="test-sub",
                          device_uid=DEVICE_UID, identity=machine_identity())
    store.ensure()
    app = SimpleNamespace(
        mobe_home=key_home, owner="alice", user_id="test-sub", _user_key_signer=SimpleNamespace(store=store),
    )
    manager.rosters = roster_issue.SignedRosters(
        manager.app, signer=partial(roster_signer, app), sign=partial(sign_roster_rows, app),
        first=lambda _root: manager.name,
    )
    assert manager.cycle(manager.row(invite=None), member.row(), device("x")) == 1
    assert member.cycle() == 1
    wait_for("the list signed with the stored key", lambda: member.read() == manager.read())
    signer, rows = member.read()
    assert signer == roster_signer(app) != public("owner-1")
    assert set(rows) == {"a", "b", "x"} and {row["signer"] for row in rows.values()} == {signer}
    assert manager.log == member.log == []


def test_after_a_new_pinning_the_old_rows_stay_until_one_request_replaces_them(network):
    manager, member = network(a="alice", b="bob")
    others = manager.row(invite=None), member.row()
    manager.cycle(*others, device("x"))
    manager.cycle(*others, gone("x"))
    member.cycle()
    wait_for("the first list", lambda: member.read() == manager.read())
    _, before = manager.read()

    assert refusal(manager, signer=public("owner-2"), rows=()) == "ROSTER_SIGNER_CONFLICT"
    assert manager.read() == (public("owner-1"), before)

    manager.pin_again(manager)
    manager.restart()
    assert manager.read() == (None, before)

    manager.renew("owner-2")
    assert manager.cycle(*others) == 1
    signer, after = manager.read()
    assert signer == public("owner-2")
    assert {row["signer"] for row in after.values()} == {signer}
    assert {name: numbers(row) for name, row in after.items()} == {
        "a": (ACTIVE, 1, 2), "b": (ACTIVE, 1, 2), "x": (DEVICE_REMOVED, 1, 3),
    }

    member.pin_again(manager)
    member.restart()
    wait_for("the list with the new key", lambda: member.read() == (signer, after))
    assert manager.log == member.log == []


def test_two_managing_devices_sign_while_the_other_is_away(network):
    first, second, member = network(a="alice", b="alice", c="bob")
    second.renew("owner-2")
    managers = first.row(invite=None, signingPublic=public("owner-1")), second.row(signingPublic=public("owner-2"))
    devices = *managers, member.row()
    for each in (first, second, member):
        each.service.set_authorities(each.target, ("a", "b"))
    assert [each.table().role for each in (first, second, member)] == ["authority", "authority", "member"]
    member.cycle()
    second.cycle(*devices)

    assert refusal(first, signer=public("owner-1"), rows=()) == "AUTHORITY_REQUIRED"

    def begun() -> bool:
        first.cycle(*devices)
        return first.read()[0] == public("owner-1")

    wait_for("the list of the first managing device", begun)
    wait_for("the list at the second", lambda: second.read() == first.read())
    wait_for("the list at the member", lambda: member.read() == first.read())

    def signed_by_the_second() -> bool:
        second.cycle(*devices, device("x"))
        return "x" in second.read()[1]

    wait_for("a device admitted by the second", signed_by_the_second)
    assert second.read()[1]["x"]["signer"] == public("owner-2")

    def signed_again() -> bool:
        first.cycle(*devices)
        return first.read()[1].get("x", {}).get("signer") == public("owner-1")

    wait_for("the same row signed by the first", signed_again)
    wait_for("one list everywhere", lambda: first.read() == second.read() == member.read())

    first.close()
    assert second.cycle(*devices, gone("x")) == 1
    wait_for("a removal while the first is away", lambda: member.read() == second.read())
    assert numbers(member.read()[1]["x"])[0] == DEVICE_REMOVED
    assert first.log == second.log == member.log == []
