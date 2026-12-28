"""Run the create and lifecycle authorities under one daemon request.

Decision record (S4 unified start, 2026-12-02; A8 merge 2026-12-03)
- One request runs the registered ``agent.create`` authority and the lifecycle
  launch under a per-member gate, so two starts of the same member cannot
  interleave their create and launch.
- A resume compensates only the Agent mutation it made itself: on a refusal
  from the lifecycle funnel the Agent is restored from the snapshot the create
  returned before the refusal propagates.
- A8 (2026-12-03): the lifecycle result carries a bare neutral code, so a
  harness-related refusal from the funnel leaves through ``_with_harness``
  here.  The wrapper is the package's own (it is defined next to the other
  exit, the explicit Pi approval refusal); the import is local because the
  package imports this module.
- The wrapping precedes the rollback on purpose.  A rollback that fails
  raises its own error from the one it was handed, so an unwrapped refusal
  would reach the caller without ``data.harness`` exactly when the Agent
  could not be restored (merge review, 2026-12-03; locked by
  ``neutral_codes/test_start_failure_harness_rollback.py``).

Decision record (#2874, 2026-12-24)
- New messages do not wake Claude in a terminal with a Magpie model (KP-478),
  and nothing told the user.  A successful start says so in ``warnings``.
- A binding on the launch spec is enough to know: ``admission.select`` refuses
  the older kinds of binding for Claude, so only a Magpie one gets here.
  Reading it again could fail a start that has succeeded.

Decision record (#2930, 2026-12-25)
- A terminal Codex that is too old is named in ``warnings``. A start that fails
  has no warnings, so there the sentence follows the message of the error; the
  type, the code and the data stay as they were.

Decision record (#2994, 2026-12-25)
- ``check_models`` runs directly before the create, the first change of the
  Agent record. It only reads: the launch starts a stopped Magpie, inside its
  own time limit and where a stop reaches it.
"""

from dataclasses import replace
from threading import Lock
from uuid import uuid4
from weakref import WeakValueDictionary

from mobe.core.runtime.agent import (
    HarnessMemberOwnerConflict,
    check_harness_member_owner,
)
from mobe.identity import AgentAlreadyRunning
from mobe.kernel import DaemonRequestError, MemberLaunchKey, ipc_errors

from .preflight import check_models
from .rollback import restore_agent, take_snapshots


CLAUDE_NOT_WOKEN_NOTICE = (
    "This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: "
    "type in the terminal. To receive messages automatically, run it in the background."
)

_member_gate_lock = Lock()
_member_gates = WeakValueDictionary()


def member_start_gate(app, member):
    with _member_gate_lock:
        gate = _member_gates.get((app, member))
        if gate is None:
            gate = Lock()
            _member_gates[(app, member)] = gate
        return gate


def start_warnings(spec, reported):
    """What the answer of a start of *spec* warns about: what the start *reported*, and the notice above."""
    warnings = [item for item in reported if isinstance(item, str) and item]
    if spec.harness == "claude" and not spec.headless and spec.model_binding is not None:
        warnings.append(CLAUDE_NOT_WOKEN_NOTICE)
    return warnings


def old_codex_warning(spec, command):
    """The sentence about an old Codex, for the *command* a terminal start of *spec* runs; empty without one."""
    if spec.harness != "codex" or spec.headless:
        return []
    from mobe.core.edge.adapters.harness.codex.interface import old_codex_notice

    notice = old_codex_notice(tuple(command or spec.resolved_command(("codex",))))
    return [notice] if notice else []


def start_member(app, agent, launch, create, spec, *, retained, exclude_stored_pi_approval, needs_models=False):
    key = MemberLaunchKey(spec.member or spec.name, spec.harness)
    before = app.desired_state.load()
    try:
        check_harness_member_owner(before, key, spec.name)
    except HarnessMemberOwnerConflict as error:
        raise DaemonRequestError(AgentAlreadyRunning.code, str(error)) from error
    tokens = {r.resource_key: r.resource_token for r in before.lifecycle_resources if r.domain == 'harness'}
    sources = tuple((row, tokens.get(f'harness:{row.harness}:{key.member}')) for row in before.harnesses
                    if agent is not None and row.name == agent.actor and (row.member or row.name) == key.member
                    and row.harness != key.harness)
    result = _start_claimed_member(app, agent, launch, create, spec, sources=sources,
                                   retained=retained, exclude_stored_pi_approval=exclude_stored_pi_approval,
                                   needs_models=needs_models)
    if sources and result['running']:
        _retire_superseded_harnesses(app, sources, agent)
    return result


def confirm_member_handover(app, spec, operation_id, entity_token, sources):
    receipt = app._state_persistence.settled_journal.completed_receipt(operation_id, 'harness.ensure', 'forward')
    current = app.agents.get(spec.name)
    if current is None or current.entity_token != entity_token:
        raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, 'Agent changed before handover confirmation.')
    if not app.desired_state.confirm_member_handover(spec.name, spec.member or spec.name, spec.harness,
                                                     receipt.attempt_token, receipt.resource_token, sources):
        raise DaemonRequestError(ipc_errors.LIFECYCLE_ATTEMPT_SETTLED, 'Member changed before handover confirmation.')


def _retire_superseded_harnesses(app, sources, agent):
    from mobe.core.app.lifecycle_manager import LifecycleOperation

    for row, token in sources:
        target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token,
                         deactivate_fences=(("harness", token),), retire_observed_harness=True)
        app._run_lifecycle_operation(LifecycleOperation.deactivate(f"member-handover:{uuid4().hex}", target))


def _start_claimed_member(app, agent, launch, create, spec, *, sources, retained, exclude_stored_pi_approval,
                          needs_models):
    from mobe.core.domain.cells.interface import begin_supervision
    from mobe.core.edge.api import invoke_registered_request
    from . import _with_harness

    if spec.session_ref is not None:
        if agent is None:
            raise DaemonRequestError(
                ipc_errors.AGENT_NOT_FOUND, "Resume requires an existing Agent."
            )
        app._require_resumable_session(spec, spec.session_ref)
        create["includeResumeSnapshot"] = True
    try:
        if needs_models:
            check_models(app, agent, create)
        if agent is not None:
            begin_supervision(app.agents, agent)
        if spec.session_ref is None:
            created = invoke_registered_request(app, "agent.create", create)
        else:
            created = app.agent_request(
                "agent.create", create, resume_token=agent.entity_token
            )
    except DaemonRequestError as error:
        if (
            error.code == AgentAlreadyRunning.code
            and (error.data or {}).get("existing", {}).get("runtime") == "interactive"
        ):
            raise DaemonRequestError(
                error.code,
                "Member already running. Use 'mobe agent tui attach'.",
                error.data,
            ) from error
        raise
    snapshots = take_snapshots(created) if spec.session_ref is not None else None
    if snapshots is not None:
        launch["operationId"] = f"lifecycle-start:{uuid4().hex}"
    old_codex = old_codex_warning(spec, launch.get("command"))
    try:
        fence = (
            {"expected_entity_token": agent.entity_token}
            if snapshots is not None
            else {}
        )
        if sources:
            fence['handover_sources'] = tuple((row.harness, token) for row, token in sources)
            fence['handover_entity_token'] = agent.entity_token
        if retained is not None:
            fence["retained_stopped_launch"] = retained
        if exclude_stored_pi_approval:
            fence["exclude_stored_pi_approval"] = True
        started = app._ipc_lifecycle_start("lifecycle.start", launch, **fence)
        if (
            spec.session_ref is not None
            and started.get("sessionRef") != spec.session_ref
        ):
            raise DaemonRequestError(
                ipc_errors.STRICT_RESUME_FAILED,
                "The worker did not establish the requested session.",
                {
                    "harness": spec.harness,
                    "name": spec.name,
                    "sessionRef": spec.session_ref,
                    "established": started.get("sessionRef"),
                },
            )
    except DaemonRequestError as error:
        updated = _with_harness(error, spec.harness)
        if old_codex:
            updated.args = (" ".join([str(updated), *old_codex]),)
        if snapshots is not None:
            restore_agent(app, snapshots, updated, launch["operationId"], spec)
        if updated is error:
            raise
        raise updated from error
    if spec.harness in {"claude", "pi", "codex"} and not spec.headless:
        from mobe.core.app.terminals.members import started_member_refs

        started = {**started, **started_member_refs(app, spec)}
    warnings = start_warnings(spec, started.get("warnings", ()))
    warnings.extend(old_codex)
    return {
        "ok": True,
        "accepted": True,
        "running": started.get("readiness") != "unconfirmed",
        **({"warnings": warnings} if warnings else {}),
        **({"mode": "interactive"} if not spec.headless else {}),
        **{
            key: started[key]
            for key in ("sessionRef", "harnessHandover", "terminal")
            if key in started
        },
    }
