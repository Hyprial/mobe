# Decisions (#2464, 2026-12-25):
# - A sender name alone has no file-read authority, so the outbound send runs under a session whose cwd holds the
#   attachment. It is the ``sessionRef`` that ``agent start`` printed for the sender.
# - The sender needs no model and reads no message, so it runs without a real program (_fake_terminal_agent.py). This
#   proves the send and the file delivery, and nothing about a program in a terminal.
# - The outbound daemon's Lark gateway and credentials do not depend on this.
"""E2E-004 transports / outbound; explicit callbacks keep entrypoint seams live."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from _daemon_runner import E2E_TEST_ISSUER, E2E_TEST_OWNER, paired_user_id, stop_harness_timeout
from _fake_terminal_agent import (
    START_TIMEOUT_SECONDS,
    install_fake_terminals,
    start_arguments,
    started_session,
    stop_fake_terminals,
)
from feishu.evidence import ContractBlocked, ContractFailure, safe_cli_error
from feishu.settings import TEST_ROUTE_NAME
from mobe.identity import OIDC_IDENTITY_MODE, HomeBinding, write_settings_identity
from mobe.kernel import canonical_user_uri


@dataclass(frozen=True)
class TransportsOutboundPorts:
    """Only this module's observed collaborators and configuration."""

    APP_ID: str
    APP_NAME: str
    OUTBOUND_SENDER: str
    SECRET_PATH: Path
    entrypoint: str
    injected_app_credentials: Callable[..., Any]
    outbound_daemon_environment: Callable[..., Any]
    mobe_cli: Callable[..., Any]


def mobe_cli(
    executable: Path,
    environment: Mapping[str, str],
    *arguments: str,
    cwd: Path | None = None,
    timeout: float = 120.0,
    private_output: bool = False,
) -> dict[str, Any]:
    """Run the exact checkout CLI against one disposable daemon home."""

    result = subprocess.run(
        [str(executable), *arguments],
        env=dict(environment),
        text=True,
        capture_output=True,
        check=False,
        cwd=str(cwd) if cwd is not None else None,
        timeout=timeout,
    )
    if private_output:
        try:
            value = json.loads(result.stdout)
        except ValueError:
            value = None
        if result.returncode or not isinstance(value, dict) or value.get("ok") is not True:
            raise ContractFailure(f"mobe {' '.join(arguments[:2])} failed with private output")
        return value
    if result.returncode != 0:
        raise ContractFailure(
            f"mobe {' '.join(arguments[:2])} failed ({result.returncode}): "
            f"{safe_cli_error(result.stderr, result.stdout)}"
        )
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ContractFailure("mobe returned non-JSON success output") from error
    if not isinstance(value, dict):
        raise ContractFailure("mobe JSON output must be an object")
    if value.get("ok") is not True:
        raise ContractFailure(
            f"mobe returned a non-success result: {safe_cli_error('', result.stdout)}"
        )
    return value


def prepare_outbound_daemon(
    root: Path, *, chat_id: str, cleanup: ExitStack, _ports: TransportsOutboundPorts,
    group_chat_id: str | None = None, renewal_lark_cli: Path | None = None,
) -> tuple[Path, dict[str, str], dict[str, Any]]:
    """Create a secret-safe isolated home for the outbound public CLI seam.

    The approved test credential stays out of the repository and logs.
    In the default (developer) mode the disposable home contains only a
    symlink to the read-only source file; in env-injected mode (CI) the
    injected secret is written fresh at mode 0600 and the production file
    is never opened. The caller's cleanup stack stops even a partially
    initialized daemon before the caller removes the temporary root.
    """

    executable = Path(
        os.environ.get(
            "MOBE_BIN",
            str(Path(_ports.entrypoint).resolve().parents[2] / ".venv/bin/mobe"),
        )
    ).resolve()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ContractBlocked(f"exact mobe executable is missing: {executable}")
    daemon_root = root / "outbound-daemon"
    workspace = root / "outbound-workspace"
    home = daemon_root / "home"
    state = daemon_root / "state"
    default_route = "e2e-outbound-file"
    user_home = root / "h"
    if renewal_lark_cli is not None:
        if user_home.resolve() == Path.home().resolve():
            raise ContractFailure("renewal E2E HOME resolved to the real HOME")
        user_home.mkdir(mode=0o700)
        home = user_home / ".mobe"
        state = home / "state"
        default_route = TEST_ROUTE_NAME
        _ports = replace(_ports, mobe_cli=partial(_ports.mobe_cli, private_output=True))
    else:
        workspace.mkdir(mode=0o700)
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    state.mkdir(parents=True)
    routes_config: list[dict[str, Any]] = [
        {"name": default_route, "type": "direct", "nativeId": chat_id},
    ]
    if renewal_lark_cli is None and group_chat_id is not None:
        routes_config.extend([
            {"name": "py-test", "type": "direct", "nativeId": group_chat_id},
            {"name": "e2e-dm", "type": "direct", "nativeId": chat_id},
            {"name": "e2e-both", "type": "fanout", "members": ["py-test", "e2e-dm"]},
        ])
    (home / "channels.json").write_text(
        json.dumps(
            {
                "version": 1,
                "gateways": [
                    {
                        "provider": "lark",
                        "name": _ports.APP_NAME,
                        "appId": _ports.APP_ID,
                        "credentialRef": f"lark-{_ports.APP_NAME}",
                        "defaultRoute": default_route,
                        "routes": routes_config,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    credential_path = secrets / f"lark-{_ports.APP_NAME}.json"
    injected = _ports.injected_app_credentials()
    if injected is not None:
        credential_path.write_text(
            json.dumps({"appSecret": injected[1]}), encoding="utf-8"
        )
        credential_path.chmod(0o600)
    else:
        credential_path.symlink_to(_ports.SECRET_PATH)
    environment = _ports.outbound_daemon_environment(home, state)
    if (
        Path(environment["MOBE_HOME"]).resolve()
        == (Path.home() / ".mobe").resolve()
    ):
        raise ContractFailure("outbound E2E home resolved to the real ~/.mobe")
    if renewal_lark_cli is not None:
        environment.pop("MOBE_ROUTE_SEND", None)
        for name in tuple(environment):
            if name.startswith(("XDG_", "DBUS_")):
                del environment[name]
        environment.update(
            HOME=str(user_home),
            USERPROFILE=str(user_home),
            MOBE_LARK_CLI=str(renewal_lark_cli),
            MOBE_NODE_ID="e2e004-renewal-notice",
        )
    account = HomeBinding(E2E_TEST_ISSUER, paired_user_id(E2E_TEST_OWNER), E2E_TEST_OWNER)
    write_settings_identity(
        account.owner,
        mode=OIDC_IDENTITY_MODE,
        issuer=account.issuer,
        user_id=account.user_id,
        home_account=account,
        mobe_home=home,
    )
    if renewal_lark_cli is None:
        install_fake_terminals(home, daemon_root / "bin", environment)
        cleanup.callback(_try_stop_fake_terminals, daemon_root)
    version = _ports.mobe_cli(executable, environment, "version", "--json")
    cleanup.callback(_try_stop_outbound_daemon, executable, environment.copy(), _ports=_ports)
    init_flags = ("--no-service",) if renewal_lark_cli is not None else ()
    _ports.mobe_cli(executable, environment, "init", *init_flags, "--json", timeout=150.0)
    if renewal_lark_cli is not None:
        return executable, environment, version
    # resolve-or-reject (Allen b): the outbound send's sender must be a
    # registered identity on this daemon.  Disposable home, so no teardown
    # cleanup is needed beyond stopping the daemon.
    created = _ports.mobe_cli(
        executable,
        environment,
        "agent",
        "create",
        "--name",
        _ports.OUTBOUND_SENDER,
        "--json",
    )
    agent = created.get("agent") if isinstance(created, dict) else None
    actor = agent.get("uri") if isinstance(agent, dict) else None
    if not isinstance(actor, str) or not actor:
        raise ContractFailure("outbound sender create returned no agent uri")
    started = _ports.mobe_cli(
        executable,
        environment,
        *start_arguments(_ports.OUTBOUND_SENDER, workspace.resolve()),
        timeout=START_TIMEOUT_SECONDS,
    )
    try:
        session_ref = started_session(started, home)
    except AssertionError as error:
        raise ContractFailure("outbound sender did not start in a terminal") from error
    _bind_sender_cell(executable, environment, root, _ports=_ports)
    environment["MOBE_WORKER_ACTOR"] = actor
    environment["MOBE_WORKER_SESSION_REF"] = session_ref
    environment["E2E_OUTBOUND_USER_TARGET"] = canonical_user_uri(f"u.{account.user_id}")
    return executable, environment, version


def _bind_sender_cell(
    executable: Path, environment: dict[str, str], root: Path, *, _ports: TransportsOutboundPorts
) -> None:
    """Give the sender's cell the App as an adapter member (I4b: the push picks its chat)."""

    shown = _ports.mobe_cli(
        executable, environment, "agent", "cell", "show", _ports.OUTBOUND_SENDER, "--json"
    )
    cell = shown.get("cell") if isinstance(shown, dict) else None
    if not isinstance(cell, dict) or not isinstance(cell.get("revision"), int):
        raise ContractFailure("outbound sender cell show answered no revision")
    members = cell.get("members") if isinstance(cell.get("members"), list) else []
    params = dict(cell.get("params") if isinstance(cell.get("params"), dict) else {})
    member_data = dict(params.get("cell.members") or {})
    member_data["im"] = {"adapter": _ports.APP_NAME}
    if "cell.entry" not in params and members:
        params["cell.entry"] = members[0]["ref"]
    fragment = root / "outbound-sender-cell.json"
    fragment.write_text(json.dumps({
        "members": [*members, {"ref": "im", "role": "adapter"}],
        "params": {**params, "cell.members": member_data},
    }), encoding="utf-8")
    applied = _ports.mobe_cli(
        executable, environment, "agent", "cell", "apply", _ports.OUTBOUND_SENDER,
        "--expected-revision", str(cell["revision"]), "--file", str(fragment), "--json",
    )
    if not isinstance(applied, dict) or applied.get("ok") is not True:
        raise ContractFailure("outbound sender cell apply did not bind the App")


def _try_stop_fake_terminals(root: Path) -> None:
    if stop_fake_terminals(root):
        print("CLEANUP WARN E2E-004 a fake terminal host did not end", file=sys.stderr)


def _try_stop_outbound_daemon(
    executable: Path, environment: Mapping[str, str], *, _ports: TransportsOutboundPorts
) -> None:
    try:
        stop_outbound_daemon(executable, environment, _ports=_ports)
    except ContractFailure as error:
        print(
            f"CLEANUP WARN E2E-004 outbound-daemon error_type={type(error).__name__}",
            file=sys.stderr,
        )


def stop_outbound_daemon(
    executable: Path | None,
    environment: Mapping[str, str] | None,
    *,
    _ports: TransportsOutboundPorts,
) -> dict[str, Any] | None:
    if executable is None or environment is None:
        return None
    socket_path = Path(environment["HARNESS_STATE_DIR"]) / "daemon.sock"
    try:
        if not socket_path.exists():
            return None
        result = _ports.mobe_cli(
            executable, environment, "daemon", "stop", "--json", timeout=stop_harness_timeout()
        )
    except subprocess.TimeoutExpired:
        raise ContractFailure("outbound daemon stop timed out") from None
    except (ContractFailure, OSError, ValueError):
        raise ContractFailure("outbound daemon stop failed") from None
    if result.get("teardownCompleted") is not True:
        raise ContractFailure("outbound daemon teardown was not confirmed")
    return result
