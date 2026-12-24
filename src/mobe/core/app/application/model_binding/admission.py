"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.
"""

from dataclasses import replace
from mobe.core.runtime.agent.interface import LogicalConfiguration, intent_digest as intent_digest

from mobe.error import codes
from mobe.kernel import (
    DaemonRequestError, ProcessLivenessProbeError, ProcessLivenessState, probe_process, probe_process_group_or_pid,
    process_birth_identity,
)


class ModelLaunchAdmissionError(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True


def refuse(code, phase, reason):
    raise ModelLaunchAdmissionError(
        code, f"{code}: {phase}/{reason}", data={"phase": phase, "reason": reason}
    )


def status(app, agent, member):
    try:
        result = app.desired_state.model_binding_store.status(agent.agent_id, member)
    except Exception:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "state-unreadable")
    if result.cleanup is not None:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "destroy-cleanup-pending")
    if result.pending is not None:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "operation-in-progress")
    return result


def snapshot(binding):
    return {
        "bindingRef": binding.binding_ref,
        "bindingRevision": binding.binding_revision,
    }


def connection_provider(configuration):
    if isinstance(configuration, LogicalConfiguration):
        return None
    from mobe.core.edge.adapters.harness.pi.bindings import connection_provider_id

    return connection_provider_id(
        configuration.connection_ref, configuration.config_revision
    )


def validate_cell(app, agent, member, binding):
    from mobe.core.app.application.actors.cell_admin.service import (
        _require_agent_cell,
    )
    from mobe.core.domain.cells.structure import parse_structure

    try:
        cell = _require_agent_cell(getattr(app, "_cell_runtime", None), agent)
        structure = parse_structure(cell)
        selected = next(
            row
            for row in structure.members
            if row.name == member and row.role == "harness"
        )
        config = binding.configuration
        agrees = (
            not structure.problems
            and selected.kind == config.harness
            and selected.model == config.model
            and intent_digest(member, selected.kind, selected.model)
            == config.intent_digest
        )
    except Exception:
        agrees = False
    if not agrees:
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "cell-intent-mismatch")


def select(app, spec, *, allow_unpinned=False):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    agent = app.agents.get(spec.name)
    if agent is None:
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        return None
    member = launch_member_name(agent, spec)
    binding = status(app, agent, member).binding
    if binding is None:
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        return None
    if spec.model_binding != snapshot(binding) and not (
        allow_unpinned and spec.model_binding is None
    ):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
    config = binding.configuration
    if isinstance(config, LogicalConfiguration):
        if config.harness == "agy":
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
        if config.mode != ("headless" if spec.headless else "interactive"):
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
        if config.harness != spec.harness or spec.model_provider is not None:
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
        if spec.model is not None and spec.model != config.model:
            refuse(codes.MODEL_RESUME_MISMATCH if spec.model_binding else codes.MODEL_COMBINATION_UNSUPPORTED,
                   "admission", "model-mismatch")
        validate_cell(app, agent, member, binding)
        return binding
    if not spec.headless and config.auth_kind == "connection":
        raise ModelLaunchAdmissionError(codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
                                        "Interactive launches require native authentication.")
    if (
        config.auth_kind != "connection"
        or config.harness != "pi"
        or spec.harness != "pi"
    ):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if config.mode != "headless" or not spec.headless:
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
    if spec.model not in (None, config.model) or spec.model_provider not in (
        None,
        connection_provider(config),
    ):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    validate_cell(app, agent, member, binding)
    return binding


def saved_session_model(rows, spec):
    if spec.session_ref is None:
        return None
    matches = [row for row in rows if row.name == spec.name and row.harness == spec.harness
               and (row.member or row.name) == (spec.member or spec.name) and row.session_ref == spec.session_ref]
    if (len(matches) != 1 or matches[0].model_binding is None or spec.model_binding is None
            or matches[0].model_binding['bindingRef'] != spec.model_binding['bindingRef'] or not matches[0].model):
        refuse(codes.MODEL_RESUME_MISMATCH, 'admission', 'model-mismatch')
    return matches[0].model


def saved_session_folder(spec, session_ref, agent_home):
    """The folder that holds the conversation: the one in use, or else the one an older version left behind.

    Only a folder that was read counts as not holding it; one that cannot be read refuses.
    A link that could not be followed refuses only if neither folder has the conversation.
    """
    from mobe.core.runtime.ports.interface import binding_directory, older_directory

    try:
        root, older = binding_directory(spec, agent_home), older_directory(spec, agent_home)
        absent = _absence(spec, session_ref, root)
        if absent is None:
            return root
        if older is not None:
            absent_too = _absence(spec, session_ref, older)
            if absent_too is None:
                return older
            absent = absent_too if _is_absence(absent) else absent
    except OSError as error:
        raise _unreadable(spec, session_ref, error) from error
    raise absent


def _absence(spec, session_ref, root):
    """None if the folder holds the conversation, the refusal if it was not found there; else raises."""
    try:
        _require_session(spec, session_ref, root)
    except DaemonRequestError as error:
        if not _is_absence(error) and getattr(error.__cause__, 'reason', None) != 'closed-link':
            raise
        return error
    return None


def _is_absence(error):
    return error.code == codes.RESUME_SESSION_NOT_FOUND and (error.data or {}).get('reason') == 'not-found'


def _unreadable(spec, session_ref, error):
    message = f'Cannot check the harness data of {spec.name}: {error}; nothing was started'
    if session_ref is None:
        return RuntimeError(message)
    return DaemonRequestError(codes.RESUME_SESSION_NOT_FOUND, message, {
        'harness': spec.harness, 'name': spec.name, 'sessionRef': session_ref, 'reason': 'unusable'})


def _require_session(spec, session_ref, root):
    from mobe.core.app.composition.harness_conversations import conversation_locators
    from mobe.core.app.lifecycle.primitives import require_resumable_session

    if not root.is_dir():
        raise DaemonRequestError(codes.RESUME_SESSION_NOT_FOUND, 'Private model session is missing.', {
            'harness': spec.harness, 'name': spec.name, 'sessionRef': session_ref, 'reason': 'not-found'})
    if spec.harness in conversation_locators():
        require_resumable_session(
            harness=spec.harness, name=spec.name, headless=spec.headless,
            cwd=spec.cwd or '', session_ref=session_ref, home=root,
            member_folder=root,
        )


def must_keep_folder(app, spec, agent_home):
    """Whether this launch has to run in the folder an older version used.

    A session that is in neither folder starts in the new one, like a member with a
    single folder. A folder that cannot be read refuses the start: Pi would otherwise
    open an empty session under the same id.
    """
    from mobe.core.runtime.ports.interface import older_directory

    try:
        if earlier_worker_may_run(app, spec, agent_home):
            return True
        older = older_directory(spec, agent_home) if spec.session_ref else None
    except OSError as error:
        raise _unreadable(spec, spec.session_ref, error) from error
    if older is None:
        return False
    try:
        return saved_session_folder(spec, spec.session_ref, agent_home) == older
    except DaemonRequestError as error:
        if not _is_absence(error):
            raise
        return False


def earlier_worker_may_run(app, spec, agent_home):
    """Whether a worker an earlier daemon left may still use the folder this headless start would move."""
    from mobe.core.runtime.ports.interface import takeover_pending

    harnesses = getattr(app, '_harnesses', None)
    if harnesses is None or not spec.headless or not takeover_pending(spec, agent_home):
        return False
    identity = f'{spec.harness}:{spec.member or spec.name}'
    return any(row['harnessId'] == identity and not _has_ended(row) for row in harnesses.orphan_status())


def _has_ended(row):
    """True only on evidence: the process and its group are gone, or its number belongs to another process."""
    from mobe.core.app.processes.orphan_processes import process_identities_comparable, process_identities_match

    pid, marker = row['pid'], row['marker']
    if not pid:
        return False
    try:
        if probe_process_group_or_pid(pid).state is ProcessLivenessState.DEAD:
            probe_process(pid)
    except ProcessLookupError:
        return True
    except (OSError, ProcessLivenessProbeError):
        return False
    try:
        running = process_birth_identity(pid)
    except OSError:
        return False
    return bool(marker and running and process_identities_comparable(marker, running)
                and not process_identities_match(marker, running))


def pin(app, spec):
    binding = select(app, spec, allow_unpinned=True)
    if binding is None:
        return spec
    return replace(
        spec,
        model_binding=snapshot(binding),
        model=binding.configuration.model,
        model_provider=connection_provider(binding.configuration),
    )
