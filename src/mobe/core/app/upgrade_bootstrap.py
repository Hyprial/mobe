"""Public shell bootstrap for the old-interpreter upgrade tail.

The CLI must not import backend helpers just to keep their modules resident
before ``uv tool install`` replaces the running distribution.  This shell
capability owns that initialization boundary and returns the loaded module set;
the CLI only calls the public shell symbol.

Decision (core boundary slice 7, 2026-12-20, #1338): all non-CLI symbols are
imported from their owning faces/modules, while ``mobe.daemon`` itself stays
imported here solely as a module handle so the CLI-residue forwarder remains
resident in ``sys.modules`` before wheel replacement (``src/mobe/cli`` still
resolves its residue exports through ``mobe.daemon`` during the post-install
restart tail).  ``PLUGIN_KINDS`` keeps ``mobe.core.runtime.harness.capabilities``
primed now that ``DECLARED_HARNESSES`` lives in ``mobe.kernel``.
"""

from __future__ import annotations

import sys


def prime_post_install_imports() -> frozenset[str]:
    """Load every module the post-install restart tail may resolve lazily."""

    from mobe.core.app.autoupdate import AUTOUPDATE_CHILD_ENV, read_last_run, write_last_run
    from mobe.core.app.autoupdate.alert import (
        RestartProcessObservation,
        RestartProcessState,
        latest_start_failure,
        restart_failure_detail,
        run_self_check,
        start_failure_line,
    )
    from mobe.core.app.configuration.impl.forwarding_config import ForwardingConfigurationError
    from mobe.core.app.configuration.network_profile import resolve_profile
    from mobe.core.app.operations.service import (
        ServiceConfig,
        ServiceManager,
        ServiceOwnershipError,
    )
    from mobe.core.app.processes.process_diagnostics import process_cpu_seconds
    from mobe.core.domain.messaging.interface import ensure_dispatch_policy
    from mobe.core.edge.adapters.transport.network.interface import tcp_probe
    from mobe.core.edge.api import prime_mcp_modules
    from mobe.core.runtime.agent.interface import DesiredStateStore
    from mobe.kernel import node_owner_or_none, resolve_node_owner, restore_followup_budget_seconds

    from mobe.core.app.upgrade.runner import run_upgrade_steps

    from mobe.core.app.autoupdate import AUTOUPDATE_TRIGGER_ENV

    from mobe.core.runtime.harness import PLUGIN_KINDS, harness_desired_generation

    from mobe.kernel import DECLARED_HARNESSES
    import mobe.daemon as _cli_daemon_facade
    from mobe.identity import (
        EXPECTED_IDENTITY_GENERATION_ENV,
        AgentRegistry,
        IdentityTransactionBusy,
        IdentityTransactionLock,
    )
    from mobe.kernel import DaemonLaunchResult, HarnessLaunchSpec
    from mobe.gui import launcher as gui_launcher
    from mobe.gui import termination as gui_termination
    from mobe.core.app.login import generation as login_generation
    from mobe.gui.install import launch as gui_install_launch

    owner_process_status, read_process_identity, run_mcp_entry = prime_mcp_modules()

    _ = (
        AUTOUPDATE_CHILD_ENV,
        AUTOUPDATE_TRIGGER_ENV,
        DECLARED_HARNESSES,
        DesiredStateStore,
        ForwardingConfigurationError,
        PLUGIN_KINDS,
        RestartProcessObservation,
        RestartProcessState,
        ServiceConfig,
        ServiceManager,
        ServiceOwnershipError,
        ensure_dispatch_policy,
        harness_desired_generation,
        latest_start_failure,
        node_owner_or_none,
        owner_process_status,
        process_cpu_seconds,
        read_last_run,
        read_process_identity,
        resolve_node_owner,
        resolve_profile,
        restart_failure_detail,
        restore_followup_budget_seconds,
        run_mcp_entry,
        run_self_check,
        run_upgrade_steps,
        start_failure_line,
        tcp_probe,
        write_last_run,
        EXPECTED_IDENTITY_GENERATION_ENV,
        AgentRegistry,
        IdentityTransactionBusy,
        IdentityTransactionLock,
        DaemonLaunchResult,
        HarnessLaunchSpec,
        gui_install_launch,
        gui_launcher,
        gui_termination,
        login_generation,
        _cli_daemon_facade,
    )
    return frozenset(
        name for name in sys.modules if name == "mobe" or name.startswith("mobe.")
    )
