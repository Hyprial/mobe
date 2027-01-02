"""The local member and installation must match at start, restore and each use."""

from __future__ import annotations

from threading import RLock

from mobe.core.domain.cells.interface import attached_earlier, is_user_agent
from mobe.kernel import DaemonRequestError, ipc_errors

from .consent import Offers, Subject
from .installations import Installations
from .selection import Selections

_init = RLock()


def installations_for(app) -> Installations:
    with _init:
        registry = getattr(app, "_communication_installations", None)
        if registry is None:
            registry = app._communication_installations = Installations(app)
        return registry


def offers_for(app) -> Offers:
    with _init:
        offers = getattr(app, "_communication_offers", None)
        if offers is None:
            offers = app._communication_offers = Offers(installations_for(app).resolve)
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


def approved(app, agent, spec, *, launching=False, require_started=False):
    if (agent is None or attached_earlier(agent) or spec.harness != "external" or spec.member != agent.actor
            or spec.name != agent.actor or spec.pinned_owner not in (None, app.owner)):
        raise denied()
    try:
        subject, login = local_subject(app, agent)
        store = Selections(app.state_dir)
        binding = store.authorized(subject, spec.connector_version, require_started=require_started)
        if binding is None:
            raise denied()
        try:
            installed = offers_for(app).installation(binding.route.host)
        except Exception:
            installed = None
        if installed and installed.key == binding.public_key:
            return binding, login, installed.generation
        if launching:
            store.reject_launch(subject, binding.version)
    except Exception as error:
        raise denied() from error
    raise denied()


def allowed(app, agent, spec):
    try:
        approved(app, agent, spec)
        return True
    except DaemonRequestError:
        return False


def session_allowed(app, actor, *, native=False, recipient=None):
    """Check the durable handover decision even when a running snapshot predates it."""
    if getattr(app, "state_dir", None) is None:
        return True
    try:
        store = Selections(app.state_dir)
        if not store.path.exists():
            return True
        agent = app.agents.get(actor)
        if recipient is not None and agent and agent.uri != recipient:
            return True
        if native:
            return not store.reserved(agent)
        return store.phase_for(agent) in {None, "native", "revoked", "external"}
    except Exception:
        return False


def native_allowed(app, spec):
    return (spec.member or spec.name) != spec.name or session_allowed(app, spec.name, native=True)


def worker_online(app, status, *, specs_by_status_id=None):
    if not status.get("running"):
        return False
    if status.get("runtime") != "external" and not str(status.get("id", "")).startswith("external:"):
        name = status["name"]
        if session_allowed(app, name, native=True):
            return True
        if specs_by_status_id is None:
            try:
                specs_by_status_id = {
                    f"{spec.harness}:{spec.member or spec.name}": spec
                    for spec in app.desired_state.load().harnesses
                }
            except Exception:
                return False
        spec = specs_by_status_id.get(str(status.get("id")))
        return bool(spec and spec.name == name and spec.member and spec.member != name)
    connector = getattr(app, "_member_terminal_connector", None)
    actor = app._canonical_harness_uri(status["name"])
    process = connector.communication(actor) if connector else None
    return bool(process and process.reachable())
