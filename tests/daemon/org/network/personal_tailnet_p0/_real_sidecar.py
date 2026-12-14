# Decision record (Personal Tailnet P0, 2026-12-13):
# - Reuses the existing isolated real-sidecar E2E harness helpers from
#   contract/e2e (_daemon_runner.py, _org_network_membership_auth.py,
#   _org_network_membership_probes.py, run-tailcat-org-invite-join.py) rather
#   than duplicating daemon process management or probe machinery.
# - Spawns IsolatedDaemon through a per-run POSIX shell shim invoking
#   sys.executable -m mobe.cli with PYTHONPATH pinned to this checkout's src/
#   so child daemons always import exact own-tree code and never call git.
# - Prefers explicitly provided MOBE_TAILCAT_BINARY and MOBE_TAILCAT_LABRELAY
#   pins; falls back to building from sidecar/mobe-tailcat with MOBE_GO or
#   go on PATH. Explicit invalid pins or MOBE_REQUIRE_REAL_SIDECAR=1 fail loud.
# - Registers each IsolatedDaemon for teardown immediately after construction
#   and runs stop_daemons inside TemporaryDirectory while sockets and homes
#   still exist; relay teardown and pipe closure run in nested finally blocks.
"""Shared real-sidecar two-daemon harness reuse for Personal Tailnet P0 tests."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import runpy
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterator

import pytest

from mobe.daemon import ensure_device_key
from mobe.kernel import ProcessFileLock, atomic_json_write
from tests.daemon.org.network.uuid_claim.support import FakeOrgRegistryBackend
from mobe.identity import (
    DeviceRecord,
    HomeBinding,
    read_onboarding_identity,
    write_settings_identity,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
E2E_DIR = REPO_ROOT / "contract" / "e2e"
SIDECAR_DIR = REPO_ROOT / "sidecar" / "mobe-tailcat"
ADDRESS_WAIT_SECONDS = 45.0
PREJOIN_HOLD_SECONDS = 3.0
PREJOIN_POLL_INTERVAL = 0.5
POSTJOIN_PROBE_TIMEOUT = 30.0


def _ensure_e2e_on_path() -> None:
    path_str = str(E2E_DIR)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)


def _load_e2e_modules() -> dict[str, Any]:
    _ensure_e2e_on_path()
    import _daemon_runner as runner
    import _org_network_membership_auth as auth
    import _org_network_membership_probes as probes

    tailcat = runpy.run_path(str(E2E_DIR / "run-tailcat-org-invite-join.py"))
    return {
        "runner": runner,
        "auth": auth,
        "probes": probes,
        "tailcat": tailcat,
    }


def _resolve_go_binary() -> str | None:
    explicit = os.environ.get("MOBE_GO", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        assert path.is_file(), f"MOBE_GO does not point to a file: {path}"
        return str(path)
    return shutil.which("go")


def resolve_sidecar_binaries(build_dir: Path) -> tuple[str, str]:
    """Return pinned (mobe-tailcat, mobe-tailcat-labrelay) executable paths."""

    binary_env = os.environ.get("MOBE_TAILCAT_BINARY", "").strip()
    relay_env = os.environ.get("MOBE_TAILCAT_LABRELAY", "").strip()
    if binary_env or relay_env:
        assert binary_env and Path(binary_env).is_file(), (
            f"MOBE_TAILCAT_BINARY must point to an executable file: {binary_env!r}"
        )
        assert relay_env and Path(relay_env).is_file(), (
            f"MOBE_TAILCAT_LABRELAY must point to an executable file: {relay_env!r}"
        )
        return binary_env, relay_env

    go_bin = _resolve_go_binary()
    required = os.environ.get("MOBE_REQUIRE_REAL_SIDECAR", "").strip() == "1"
    if not go_bin or not SIDECAR_DIR.is_dir():
        message = (
            "Real sidecar binaries require MOBE_TAILCAT_BINARY + MOBE_TAILCAT_LABRELAY "
            "or a Go toolchain (MOBE_GO or go on PATH)"
        )
        if required:
            raise AssertionError(message)
        pytest.skip(message)

    build_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    binary = build_dir / "mobe-tailcat"
    relay = build_dir / "mobe-tailcat-labrelay"
    env = dict(os.environ)
    env.setdefault("GOFLAGS", "-mod=readonly")
    subprocess.run(
        [go_bin, "build", "-o", str(binary), "./cmd/mobe-tailcat"],
        cwd=str(SIDECAR_DIR),
        env=env,
        check=True,
    )
    subprocess.run(
        [go_bin, "build", "-o", str(relay), "./cmd/mobe-tailcat-labrelay"],
        cwd=str(SIDECAR_DIR),
        env=env,
        check=True,
    )
    return str(binary), str(relay)


class _SubprocessRegistryPort:
    """A claim and human-index double shared by the two isolated CLI children."""

    def __init__(self, root: Path, uid: str) -> None:
        self.path = root / "org-registry-fixture.json"
        self.uid = uid

    @contextmanager
    def _transaction(self) -> Iterator[FakeOrgRegistryBackend]:
        with ProcessFileLock(self.path.with_suffix(".lock")) as lock:
            lock.acquire(timeout=5.0)
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                state = {}
            backend = FakeOrgRegistryBackend(
                creator_uid=self.uid,
                orgs=state.get("orgs", {}),
                personal_winner=state.get("personal", {}),
                human_members={tuple(pair) for pair in state.get("members", [])},
                default_join_address=None,
            )
            yield backend
            atomic_json_write(self.path, {
                "orgs": backend.orgs,
                "personal": backend.personal_winner,
                "members": sorted(backend.human_members),
            })

    def claim_org(self, org_id: str, *, org_type: str, timeout: float | None = None) -> Any:
        with self._transaction() as backend:
            return backend.claim_org(org_id, org_type=org_type, timeout=timeout)

    def upsert_self(self, org_id: str) -> None:
        with self._transaction() as backend:
            backend.upsert_member(org_id, self.uid)


def _install_registry_fixture(root: Path) -> None:
    if sys.argv[1:3] != ["daemon", "run"]:
        return
    home = Path(os.environ["MOBE_HOME"]).resolve()
    assert home in {root / "a" / "home", root / "b" / "home"}

    from mobe.core.app import daemon_wiring
    from mobe.core.app.configuration.identity import bound_user_uid

    original_dependencies = daemon_wiring.daemon_dependencies

    def dependencies():
        values = original_dependencies()
        factory = values["org_request_admission_factory"]

        def admission(app):
            assert app.mobe_home.resolve() == home
            assert bound_user_uid(home, app.owner, app.user_id, app.user_issuer) == f"u.{app.user_id}"
            port = _SubprocessRegistryPort(root, app.user_id)
            app._org_registry_claim_port = port
            instance = factory(app)
            instance.org_registry_claim = lambda: port
            return instance

        values["org_request_admission_factory"] = admission
        return values

    daemon_wiring.daemon_dependencies = dependencies


def _write_own_tree_mobe_shim(directory: Path) -> Path:
    shim = directory / "mobe-cli-shim.sh"
    hook = directory / "sitecustomize.py"
    hook.write_text(
        "from pathlib import Path\n"
        "from tests.daemon.org.network.personal_tailnet_p0._real_sidecar import _install_registry_fixture\n"
        "_install_registry_fixture(Path(__file__).resolve().parent)\n",
        encoding="utf-8",
    )
    python_path = os.pathsep.join((str(directory), str(REPO_ROOT / "src"), str(REPO_ROOT)))
    script = (
        "#!/bin/sh\n"
        f"export PYTHONPATH={shlex.quote(python_path)}\n"
        f"exec {shlex.quote(sys.executable)} -m mobe.cli \"$@\"\n"
    )
    shim.write_text(script, encoding="utf-8")
    shim.chmod(0o700)
    return shim


@dataclass(frozen=True, slots=True)
class BootstrappedNode:
    """One independently bootstrapped isolated daemon home with synthetic identity."""

    daemon: Any
    owner: str
    user_id: str
    device: DeviceRecord
    address: str
    home: Path


def _bootstrap_synthetic_node(
    modules: dict[str, Any],
    *,
    executable: Path,
    root: Path,
    label: str,
    owner: str,
    user_id: str,
    binary: str,
    derp: dict[str, Any],
    created_daemons: list[Any],
) -> BootstrappedNode:
    runner = modules["runner"]
    tailcat = modules["tailcat"]
    listen = runner.free_tcp_endpoint()
    node_id = "d." + secrets.token_hex(16)
    daemon = runner.IsolatedDaemon(
        executable,
        root / label,
        node_id,
        listen=listen,
        tailcat_forwarding=True,
    )
    created_daemons.append(daemon)
    home = daemon.root / "home"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    ensure_device_key(
        home,
        owner=owner,
        device_id=node_id,
        name=f"p0-{label}",
        environ={"MOBE_TAILCAT_BINARY": binary},
    )
    write_settings_identity(
        owner,
        mode="oidc",
        issuer=runner.E2E_TEST_ISSUER,
        user_id=user_id,
        home_account=HomeBinding(runner.E2E_TEST_ISSUER, user_id, owner),
        environ={},
        mobe_home=home,
    )
    backend = home / "net"
    backend.mkdir(mode=0o700, parents=True, exist_ok=True)
    socket_path = backend / "zenoh.sock"
    daemon.env.update(
        {
            "MOBE_OWNER": owner,
            "MOBE_USER_ID": user_id,
            "MOBE_FORWARDING": "on",
            "MOBE_FORWARDING_INBOUND_TARGET": "unix:" + str(socket_path),
            "MOBE_ZENOH_LISTEN": "unixsock-stream/" + str(socket_path),
            "MOBE_TAILCAT_BINARY": binary,
            "MOBE_TAILCAT_DERP": json.dumps(derp, separators=(",", ":")),
            "MOBE_INIT_READY_TIMEOUT": "90",
            "HOME": str(daemon.root),
            "XDG_CONFIG_HOME": str(daemon.root / "config"),
            "XDG_CACHE_HOME": str(daemon.root / "cache"),
            "XDG_STATE_HOME": str(daemon.root / "local-state"),
        }
    )
    daemon.use_committed_tailcat_identity(owner, user_id, runner.E2E_TEST_ISSUER)
    daemon.start()
    address = tailcat["_wait"](
        f"{label} sidecar address",
        lambda: tailcat["_read_address"](daemon),
        lambda value: isinstance(value, str) and bool(value),
        timeout=ADDRESS_WAIT_SECONDS,
    )
    snapshot, device, subject = read_onboarding_identity(home)
    assert snapshot.owner == owner
    assert snapshot.user_id == user_id
    assert subject is not None and subject.user_id == user_id
    assert device is not None and device.device_id == node_id
    return BootstrappedNode(
        daemon=daemon,
        owner=owner,
        user_id=user_id,
        device=device,
        address=address,
        home=home,
    )


@contextmanager
def real_sidecar_pair(
    binaries: tuple[str, str],
    *,
    owner_a: str,
    user_id_a: str,
    owner_b: str,
    user_id_b: str,
) -> Iterator[tuple[BootstrappedNode, BootstrappedNode, dict[str, Any]]]:
    """Launch a loopback labrelay and two isolated real-sidecar daemons."""

    modules = _load_e2e_modules()
    runner = modules["runner"]
    tailcat = modules["tailcat"]
    probes = modules["probes"]
    binary, relay_path = binaries
    relay_proc, derp = tailcat["_start_labrelay"](relay_path)
    try:
        with tempfile.TemporaryDirectory(
            prefix="p0-", dir=str(runner.short_temp_root())
        ) as temp_dir:
            root = Path(temp_dir)
            executable = _write_own_tree_mobe_shim(root)
            created_daemons: list[Any] = []
            try:
                node_a = _bootstrap_synthetic_node(
                    modules,
                    executable=executable,
                    root=root,
                    label="a",
                    owner=owner_a,
                    user_id=user_id_a,
                    binary=binary,
                    derp=derp,
                    created_daemons=created_daemons,
                )
                node_b = _bootstrap_synthetic_node(
                    modules,
                    executable=executable,
                    root=root,
                    label="b",
                    owner=owner_b,
                    user_id=user_id_b,
                    binary=binary,
                    derp=derp,
                    created_daemons=created_daemons,
                )
                yield node_a, node_b, modules
            finally:
                probes.stop_daemons(tuple(reversed(created_daemons)))
    finally:
        try:
            tailcat["_stop_labrelay"](relay_proc)
        finally:
            for stream in (relay_proc.stdin, relay_proc.stdout, relay_proc.stderr):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except OSError:
                        pass
