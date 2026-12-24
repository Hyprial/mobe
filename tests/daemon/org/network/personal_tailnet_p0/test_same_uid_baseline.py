# Decision record (Personal Tailnet P0 item 1, 2026-12-13):
# - Proves with the real v8 Tailcat sidecar, loopback labrelay, and synthetic
#   local account identity that two independently bootstrapped daemon/device
#   homes for a single uid start with distinct device identities, no active
#   roster, no peer admission, and no both-way reachability.
# - Pairs the same-uid negative isolation proof with a different-uid real
#   sidecar positive control using the exact same org.fetch(requestMode=
#   "neighbors") and inspect_local_membership_state probes so unreachability
#   is never vacuous or sleep-only.
# - Keeps today's baseline proofs as ordinary passing assertions under the
#   2026-12-14 ordinary-organization Tailnet ruling (no personal Tailnet
#   auto-bootstrap).
# - Includes deterministic teardown regressions pinning that real_sidecar_pair
#   registers each IsolatedDaemon immediately after construction, stops and
#   waits daemons before TemporaryDirectory deletes their sockets/homes (on
#   both normal return and partial second-daemon startup failure), and always
#   tears down the labrelay and closes its stdio descriptors.
# - Marks only the two real-sidecar tests with locked posix_only("AF_UNIX-path"):
#   the reused real-sidecar harness binds unixsock-stream / unix: inbound sockets
#   (_real_sidecar.py:196-203), queries daemon.ps over AF_UNIX
#   (contract/e2e/_runner_shared/ps.py:22, _daemon_runner.py:534-549), waits on
#   fcntl.flock teardown (_daemon_runner.py:743-785), and polls labrelay stdout
#   with select.select (run-tailcat-org-invite-join.py:292). The three teardown
#   regressions remain unmarked and portable.
# Decision record (2026-12-21, #1627):
# - A successful two-way probe can precede the next daemon membership snapshot.
#   Restrict any follow-up read to the positive control and the same expected peer.
"""Personal Tailnet P0: isolated same-uid baseline and reachability positive control."""

from __future__ import annotations

import io
import json
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.identity import DeviceRecord

from . import _real_sidecar as real_sidecar_mod
from ._real_sidecar import (
    POSTJOIN_PROBE_TIMEOUT,
    PREJOIN_HOLD_SECONDS,
    PREJOIN_POLL_INTERVAL,
    real_sidecar_pair,
    resolve_sidecar_binaries,
)


@pytest.fixture(scope="module")
def sidecar_binaries(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """Resolve or build the pinned v8 sidecar and labrelay once per module."""

    return resolve_sidecar_binaries(tmp_path_factory.mktemp("p0-sidecar-bin"))


@pytest.mark.posix_only("AF_UNIX-path")
def test_same_uid_bootstrapped_devices_start_isolated_with_no_roster_or_reachability(
    sidecar_binaries: tuple[str, str],
) -> None:
    """Two isolated homes for one synthetic uid have distinct devices, no roster, and no reachability."""

    owner = "alice-p0-same"
    user_id = "ou_11111111111141118111111111111111"
    with real_sidecar_pair(
        sidecar_binaries,
        owner_a=owner,
        user_id_a=user_id,
        owner_b=owner,
        user_id_b=user_id,
    ) as (node_a, node_b, modules):
        probes = modules["probes"]
        auth = modules["auth"]

        assert node_a.user_id == node_b.user_id == user_id
        assert node_a.owner == node_b.owner == owner
        assert node_a.device.device_id != node_b.device.device_id
        assert node_a.device.device_uid is not None
        assert node_b.device.device_uid is not None
        assert node_a.device.device_uid != node_b.device.device_uid
        assert node_a.device.client_public != node_b.device.client_public
        assert node_a.device.server_public != node_b.device.server_public
        assert node_a.address != node_b.address

        state_a = probes.assert_no_peer_state(
            node_a.daemon, step="p0-prejoin", item="device-a"
        )
        state_b = probes.assert_no_peer_state(
            node_b.daemon, step="p0-prejoin", item="device-b"
        )
        for state in (state_a, state_b):
            assert state == {
                "tailnetCount": 0,
                "rosterPresent": False,
                "memberReady": False,
                "assignedSlotCount": 0,
                "candidateCount": 0,
                "registeredPeerAdmitted": False,
            }

        assert auth.read_membership_store(node_a.home).get("tailnets", {}) == {}
        assert auth.read_membership_store(node_b.home).get("tailnets", {}) == {}

        counter = probes.ProbeCounter()
        probe_ab = probes.probe_neighbors_unreachable(
            node_a.daemon,
            node_b.daemon,
            counter,
            window_seconds=PREJOIN_HOLD_SECONDS,
            hold_seconds=PREJOIN_HOLD_SECONDS,
            poll_interval=PREJOIN_POLL_INTERVAL,
            step="p0-prejoin",
            item="probe-a-to-b",
        )
        probe_ba = probes.probe_neighbors_unreachable(
            node_b.daemon,
            node_a.daemon,
            counter,
            window_seconds=PREJOIN_HOLD_SECONDS,
            hold_seconds=PREJOIN_HOLD_SECONDS,
            poll_interval=PREJOIN_POLL_INTERVAL,
            step="p0-prejoin",
            item="probe-b-to-a",
        )
        assert probe_ab["reachable"] is False
        assert probe_ab["cleanAnswers"] >= 3
        assert probe_ba["reachable"] is False
        assert probe_ba["cleanAnswers"] >= 3


def _joined_control(auth: Any, node: real_sidecar_mod.BootstrappedNode, **peer: Any) -> dict[str, Any]:
    deadline = monotonic() + 2.0
    while True:
        snapshot = node.daemon.ps()
        try:
            return auth.assert_joined_membership_control(node.home, snapshot, **peer)
        except auth.PrerequisiteUnavailable as error:
            if error.item != "probe-control.memberReady":
                raise
            match snapshot:
                case {"forwarding": {"readiness": {"member": False}}}:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise
                    sleep(min(0.25, remaining))
                    if monotonic() >= deadline:
                        raise
                case _:
                    raise


@pytest.mark.parametrize(
    ("field", "snapshots", "expected_reads", "succeeds"),
    [
        ("memberReady", [True], 1, True),
        ("memberReady", [False, True], 2, True),
        ("memberReady", [False] * 8 + [True], 8, False),
        ("memberReady", [None, True], 1, False),
        ("memberReady", [True, True], 1, False),
        ("tailnetCount", [False, True], 1, False),
        ("rosterPresent", [False, True], 1, False),
        ("registeredPeerAdmitted", [True, True], 1, False),
    ],
)
def test_positive_control_membership_projection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str, snapshots: list[bool | None],
    expected_reads: int, succeeds: bool,
) -> None:
    class Refused(RuntimeError):
        item = f"probe-control.{field}"

    rows = iter(snapshots)
    calls: list[bool | None] = []
    waits: list[float] = []
    peer = dict(space_id="space", registered_peer_device_id="other", registered_peer_derived_keys=("key",))

    def check(home: Path, snapshot: dict, **criteria: Any) -> dict:
        assert home == tmp_path and criteria == peer
        calls.append(snapshot["forwarding"]["readiness"]["member"])
        if not calls[-1] or not succeeds:
            raise Refused()
        return {"memberReady": True, "registeredPeerAdmitted": True}

    monkeypatch.setattr(f"{__name__}.monotonic", lambda: sum(waits))
    monkeypatch.setattr(f"{__name__}.sleep", waits.append)
    auth = SimpleNamespace(PrerequisiteUnavailable=Refused, assert_joined_membership_control=check)
    daemon = SimpleNamespace(ps=lambda: {"forwarding": {"readiness": {"member": next(rows)}}})
    node = SimpleNamespace(home=tmp_path, daemon=daemon)
    if succeeds:
        assert _joined_control(auth, node, **peer) == {"memberReady": True, "registeredPeerAdmitted": True}
    else:
        with pytest.raises(Refused):
            _joined_control(auth, node, **peer)
    assert calls == snapshots[:expected_reads]
    assert sum(waits) == (2.0 if expected_reads == 8 else 0.25 * (expected_reads - 1))


def _assert_signing_keys_reach_the_authority(tailcat: Any, space_id: str, authority: Any, member: Any) -> None:
    """Neither home had a signing key: each daemon creates one and its sidecar submits it.

    The key is older than the organization, so it goes out with the next roster refresh (60 s).
    """

    def own(node: Any) -> dict[str, str]:
        path, = (node.daemon.root / "state/identity/user-keys").glob("*/key.json")
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["state"] == "unbound"
        return {"deviceUid": record["deviceUid"], "publicKey": record["publicKey"]}

    def published() -> dict[str, dict[str, str]]:
        try:
            stored = json.loads((authority.home / "tailnet/membership.json.signing-keys").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {
            device: {name: row[name] for name in ("deviceUid", "publicKey")}
            for device, row in stored["tailnets"].get(space_id, {}).items()
        }

    expected = {node.device.device_id: own(node) for node in (authority, member)}
    assert tailcat["_wait"]("signing keys", published, lambda found: found == expected, timeout=90.0) == expected


@pytest.mark.posix_only("AF_UNIX-path")
def test_different_uid_org_join_reaches_both_ways_positive_control(
    sidecar_binaries: tuple[str, str],
) -> None:
    """Positive control: two distinct synthetic uids become both-way reachable after org join."""

    name = "Two account control"
    with real_sidecar_pair(
        sidecar_binaries,
        owner_a="alice-p0-ctl",
        user_id_a="ou_22222222222242228222222222222222",
        owner_b="bob-p0-ctl",
        user_id_b="ou_33333333333343338333333333333333",
    ) as (node_a, node_b, modules):
        probes = modules["probes"]
        auth = modules["auth"]
        tailcat = modules["tailcat"]

        probes.assert_no_peer_state(node_a.daemon, step="ctl-prejoin", item="alice")
        probes.assert_no_peer_state(node_b.daemon, step="ctl-prejoin", item="bob")

        counter = probes.ProbeCounter()
        pre_ab = probes.probe_neighbors_unreachable(
            node_a.daemon,
            node_b.daemon,
            counter,
            window_seconds=PREJOIN_HOLD_SECONDS,
            hold_seconds=PREJOIN_HOLD_SECONDS,
            poll_interval=PREJOIN_POLL_INTERVAL,
            step="ctl-prejoin",
            item="ctl-pre-a-to-b",
        )
        pre_ba = probes.probe_neighbors_unreachable(
            node_b.daemon,
            node_a.daemon,
            counter,
            window_seconds=PREJOIN_HOLD_SECONDS,
            hold_seconds=PREJOIN_HOLD_SECONDS,
            poll_interval=PREJOIN_POLL_INTERVAL,
            step="ctl-prejoin",
            item="ctl-pre-b-to-a",
        )
        assert pre_ab["reachable"] is False and pre_ab["cleanAnswers"] >= 3
        assert pre_ba["reachable"] is False and pre_ba["cleanAnswers"] >= 3

        created = node_a.daemon.command("org", "create", name, "--json")
        assert created.get("ok") is True and created.get("name") == name
        space_id = str(created["spaceId"])
        org = created["org"]
        assert org == f"group-{space_id}"

        invited = probes.daemon_request(node_a.daemon, "org.invite", {"org": org})
        link = str(invited["link"])
        assert link.startswith("mobe://join#v3.")

        joined = tailcat["_invite_command"](node_b.daemon, "join", "-", link=link)
        assert joined.get("org") == org and joined.get("spaceId") == space_id

        post_ab = probes.probe_neighbors_reachable(
            node_a.daemon,
            node_b.daemon,
            counter,
            timeout=POSTJOIN_PROBE_TIMEOUT,
            step="ctl-postjoin",
            item="ctl-post-a-to-b",
        )
        post_ba = probes.probe_neighbors_reachable(
            node_b.daemon,
            node_a.daemon,
            counter,
            timeout=POSTJOIN_PROBE_TIMEOUT,
            step="ctl-postjoin",
            item="ctl-post-b-to-a",
        )
        assert post_ab["reachable"] is True
        assert post_ba["reachable"] is True

        keys_a = auth.extract_peer_derived_keys(
            node_a.home, space_id, node_a.device.device_id
        )
        keys_b = auth.extract_peer_derived_keys(
            node_a.home, space_id, node_b.device.device_id
        )
        control_a = _joined_control(
            auth,
            node_a,
            space_id=space_id,
            registered_peer_device_id=node_b.device.device_id,
            registered_peer_derived_keys=keys_b,
        )
        control_b = _joined_control(
            auth,
            node_b,
            space_id=space_id,
            registered_peer_device_id=node_a.device.device_id,
            registered_peer_derived_keys=keys_a,
        )
        assert control_a["memberReady"] is True and control_a["registeredPeerAdmitted"] is True
        assert control_b["memberReady"] is True and control_b["registeredPeerAdmitted"] is True
        _assert_signing_keys_reach_the_authority(tailcat, space_id, node_a, node_b)


def _install_fake_teardown_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    fail_second_wait: bool = False,
    fail_relay_stop: bool = False,
) -> dict[str, Any]:
    events: list[tuple[str, Any]] = []
    created: list[Any] = []
    roots_seen: list[Path] = []
    relay_proc = SimpleNamespace(
        stdin=io.StringIO(),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    class FakeIsolatedDaemon:
        def __init__(
            self,
            executable: Path,
            root: Path,
            node_id: str,
            *,
            listen: str,
            tailcat_forwarding: bool = False,
        ) -> None:
            self.executable = executable
            self.root = root
            self.node_id = node_id
            self.listen = listen
            self.tailcat_forwarding = tailcat_forwarding
            self.env: dict[str, str] = {}
            self.label = root.name
            self.socket_path = root / "state" / "daemon.sock"
            created.append(self)
            roots_seen.append(root.parent)
            events.append(("construct", self.label))

        def use_committed_tailcat_identity(
            self, owner: str, user_id: str, issuer: str
        ) -> None:
            self.env["MOBE_OWNER"] = owner
            self.env["MOBE_USER_ID"] = user_id
            self.env["MOBE_ISSUER"] = issuer

        def start(self) -> None:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            self.socket_path.write_text("sock", encoding="utf-8")
            events.append(("start", self.label))

        def stop(self) -> None:
            events.append(
                (
                    "stop",
                    self.label,
                    self.root.is_dir(),
                    self.socket_path.is_file(),
                )
            )

        def wait_stopped(self) -> None:
            events.append(
                (
                    "wait_stopped",
                    self.label,
                    self.root.is_dir(),
                    self.socket_path.is_file(),
                )
            )

    def fake_stop_daemons(daemons: tuple[Any, ...]) -> None:
        for daemon in daemons:
            daemon.stop()
        for daemon in daemons:
            daemon.wait_stopped()

    def fake_wait(
        description: str,
        probe: Any,
        accept: Any,
        *,
        timeout: float,
    ) -> str:
        if fail_second_wait and description.startswith("b "):
            raise RuntimeError("simulated second-daemon address timeout")
        return f"tc-addr-{description}"

    def fake_stop_labrelay(proc: Any) -> None:
        events.append(("stop_labrelay", proc is relay_proc))
        if fail_relay_stop:
            raise RuntimeError("simulated relay teardown error")

    runner = SimpleNamespace(
        E2E_TEST_ISSUER="https://issuer.p0.test",
        IsolatedDaemon=FakeIsolatedDaemon,
        free_tcp_endpoint=lambda: "tcp/127.0.0.1:0",
        short_temp_root=lambda: tmp_path,
    )
    probes = SimpleNamespace(stop_daemons=fake_stop_daemons)
    tailcat = {
        "_start_labrelay": lambda _path: (relay_proc, {"host": "127.0.0.1"}),
        "_stop_labrelay": fake_stop_labrelay,
        "_read_address": lambda _daemon: "tc-addr",
        "_wait": fake_wait,
    }
    monkeypatch.setattr(
        real_sidecar_mod,
        "_load_e2e_modules",
        lambda: {"runner": runner, "auth": SimpleNamespace(), "probes": probes, "tailcat": tailcat},
    )

    device_by_home: dict[Path, tuple[str, str, DeviceRecord]] = {}

    def fake_ensure_device_key(
        home: Path,
        *,
        owner: str,
        device_id: str,
        name: str,
        environ: dict[str, str],
    ) -> DeviceRecord:
        record = DeviceRecord(
            device_id=device_id,
            owner=owner,
            server_public=f"nodekey:srv-{home.parent.name}",
            client_public=f"nodekey:cli-{home.parent.name}",
            key_generation=1,
            device_uid=(
                "11111111111141118111111111111111"
                if home.parent.name == "a"
                else "22222222222242228222222222222222"
            ),
            name=name,
        )
        device_by_home[home] = (owner, "", record)
        return record

    def fake_write_settings_identity(
        owner: str,
        *,
        mode: str,
        issuer: str,
        user_id: str,
        home_account: Any,
        environ: dict[str, str],
        mobe_home: Path,
    ) -> None:
        _owner, _uid, record = device_by_home[mobe_home]
        device_by_home[mobe_home] = (owner, user_id, record)

    def fake_read_onboarding_identity(home: Path) -> tuple[Any, DeviceRecord, Any]:
        owner, user_id, record = device_by_home[home]
        snapshot = SimpleNamespace(owner=owner, user_id=user_id)
        subject = SimpleNamespace(user_id=user_id)
        return snapshot, record, subject

    monkeypatch.setattr(real_sidecar_mod, "ensure_device_key", fake_ensure_device_key)
    monkeypatch.setattr(
        real_sidecar_mod, "write_settings_identity", fake_write_settings_identity
    )
    monkeypatch.setattr(
        real_sidecar_mod, "read_onboarding_identity", fake_read_onboarding_identity
    )
    return {"events": events, "created": created, "roots": roots_seen, "relay": relay_proc}


def test_real_sidecar_pair_stops_daemons_before_tempdir_removal_and_closes_relay_pipes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Normal exit stops/waits daemons while sockets and homes exist, then removes root and closes relay pipes."""

    state = _install_fake_teardown_harness(monkeypatch, tmp_path)
    with real_sidecar_pair(
        ("/fake/mobe-tailcat", "/fake/mobe-tailcat-labrelay"),
        owner_a="alice",
        user_id_a="ou_11111111111141118111111111111111",
        owner_b="alice",
        user_id_b="ou_11111111111141118111111111111111",
    ) as (node_a, node_b, _modules):
        assert node_a.daemon.socket_path.is_file()
        assert node_b.daemon.socket_path.is_file()

    assert state["events"] == [
        ("construct", "a"),
        ("start", "a"),
        ("construct", "b"),
        ("start", "b"),
        ("stop", "b", True, True),
        ("stop", "a", True, True),
        ("wait_stopped", "b", True, True),
        ("wait_stopped", "a", True, True),
        ("stop_labrelay", True),
    ]
    temp_root = state["roots"][0]
    assert not temp_root.exists()
    relay = state["relay"]
    assert relay.stdin.closed and relay.stdout.closed and relay.stderr.closed


def test_real_sidecar_pair_stops_partially_bootstrapped_second_daemon_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If second-daemon bootstrap fails after start, both daemons stop while sockets exist and relay closes."""

    state = _install_fake_teardown_harness(
        monkeypatch, tmp_path, fail_second_wait=True
    )
    with pytest.raises(RuntimeError, match="simulated second-daemon address timeout"):
        with real_sidecar_pair(
            ("/fake/mobe-tailcat", "/fake/mobe-tailcat-labrelay"),
            owner_a="alice",
            user_id_a="ou_11111111111141118111111111111111",
            owner_b="alice",
            user_id_b="ou_11111111111141118111111111111111",
        ):
            raise AssertionError("body must not execute on partial bootstrap failure")

    assert state["events"] == [
        ("construct", "a"),
        ("start", "a"),
        ("construct", "b"),
        ("start", "b"),
        ("stop", "b", True, True),
        ("stop", "a", True, True),
        ("wait_stopped", "b", True, True),
        ("wait_stopped", "a", True, True),
        ("stop_labrelay", True),
    ]
    temp_root = state["roots"][0]
    assert not temp_root.exists()
    relay = state["relay"]
    assert relay.stdin.closed and relay.stdout.closed and relay.stderr.closed


def test_real_sidecar_pair_closes_relay_pipes_when_relay_teardown_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Relay stdio descriptors still close even when _stop_labrelay raises during teardown."""

    state = _install_fake_teardown_harness(
        monkeypatch, tmp_path, fail_relay_stop=True
    )
    with pytest.raises(RuntimeError, match="simulated relay teardown error"):
        with real_sidecar_pair(
            ("/fake/mobe-tailcat", "/fake/mobe-tailcat-labrelay"),
            owner_a="alice",
            user_id_a="ou_11111111111141118111111111111111",
            owner_b="alice",
            user_id_b="ou_11111111111141118111111111111111",
        ):
            pass

    assert ("stop", "b", True, True) in state["events"]
    assert ("stop", "a", True, True) in state["events"]
    assert ("stop_labrelay", True) in state["events"]
    assert not state["roots"][0].exists()
    relay = state["relay"]
    assert relay.stdin.closed and relay.stdout.closed and relay.stderr.closed
