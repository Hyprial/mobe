"""Project saved bindings before the first successful launch, without reading Keys."""

import shutil
from dataclasses import replace

from mobe.kernel import HarnessLaunchSpec

from .admission import connection_provider, snapshot, status, validate_cell


def pin_saved_session(app, spec):
    """Refresh the revision of a durable session at restore admission, preserving its saved intent."""
    if spec.session_ref is None or spec.model_binding is None:
        return spec
    from mobe.core.app.composition.cells.reconcile import launch_member_name
    from mobe.core.runtime.agent.interface import LogicalConfiguration
    from mobe.kernel import DaemonRequestError

    agent = app.agents.get(spec.name)
    if agent is None:
        return spec
    try:
        binding = status(app, agent, launch_member_name(agent, spec)).binding
    except DaemonRequestError:
        return spec
    if (binding is None or not isinstance(binding.configuration, LogicalConfiguration)
            or spec.model_binding['bindingRef'] != binding.binding_ref):
        return spec
    return replace(spec, model_binding=snapshot(binding))


def launch_row(app, agent, member, row):
    binding = status(app, agent, member).binding
    if binding is None:
        return row
    validate_cell(app, agent, member, binding)
    config = binding.configuration
    from mobe.core.runtime.agent.interface import LogicalConfiguration
    from mobe.error import codes
    from .admission import refuse

    if isinstance(config, LogicalConfiguration):
        if row is None:
            return None
        if row.session_ref and (row.model_binding is None or row.model_binding['bindingRef'] != binding.binding_ref
                                or row.harness != config.harness or row.model != config.model):
            refuse(codes.MODEL_RESUME_MISMATCH, 'admission', 'model-mismatch')
    elif (
        config.auth_kind != "connection"
        or config.harness != "pi"
        or config.mode != "headless"
    ):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if row is None:
        binary = shutil.which(config.harness)
        cwd = agent.cwd or app._agent_session_domains.agent.resolve_workspace_path(
            agent.actor
        )
        row = HarnessLaunchSpec(
            config.harness,
            agent.actor,
            config.mode == 'headless',
            cwd=str(cwd),
            command=() if binary is None else (binary,),
            member=agent.actor if member == agent.uri else member,
        )
    return replace(
        row,
        harness=config.harness,
        model=config.model,
        model_provider=connection_provider(config),
        model_binding=snapshot(binding),
    )
