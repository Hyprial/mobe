# Decision record (KP-281, t1rd ruling 2026-12-07, fix A):
# - The status projection can still say running for a member whose
#   process has exited: the exit poll has settled but its observation
#   has not reached the Harness actor yet. Only when a same-member row is
#   running does the preflight ask the harness runtime to confirm that
#   member's observation, then it reads status() again.
# - The wait runs on the request thread and ends at ``confirm_deadline``:
#   agent.start sets it to its receipt time plus the lifecycle wait margin,
#   so it never eats into the budget of the operations that follow. A
#   member that is still running, a missed deadline, or any confirmation
#   failure is refused with AGENT_ALREADY_RUNNING exactly as before.
# - Windows named pipes (2026-12-24): ``Path.exists()`` calls ``os.stat()`` ->
#   Win32 ``CreateFileW`` on ``\\.\pipe\<name>``, which opens and immediately
#   closes a client connection (consuming a waiting server pipe instance) and
#   raises uncaught ``OSError(winerror=231)`` on ``ERROR_PIPE_BUSY``. Named
#   pipes vanish when the server closes its last handle, so pipe endpoints skip
#   ``socket.exists()`` while preserving POSIX ``socket.exists()`` unchanged.
# - A pipe has no stale state, so the liveness probe would only hide errors: it
#   is skipped and ``terminal_list`` decides. "No member" needs a missing core
#   pipe and no holder pipe, because holders keep members alive while a crashed
#   core is away. A Jev start without an earlier terminal row also
#   passes when the core pipe is proven to belong to another account (our core
#   cannot hold that name) and no holder pipe exists. Everything else refuses.
# - A refusal on a pipe names its case and the way out. Windows answers "access
#   denied" both for hc running with administrator rights and for a pipe that
#   another account closed to us, so that message names both. None advises
#   ``hc server stop``: without this home's HC_SESSION it would stop the user's
#   own hc instead.
# - A terminal start with a key or service secret is refused (2026-12-24): hc
#   keeps the environment of a terminal on disk.  The text names the way out for
#   the case at hand.  A Magpie model leaves granted and stored model keys out of
#   the launch but still passes service secrets, so those have to be revoked in
#   every case.  The program's own sign-in needs all of them gone: a revoked
#   grant leaves the value in the Agent's store, and that value is refused too.
#   agy is never sent to Magpie: the model configuration refuses it there.
# - A terminal program with a model vendor it cannot use is refused here, before
#   anything is written (2026-12-24).  The choice saved with the Agent counts too;
#   ``require_usable_model_choice`` holds the rule and its texts.
# - Codex arguments that switch approvals off stay saved and the start is
#   refused (2026-12-24): mobe does not drop a user's setting by itself.  A new
#   message can trigger that start with nobody watching, so the refusal is kept
#   in ``_refused_starts`` and ``agent.list`` shows it as ``startupFailure``
#   until the next start of the Agent or of the daemon.
"""Read member launch evidence before changing the Agent or its launch intent."""

import time
from pathlib import Path
from shlex import quote
from uuid import uuid4

from mobe.core.runtime.harness import safe_gateway_setting
from mobe.core.runtime.ports.interface import named_member_step, own_sign_in_command
from mobe.identity import AgentAlreadyRunning, AgentHomeError, AgentSecretStore
from mobe.kernel import (
    ForeignLocalIpcOwnerError,
    LIFECYCLE_WAIT_MARGIN_SECONDS,
    DaemonRequestError,
    hc_core_socket_path,
    hc_holder_pipe_present,
    ipc_errors,
)
from mobe.core.app.terminals import (
    HcClient,
    HcTransportError,
    probe_socket_alive,
    terminal_errors,
)
from mobe.core.app.terminals.supervisor.environment import (
    validate_hc_socket_paths,
)
from mobe.core.app.terminals.supervisor.naming import parse_member_terminal_labels


def _stored_keys(registry, agent):
    if not registry.home_enabled:
        return ()
    try:
        receipt = registry.home_receipt(
            agent.actor, expected_entity_token=agent.entity_token
        )
    except AgentHomeError as error:
        if error.category == "not-provisioned":
            return ()
        raise
    home = Path(receipt.path)
    if not (home / "secrets.sqlite").exists():
        return ()
    return tuple(
        item.service
        for item in AgentSecretStore(home, read_only=True).list()
        if not safe_gateway_setting(item.field, item.value)
    )


def requires_secret(app, agent, harness, *, logical=False):
    registry = app._agent_registry
    if logical:
        return any(grant.logical_launch_purpose() == 'service' for grant in registry.secret_inventory(agent.actor))
    if agent is None:
        default = registry.default_claude_credential() if harness == "claude" else None
        return default is not None and default["kind"] != "native"
    return bool(registry.secret_inventory(agent.actor) or _stored_keys(registry, agent))


def _secret_refusal(app, agent, spec, *, logical):
    reason = "This Agent runs in a terminal, and mobe does not pass keys or tokens to a terminal. "
    if agent is None:
        return reason + (
            "A new Claude Agent would get the default Claude token of this computer. "
            f"Create the Agent without a program first: 'mobe agent create --name {quote(spec.name)}'. "
            "Then choose a Magpie model for it, or sign in with "
            f"'{own_sign_in_command('claude', spec.name)}', and start it."
        )
    grants = app._agent_registry.secret_inventory(agent.actor)
    name = quote(agent.actor)
    revoke = {grant.grant_id: f"'mobe agent secret revoke {name} {quote(grant.grant_id)}'" for grant in grants}
    services = [revoke.pop(grant.grant_id) for grant in grants if grant.logical_launch_purpose() == "service"]
    remove_services = f"Remove its service secrets: {', '.join(services)}. " if services else ""
    if logical:
        return reason + remove_services + "Then start it again. Its Magpie model can stay."
    stored = [
        f"'mobe agent secret remove --agent {name} --service {quote(service)}'"
        for service in dict.fromkeys(_stored_keys(app._agent_registry, agent))
    ]
    keys = [*revoke.values(), *stored]
    sign_in = f"'{own_sign_in_command(spec.harness, agent.actor)}'"
    if spec.harness == "agy":
        remove_keys = f"Remove its keys: {', '.join(keys)}. " if keys else ""
        return reason + "agy cannot use a Magpie model, only its own sign-in. " + remove_services + remove_keys + (
            f"Then sign in with {sign_in}, and start it again."
        )
    if services:
        remove_services += "A Magpie model does not replace this step. "
    if not keys:
        return reason + remove_services + (
            f"Then choose a Magpie model for it, or sign in with {sign_in}, and start it again."
        )
    return reason + remove_services + (
        f"{'Then choose' if services else 'Choose'} a Magpie model for it and start it again. "
        f"To use the program's own sign-in instead, also remove its keys: {', '.join(keys)}. "
        f"Then sign in with {sign_in}."
    )


def key_refusal(app, agent, spec, *, logical):
    """The refusal of a terminal start that would need keys, or None; a restore gives the same one."""
    if spec.headless or not requires_secret(app, agent, spec.harness, logical=logical):
        return None
    return DaemonRequestError(
        ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
        _secret_refusal(app, agent, spec, logical=logical) + named_member_step(spec),
    )


def _codex_args_remedy(agent):
    from mobe.core.edge.adapters.harness.codex.interface import interactive_codex_runtime_args

    try:
        interactive_codex_runtime_args(() if agent is None else agent.args_for("codex"))
    except ValueError:
        return f"It is saved on the Agent; remove the saved Codex arguments with 'mobe agent args clear {quote(agent.actor)} codex'"
    return "Leave it out of this start"


def forget_cached_refusal(app, operation):
    """Drop a member's cached refusal once a new start of it, of any program, is handed to the lifecycle."""
    if operation.kind.value != "deactivate":
        member = operation.target.harness
        app.__dict__.get("_refused_starts", {}).pop((member.name, member.member or member.name), None)


def check_codex_launch(app, spec, agent, receipt):
    """Refuse unusable merged inputs before handing a member to the terminal host."""
    from mobe.core.app.plugins import codex_plan, load_manifest
    from mobe.core.edge.adapters.harness.codex.interface import interactive_codex_runtime_args, preflight_member_credential, validate_codex_member_plugins
    from mobe.core.runtime.ports import AgentRuntimeError
    from ..harness_args import harness_args_invalid

    refused = app.__dict__.setdefault("_refused_starts", {})
    member = (spec.name, spec.member or spec.name)
    refused.pop(member, None)
    try:
        interactive_codex_runtime_args(spec.args)
    except ValueError as error:
        failure = harness_args_invalid(spec.harness, error, reason=f"{error}. {_codex_args_remedy(agent)}")
        if agent is not None:
            refused[member] = (agent.entity_token, {
                "operationId": f"start-refused:{uuid4().hex}", "code": failure.code,
                "message": str(failure), "failedAtMs": time.time_ns() // 1_000_000,
            })
        raise failure from error
    try:
        validate_codex_member_plugins(codex_plan(load_manifest(app.mobe_home)).config_args)
    except ValueError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, 'Invalid plugin manifest for this member launch.') from error
    if spec.model_binding is not None:
        from mobe.core.app.application.model_binding.admission import select
        select(app, spec)
        return
    try:
        preflight_member_credential(spec, agent, receipt)
    except AgentRuntimeError as error:
        reason = error.data['reason']
        if reason in {'missing', 'empty'}:
            guidance = error.data['remediation']['command']
        elif reason == 'shared-target':
            guidance = 'Repair the configured shared credential target before retrying.'
        elif reason == 'permissions':
            guidance = 'Restore owner-only read/write permissions on the native credential before retrying.'
        else:
            guidance = 'Repair the native credential manually before retrying.'
        raise DaemonRequestError(ipc_errors.HARNESS_CREDENTIAL_MISSING, f'Native credential is unusable ({reason}). {guidance}',
                                 {'lastError': reason, 'harness': spec.harness}) from error


def matches_member(row, name, member):
    if row.get("name") != name:
        return False
    target = member or name
    if row.get("member"):
        return row["member"] == target
    harness_id = row.get("id")
    if harness_id and row.get("runtime"):
        return harness_id == f"{row['runtime']}:{target}"
    return target == name


def running_in_terminal(name, member=None):
    """The refusal for a member whose terminal is already open, with the command that opens it."""
    option = "" if member in (None, name) else f" --member {quote(member)}"
    return f"Member already running. Use 'mobe agent tui attach {quote(name)}{option}' to open its terminal."


def _running_member_message(harnesses, row, previous_rows):
    actor = getattr(harnesses, "actor", None)
    if actor is not None:
        incumbent = actor.projection.read_launch_spec(row["id"])
    else:
        incumbent = next((spec for spec in previous_rows if spec.harness == row.get("runtime")), None)
    if incumbent is None or not matches_member(row, incumbent.name, incumbent.member):
        return "Member already running."
    if not incumbent.headless:
        return running_in_terminal(incumbent.name, incumbent.member)
    return (
        f"Member {incumbent.member or incumbent.name} is already running on {incumbent.harness}. "
        f"Run 'mobe agent stop {incumbent.name}' before starting it again. "
        "This is not a name conflict. Only one connector can run for this member identity at a time."
    )


_FINISHING_STATES = frozenset({"stopping", "finishing", "draining"})


def _row_running(row):
    return row.get("running") is True or row.get("state") == "running"


def _confirmed_status(harnesses, spec, confirm_deadline):
    rows = harnesses.status()
    running = next(
        (
            row for row in rows
            if matches_member(row, spec.name, spec.member)
            and row.get("state") not in _FINISHING_STATES
            and _row_running(row)
        ),
        None,
    )
    confirm = getattr(harnesses, "confirm_member_observation", None)
    if running is None or not callable(confirm):
        return rows
    if confirm_deadline is None:
        confirm_deadline = time.monotonic() + LIFECYCLE_WAIT_MARGIN_SECONDS
    remaining = confirm_deadline - time.monotonic()
    if remaining <= 0:
        return rows
    try:
        confirm(
            running.get("runtime") or spec.harness,
            spec.name,
            spec.member,
            timeout=remaining,
        )
    except Exception:
        return rows
    return harnesses.status()


def _pipe_refusal(cause, socket):
    if isinstance(cause, FileNotFoundError):
        return (
            "The main process of the private terminal host has ended, but one of its terminals is still running. "
            "Wait a few seconds and start the agent again. If this message stays, restart Windows."
        )
    if isinstance(cause, ForeignLocalIpcOwnerError):
        return (
            f"Another account on this computer holds the pipe name of the private terminal host ({socket}). "
            "Ask an administrator to end the program that holds it, then start the agent again."
        )
    if isinstance(cause, PermissionError):
        return (
            f"The private terminal host does not accept this daemon ({socket}). "
            "Most likely it runs with administrator rights: restart Windows, then start the daemon without them. "
            "If this message stays, another account holds the pipe name; ask an administrator to end that program."
        )
    if isinstance(cause, TimeoutError):
        return (
            f"The private terminal host does not answer in time ({socket}). It hangs, or another account keeps its pipe busy. "
            "Start the agent again. If this message stays, restart Windows."
        )
    return None


def _pipe_terminals(socket, *, without_interactive_row):
    try:
        return HcClient(socket).terminal_list(all=False)
    except HcTransportError as error:
        absent = (FileNotFoundError, ForeignLocalIpcOwnerError) if without_interactive_row else FileNotFoundError
        if isinstance(error.__cause__, absent) and not hc_holder_pipe_present(socket):
            return ()
        message = _pipe_refusal(error.__cause__, socket)
        if message is None:
            raise
        raise DaemonRequestError(ipc_errors.TERMINAL_HOST_UNAVAILABLE, message) from error


def check_model_choice(spec, agent=None):
    """Refuse a model vendor the terminal program would ignore; the saved choice of *agent* counts too."""
    from mobe.core.runtime.ports.interface import require_usable_model_choice

    require_usable_model_choice(spec, saved=agent)


def check_member(app, agent, spec, previous_rows, *, logical=False, confirm_deadline=None):
    """Refuse a start beside a member that runs.

    A socket file that nobody answers is what a power cut leaves.  A start in a
    terminal goes on: it brings the host up and looks for a live terminal itself.
    """
    check_model_choice(spec, agent)
    refusal = key_refusal(app, agent, spec, logical=logical)
    if refusal is not None:
        raise refusal
    if agent is not None and app._harnesses is not None:
        for row in _confirmed_status(app._harnesses, spec, confirm_deadline):
            if not matches_member(row, spec.name, spec.member):
                continue
            if row.get("state") in _FINISHING_STATES:
                raise DaemonRequestError(
                    ipc_errors.TERMINAL_STILL_FINISHING,
                    "The previous member process is still exiting.",
                )
            if _row_running(row):
                raise DaemonRequestError(
                    AgentAlreadyRunning.code,
                    _running_member_message(app._harnesses, row, previous_rows),
                )
    if not spec.headless:
        with terminal_errors():
            validate_hc_socket_paths(app.mobe_home)
    if agent is None:
        return
    socket = hc_core_socket_path(app.mobe_home)
    is_named_pipe = str(socket).lower().startswith("\\\\.\\pipe\\")
    if not is_named_pipe and not socket.exists():
        return
    without_interactive_row = spec.headless and all(row.headless for row in previous_rows)
    if (not is_named_pipe and (not spec.headless or without_interactive_row)
            and not probe_socket_alive(socket)):
        return
    with terminal_errors():
        if is_named_pipe:
            terminals = _pipe_terminals(socket, without_interactive_row=without_interactive_row)
        else:
            terminals = HcClient(socket).terminal_list(all=False)
    for terminal in terminals:
        identity = parse_member_terminal_labels(terminal.labels)
        if (
            identity
            and identity["agent_id"] == agent.agent_id
            and identity["member"] == spec.member
            and terminal.state == "live"
        ):
            break
    else:
        return
    if any(
        row.name == spec.name
        and row.member == spec.member
        and row.status == "running"
        for row in app.desired_state.load().harnesses
    ):
        raise DaemonRequestError(
            AgentAlreadyRunning.code,
            running_in_terminal(spec.name, spec.member),
        )
    raise DaemonRequestError(
        ipc_errors.TERMINAL_STILL_FINISHING,
        "The previous member terminal is still live.",
    )
