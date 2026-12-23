"""Shared canonical actor rows for top and targets; no new liveness authority."""
from mobe.core.app.status import build_actor_status_snapshot
from mobe.core.runtime.agent import stored_start_failure


def _start_failures(desired, registered):
    reasons = {}
    for spec in desired.harnesses:
        failure = stored_start_failure(desired, spec)
        if failure is not None:
            reasons.setdefault(spec.name, failure[0])
    return {agent.uri: reasons[agent.actor] for agent in registered if agent.actor in reasons}


def actor_status_snapshot(app):
    assert app._harnesses is not None
    assert app._presence is not None
    snapshot = app._current_worker_snapshot()
    desired = (snapshot.desired if snapshot is not None and snapshot.desired is not None
               else app.desired_state.load())
    if snapshot is not None:
        connectors = snapshot.statuses
        run_states = snapshot.run_states
    else:
        report = getattr(app._harnesses, "status", None)
        connectors = report() if callable(report) else ()
        run_states = app._cell_run_state_rows()

    def status_for_actor(actor, online):
        agent = app.agents.get(actor)
        if agent is not None:
            return app._registered_agent_status(agent, desired)
        return app._agent_target_status(actor, online, desired)

    registered = app.agents.list()
    return build_actor_status_snapshot(
        owner=app.owner, node_id=app.node_id, connectors=connectors,
        registered_actors=(agent.uri for agent in registered),
        registered_names={agent.actor: agent.uri for agent in registered},
        presence_actors=app._presence.online_actors(), status_for_actor=status_for_actor,
        run_states=run_states, start_failures=_start_failures(desired, registered),
    )
