"""Project saved bindings before the first successful launch, without reading Keys."""

from dataclasses import replace

from mobe.kernel import HarnessLaunchSpec

from .admission import refuse_resume, snapshot, status, validate_cell


class StartupModels:
    """Index one directory read's model selections for its compensated starts."""

    def __init__(self, desired):
        self.bindings = {(row.agent_id, row.member_id): row for row in desired.model_bindings}
        self.pending = {(row.agent_id, row.member_id) for row in desired.model_binding_operations
                        if row.phase == "prepared"}
        self.cleaning = {row.agent_id for row in desired.model_agent_lifecycle}

    def matches(self, app, agent, spec):
        from mobe.core.app.composition.cells.reconcile import launch_member_name
        from mobe.identity import AgentError
        from mobe.kernel import DaemonRequestError

        member = launch_member_name(agent, spec)
        try:
            agent_id = agent.agent_id
        except AgentError:
            agent_id = agent.entity_token
        key = agent_id, member
        if key in self.pending or agent_id in self.cleaning:
            return False
        if spec.harness == "external":
            from mobe.core.app.application.actors.communications import allowed

            return allowed(app, agent, spec)
        binding = self.bindings.get(key)
        if spec.model_binding is None:
            return binding is None
        if binding is None:
            return False
        if spec != _with_binding(spec, binding):
            return False
        try:
            validate_cell(app, agent, member, binding)
        except DaemonRequestError:
            return False
        return True


def pin_saved_session(app, spec):
    """Refresh the revision of a durable session at restore admission, preserving its saved intent."""
    if spec.session_ref is None or spec.model_binding is None:
        return spec
    from mobe.core.app.composition.cells.reconcile import launch_member_name
    from mobe.kernel import DaemonRequestError

    agent = app.agents.get(spec.name)
    if agent is None:
        return spec
    try:
        binding = status(app, agent, launch_member_name(agent, spec)).binding
    except DaemonRequestError:
        return spec
    if binding is None or spec.model_binding['bindingRef'] != binding.binding_ref:
        return spec
    return replace(spec, model_binding=snapshot(binding))


def launch_row(app, agent, member, row):
    if row is not None and row.harness == "external":
        from mobe.core.app.application.actors.communications import approved

        approved(app, agent, row)
        return row
    binding = status(app, agent, member).binding
    if binding is None:
        return row
    validate_cell(app, agent, member, binding)
    config = binding.configuration
    if row is None:
        return None
    if row.session_ref and (row.model_binding is None or row.model_binding['bindingRef'] != binding.binding_ref
                            or row.harness != config.harness or row.model != config.model):
        refuse_resume((row,), _with_binding(row, binding))
    return _with_binding(row, binding)


def _with_binding(row: HarnessLaunchSpec, binding) -> HarnessLaunchSpec:
    """Project the selected member onto both launch rows and failed-start comparisons."""
    config = binding.configuration
    return replace(
        row,
        harness=config.harness,
        model=config.model,
        model_provider=None,
        model_binding=snapshot(binding),
    )
