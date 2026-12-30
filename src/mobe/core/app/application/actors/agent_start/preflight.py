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
# - Codex arguments that switch approvals off stay saved and the start is
#   refused (2026-12-24): mobe does not drop a user's setting by itself.  A new
#   message can trigger that start with nobody watching, so the refusal is kept
#   in ``_refused_starts`` and ``agent.list`` shows it as ``startupFailure``
#   until the next start of the Agent or of the daemon.
# - Only a granted model key refuses a start, and only without a Magpie model
#   (#2827, 2026-12-25). Service keys are left out of the terminal and named in
#   the start result. A key that is stored but not granted was never given to an
#   Agent, so it says nothing about a start.
"""Read member launch evidence before changing the Agent or its launch intent."""

import time
from shlex import quote
from uuid import uuid4

from mobe.core.runtime.harness import STORED_MODEL_KEY_REFUSED
from mobe.identity import AgentAlreadyRunning
from mobe.kernel import (
    ForeignLocalIpcOwnerError,
    LIFECYCLE_WAIT_MARGIN_SECONDS,
    DaemonRequestError,
    hc_core_socket_path,
    hc_holder_pipe_present,
    ipc_errors,
    member_actor_uri,
)
from mobe.core.app.terminals import (
    HcClient,
    HcTransportError,
    probe_socket_alive,
    terminal_errors,
)
from mobe.core.app.terminals.members import clear_ended_member_binding
from mobe.core.app.terminals.old_codex import NOT_CONFIRMED, end_old_codex
from mobe.core.app.terminals.supervisor.environment import (
    validate_hc_socket_paths,
)
from mobe.core.app.terminals.supervisor.naming import parse_member_terminal_labels


def requires_secret(app, agent, harness, *, logical=False):
    """Whether this start would need a stored model key; a bound Magpie model needs none."""
    if logical:
        return False
    registry = app._agent_registry
    if agent is None:
        default = registry.default_claude_credential() if harness == "claude" else None
        return default is not None and default["kind"] != "native"
    return any(grant.logical_launch_purpose() == "model" for grant in registry.secret_inventory(agent.actor))


def _codex_args_remedy(agent):
    from mobe.core.edge.adapters.harness.codex.interface import interactive_codex_runtime_args

    try:
        interactive_codex_runtime_args(() if agent is None else agent.args_for("codex"))
    except ValueError:
        return f"It is saved on the Agent; remove the saved Codex arguments with 'mobe agent args clear {quote(agent.actor)} codex'"
    return "Leave it out of this start"


def check_codex_launch(app, spec, agent, receipt):
    """Refuse unusable merged inputs before handing a member to the terminal host."""
    from mobe.core.app.plugins import codex_plan, load_manifest
    from mobe.core.edge.adapters.harness.codex.interface import interactive_codex_runtime_args, preflight_member_credential, validate_codex_member_plugins
    from mobe.core.runtime.ports import AgentRuntimeError
    from ..harness_args import harness_args_invalid

    refused = app.__dict__.setdefault("_refused_starts", {})
    refused.pop(spec.name, None)
    try:
        interactive_codex_runtime_args(spec.args)
    except ValueError as error:
        failure = harness_args_invalid(spec.harness, error, reason=f"{error}. {_codex_args_remedy(agent)}")
        if agent is not None:
            refused[spec.name] = (agent.entity_token, {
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


def _running_member_message(harnesses, row, previous_rows):
    actor = getattr(harnesses, "actor", None)
    if actor is not None:
        incumbent = actor.projection.read_launch_spec(row["id"])
    else:
        incumbent = next((spec for spec in previous_rows if spec.harness == row.get("runtime")), None)
    if incumbent is None or not matches_member(row, incumbent.name, incumbent.member):
        return "Member already running."
    if not incumbent.headless:
        return "Member already running. Use 'mobe agent tui attach' to open its terminal."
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


def check_member_not_running(app, agent, spec, previous_rows, *, confirm_deadline=None):
    """Confirm exit observation before deciding whether a member is already running."""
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


def clear_old_member(app, agent, spec) -> bool:
    """End a pre-update member terminal and release its seeded binding if shelved."""
    if agent is None:
        return False
    socket = hc_core_socket_path(app.mobe_home)
    before = app.__dict__.get("_old_codex", {}).get((agent.agent_id, spec.member or spec.name))
    with terminal_errors():
        if not end_old_codex(app, agent.agent_id, spec.member or spec.name, spec.harness):
            raise DaemonRequestError(ipc_errors.TERMINAL_STILL_FINISHING, NOT_CONFIRMED)
    if spec.headless:
        return False
    return clear_ended_member_binding(app, agent, spec, before, socket)


def check_member(
    app,
    agent,
    spec,
    previous_rows,
    *,
    logical=False,
    confirm_deadline=None,
    running_checked=False,
    old_checked=False,
):
    """Refuse a start beside a member that runs.

    A socket file that nobody answers is what a power cut leaves.  A start in a
    terminal goes on: it brings the host up and looks for a live terminal itself.
    """
    if not spec.headless and requires_secret(app, agent, spec.harness, logical=logical):
        raise DaemonRequestError(
            ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
            STORED_MODEL_KEY_REFUSED,
        )
    if not running_checked:
        check_member_not_running(
            app, agent, spec, previous_rows, confirm_deadline=confirm_deadline
        )
    if not spec.headless:
        with terminal_errors():
            validate_hc_socket_paths(app.mobe_home)
    if agent is None:
        return
    socket = hc_core_socket_path(app.mobe_home)
    is_named_pipe = str(socket).lower().startswith("\\\\.\\pipe\\")
    if not old_checked:
        clear_old_member(app, agent, spec)
    if not is_named_pipe and not socket.exists():
        return
    if (
        not is_named_pipe
        and (not spec.headless or all(row.headless for row in previous_rows))
        and not probe_socket_alive(socket)
    ):
        return
    with terminal_errors():
        if is_named_pipe:
            without_interactive_row = spec.headless and all(row.headless for row in previous_rows)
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
            "Member already running. Use 'mobe agent tui attach'.",
        )
    raise DaemonRequestError(
        ipc_errors.TERMINAL_STILL_FINISHING,
        "The previous member terminal is still live.",
    )


def check_models(app, agent, create):
    """Refuse a start the user has to fix in Magpie first; this only reads.

    The refusals ``agent.create`` gives an existing Agent come first, so a
    running Agent answers as always and Magpie is not asked.
    """
    from mobe.core.app.application.model_binding.configure.service import require_models
    from mobe.core.app.bootstrap.names import require_agent_name_available
    from mobe.core.domain.cells.interface import refuse_foreign_owner_launch
    from mobe.identity import RUNTIME_HEADLESS, RUNTIME_INTERACTIVE
    from mobe.kernel import WORKER_HARNESS

    name, member = create["name"], create["member"]
    require_agent_name_available(app, name)
    refuse_foreign_owner_launch(agent, app.owner)
    if agent is not None:
        harness = create["harness"]
        address = agent.uri if member == name else app._agent_address(member_actor_uri(name, member), agent.owner)
        app._refuse_if_running(
            address,
            harness=harness,
            runtime=RUNTIME_HEADLESS if harness == WORKER_HARNESS else RUNTIME_INTERACTIVE,
        )
    require_models(app)
