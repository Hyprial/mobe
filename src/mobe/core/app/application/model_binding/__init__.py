"""Application composition for local model bindings and existing lifecycle authority."""


def session_models(app, actor: str, member: str | None):
    """Wire the authenticated turn into the same runtime as model configuration."""
    from mobe.kernel import member_actor_parts, parse_agent_uri
    from .configure.service import gateway_binding, launchable

    address = parse_agent_uri(actor)
    if address is None or address[:2] != (app.owner, app.node_id):
        raise ValueError("expected local agent")
    name, selected = member_actor_parts(address[2]) or (address[2], member)
    params = {"name": name}
    if selected:
        params["member"] = selected
    return gateway_binding(app, params, supports=launchable)
