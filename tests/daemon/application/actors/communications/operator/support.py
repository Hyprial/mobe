"""Real application, journal, Cell and registry with a pinned test-only host."""

from base64 import b64decode, b64encode
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.application.actors.communications import Offers, Selections
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

from ..test_selection import proposal


@pytest.fixture
def operator(real_rig, monkeypatch):
    app, launcher = real_rig
    key = Ed25519PrivateKey.generate()
    local = SimpleNamespace(app=app, launcher=launcher, store=Selections(app.state_dir), signer=key,
                            login=("test-issuer", "test-user", 4), supervisor=Supervisor(), orgs=[])
    local.supervisor.core_absent = lambda: not local.supervisor.rows
    local.supervisor.close_for_daemon_shutdown = lambda *args, **kwargs: None
    app._member_terminal_supervisor = local.supervisor
    app._inbox.member_deliveries = lambda *a, **kw: []
    app._inbox.expire_member_retries = lambda actor, member: True
    app._communication_offers = Offers(
        lambda host: key.public_key().public_bytes_raw() if host == "installation" else None,
    )
    monkeypatch.setattr(app, "_bound_grantor", lambda _: local.login)
    monkeypatch.setattr(app, "agent_org_listing", lambda params, *, listed: {
        "agentId": app.agents.require(params["name"]).agent_id, "orgs": local.orgs,
    })
    return local


def prepare(rig, name="foo", operation="connect", *, version=None, **host):
    from mobe.core.app.application.actors.communications.operator import prepare_connection

    return prepare_connection(rig.app, {"name": name, "operation": operation, "host": proposal(**host),
                                        **({"version": version} if version else {})})


def confirmation(rig, offer, **options):
    signature = rig.signer.sign(b64decode(offer["challenge"]))
    return {
        "operation": offer["operation"], "version": offer["version"], "approval": offer["approval"],
        "signature": b64encode(signature).decode(), "confirm": True, **options,
    }
