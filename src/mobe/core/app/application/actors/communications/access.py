"""The local member and installation must match at start, restore and each use."""

from __future__ import annotations

from threading import Lock

from mobe.core.domain.cells.interface import attached_earlier, is_user_agent
from mobe.kernel import DaemonRequestError, ipc_errors

from .consent import Offers, Subject
from .selection import Selections

_init = Lock()


def offers_for(app) -> Offers:
    with _init:
        offers = getattr(app, "_communication_offers", None)
        if offers is None:
            offers = app._communication_offers = Offers()
        return offers


def denied():
    return DaemonRequestError(
        ipc_errors.CALLER_NOT_AUTHORIZED, "No approved communication route for this member."
    )


def local_subject(app, agent):
    if (agent is None or agent.is_main or is_user_agent(agent) or agent.owner != app.owner or not agent.entity_token
            or agent.machine != app.node_id or app.agents.find_destroy_plan(agent.uri) is not None):
        raise denied()
    principal = app._bound_grantor(app.owner)
    if principal is None:
        raise denied()
    issuer, uid, login = principal
    return Subject(issuer, uid, app.owner, app.node_id, agent.uri, str(agent.entity_token), agent.actor), login


def approved(app, agent, spec):
    if (agent is None or attached_earlier(agent) or spec.harness != "external" or spec.member != agent.actor
            or spec.name != agent.actor or spec.pinned_owner not in (None, app.owner)):
        raise denied()
    try:
        subject, login = local_subject(app, agent)
        binding = Selections(app.state_dir).authorized(subject, spec.connector_version)
        if binding and offers_for(app).resolve(binding.route.host) == binding.public_key:
            return binding, login
    except Exception as error:
        raise denied() from error
    raise denied()


def allowed(app, agent, spec):
    try:
        approved(app, agent, spec)
        return True
    except DaemonRequestError:
        return False


def worker_online(app, status):
    if not status.get("running"):
        return False
    if status.get("runtime") != "external" and not str(status.get("id", "")).startswith("external:"):
        return True
    connector = getattr(app, "_member_terminal_connector", None)
    actor = app._canonical_harness_uri(status["name"])
    process = connector.communication(actor) if connector else None
    return bool(process and process.reachable())
