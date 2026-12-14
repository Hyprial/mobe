"""Start E2E-034 devices and verify organization teardown before reusing homes."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mobe.kernel import daemon_request_once

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon  # noqa: E402
from _org_network_membership_auth import LoggedInIdentity, ScenarioFailure  # noqa: E402
from _org_network_membership_fixtures import active_fixture_run  # noqa: E402
from _org_network_membership_probes import ADDRESS_WAIT_SECONDS, TAILCAT, wait_until  # noqa: E402
from _org_network_membership_topology import capture_home_baseline  # noqa: E402


def _daemon_already_serving(daemon: IsolatedDaemon) -> bool:
    sock = daemon.root / "state" / "daemon.sock"
    if not sock.exists():
        return False
    try:
        probe = daemon_request_once("ping", {}, socket_path=sock, timeout=1.5)
    except Exception:
        return False
    return isinstance(probe, Mapping) and probe.get("running") is True and probe.get("phase") != "bootstrap"


def _fixture_org_state_is_clear(daemon: IsolatedDaemon) -> bool:
    state = capture_home_baseline(daemon)
    return not any((state.org_space_ids, state.org_names, state.tailnet_ids, state.slot_peers, state.candidate_peers))


def configure_and_start_daemon(
    daemon: IsolatedDaemon,
    identity: LoggedInIdentity,
    *,
    listen: str,
    binary: str,
    derp: dict[str, Any],
    issuer: str,
    protected: set[str],
) -> None:
    fixtures = active_fixture_run()
    reused = fixtures is not None and daemon.root in fixtures.pending_clean_checks
    serving = _daemon_already_serving(daemon)
    if reused and serving:
        raise ScenarioFailure(
            "reused fixture still has a serving daemon from a prior scenario",
            step="startup", item="fixture-home", code="STAGING_FIXTURE_NOT_STOPPED",
        )
    if not serving:
        daemon.env.update(
            MOBE_USER_ID=identity.user_id,
            HOME=str(daemon.root),
            XDG_CONFIG_HOME=str(daemon.root / "config"),
            XDG_CACHE_HOME=str(daemon.root / "cache"),
            XDG_STATE_HOME=str(daemon.root / "local-state"),
        )
        TAILCAT["_configure_tailcat"](
            daemon,
            owner=identity.owner,
            listen=listen,
            binary=binary,
            derp=derp,
            loopback_identity=False,
            staging_issuer=issuer,
        )
        daemon.start()
    address = wait_until(
        "sidecar address file",
        lambda: TAILCAT["_read_address"](daemon),
        lambda value: isinstance(value, str) and bool(value),
        timeout=ADDRESS_WAIT_SECONDS,
        step="startup",
        item="sidecar.address",
        code="ADDRESS_TIMEOUT",
    )
    if isinstance(address, str) and address:
        protected.add(address)
    if fixtures is not None and reused:
        wait_until(
            "reused fixture organization teardown",
            lambda: _fixture_org_state_is_clear(daemon), bool,
            timeout=30.0, step="startup", item="fixture-home", code="STAGING_FIXTURE_ORG_STATE_RETAINED",
        )
        fixtures.pending_clean_checks.remove(daemon.root)
