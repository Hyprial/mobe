"""Operator authorization and readback for the default communication member."""

from base64 import b64decode
from dataclasses import asdict, dataclass
from hashlib import sha256

from mobe.core.runtime.harness import external_protocol as protocol

from ..access import denied, installations_for, local_subject, offers_for
from ..consent import Intent
from ..selection import Selections
from .source import Source, guarded, source_for, unavailable


@dataclass(frozen=True, slots=True)
class Authorized:
    source: Source
    intent: Intent


def _deliveries(app, agent):
    if not agent:
        return {"accepted": 0, "uncertain": 0}
    after = accepted = uncertain = 0
    while True:
        page = app._inbox.member_deliveries(agent.uri, agent.actor, after=after, limit=500)
        for row in page:
            if row["seq"] <= after or not row["messageIds"]:
                raise unavailable()
            after = row["seq"]
            if row["state"] == "confirmed":
                accepted += len(row["messageIds"])
            elif row["state"] in ("unknown", "retry_authorized"):
                uncertain += len(row["messageIds"])
            else:
                raise unavailable()
        if len(page) < 500:
            return {"accepted": accepted, "uncertain": uncertain}


def _prepare(app, params):
    name = params["name"]
    op = params["operation"]
    agent = app.agents.get(name)
    source = source_for(app, agent.actor if agent else app.agents.native_actor(name))
    subject = source.subject
    if (source.version != params.get("version")
            or Selections(app.state_dir).lookup(subject, op)):
        raise denied()
    proposal = params["host"]
    activity = _deliveries(app, agent)
    offer = offers_for(app).prepare(subject, proposal, operation=op, version=source.version,
                                    login=source.login, source=source.key)
    return {
        "ok": True, "operation": op, "account": subject.uid, "device": subject.device,
        "agent": agent.uri if agent else None, "member": subject.member,
        "create": agent is None, "legacy": source.legacy, "orgs": source.orgs,
        "currentHarness": source.row.harness if source.row else None,
        "host": proposal["host"], "subject": proposal["subject"], "context": proposal["context"],
        "authorization": proposal["authorization"], "attempts": activity,
        "scope": ["inbox", "send", "reply", "ack", "wake"], "expiresIn": 120,
        "stopsMember": bool(source.row and source.row.status == "running"), **offer,
    }


def record_installation(app, params):
    return guarded(lambda: installations_for(app).accept(params))


def _assignment(app, params):
    name = params["name"]
    subject, login = local_subject(app, app.agents.get(name))
    if name != subject.member:
        raise denied()
    store = Selections(app.state_dir)
    choice = store.get(subject)
    if (choice is None or choice.phase != "external" or choice.intent.target != "external"
            or choice.version != params["version"] or choice.intent.operation != params["operation"]
            or not store.started(choice)):
        raise denied()
    binding = choice.intent.proposed
    if binding is None:
        raise denied()
    offers = offers_for(app)
    installation = offers.installation(binding.route.host)
    if installation.key != binding.public_key:
        raise denied()
    result = {
        "ok": True, "issuer": subject.issuer, "account": subject.uid, "owner": subject.owner,
        "device": subject.device, "member": subject.member, "agent": subject.agent, "entity": subject.entity,
        **asdict(binding.route), "operation": choice.intent.operation, "version": choice.version,
        "source": choice.intent.source, "fingerprint": sha256(binding.public_key).hexdigest(),
    }
    if (store.get(subject) != choice or not store.started(choice)
            or offers.installation(binding.route.host) != installation
            or local_subject(app, app.agents.get(name)) != (subject, login)):
        raise denied()
    return result


def assignment(app, params):
    from ...agent_start.orchestrator import member_start_gate

    gate = member_start_gate(app, params["name"])
    if not gate.acquire(blocking=False):
        raise unavailable()
    try:
        return guarded(lambda: _assignment(app, params))
    finally:
        gate.release()


def prepare_connection(app, params):
    return guarded(lambda: _prepare(app, params))


def _authorize(app, name, confirmation):
    required = {"approval", "operation", "version", "signature", "confirm"}
    if (type(confirmation) is not dict or confirmation.keys() - {"oldStopped"} != required
            or confirmation["confirm"] is not True or type(confirmation["signature"]) is not str
            or len(confirmation["signature"]) != 88):
        raise denied()
    source = source_for(app, name)
    if source.legacy and confirmation.get("oldStopped") is not True:
        raise denied()
    signature = b64decode(confirmation["signature"], validate=True)
    intent = offers_for(app).confirm(
        confirmation["approval"], signature, source.subject,
        operation=confirmation["operation"], source=source.key, login=source.login,
    )
    if (intent.previous != source.version or intent.proposed.version != confirmation["version"]
            or not protocol.reference(intent.operation)):
        raise denied()
    return Authorized(source, intent)


def authorize(app, name, confirmation):
    return guarded(lambda: _authorize(app, name, confirmation))


def connection_status(app, params):
    from .lifecycle import connection_status as status

    return status(app, params)


def release_connection(app, params):
    from .handover import release

    return guarded(lambda: release(app, params))


def require_unreserved(app, agent, member):
    if agent is None or member != agent.actor or not hasattr(app, "state_dir"):
        return
    if guarded(lambda: Selections(app.state_dir).reserved(agent)):
        raise denied()
