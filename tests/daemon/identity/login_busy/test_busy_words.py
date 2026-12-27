"""While the sign-in service is busy, a command says so and never that the session is missing (#2504).

The errors come from the real clients and the real service answer, not from hand-made exceptions, so a change
in either layer shows here.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding import org_registry
from mobe.core.domain.cells.kinds.org.network.authorities.polling import PollHistory
from mobe.core.domain.cells.kinds.org.network.create.claim import (
    CreateClaimFailed, CreateClaimPlan, execute_create_claim,
)
from mobe.core.domain.cells.kinds.org.network.request.policy import mailbox_failure
from mobe.core.domain.cells.kinds.org.network.request.requester import MailboxRequester
from mobe.core.domain.cells.kinds.org.network.state import org_create_intent
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.uuid_claim.support import IsolatedOrgApp

from .support import ORG, Issuer, busy, intent, mailbox_call, mailbox_port, make_registry_claim_port, registry_call

TEXT = "登录服务繁忙，请稍后再试"


@pytest.fixture
def busy_home(tmp_path: Path):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        issuer.answers = [busy("7")]
        yield home, issuer
        assert len(issuer.token_calls) == 1
        assert not intent(home).exists()


def test_creating_an_organization_says_the_service_is_busy(busy_home, tmp_path: Path):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    home, issuer = busy_home
    app = IsolatedOrgApp(tmp_path / "app", node_id="node-a",
                         registry_claim=make_registry_claim_port(home, issuer=issuer.url))
    try:
        for _ in range(2):
            with pytest.raises(DaemonRequestError) as caught:
                METHOD_REGISTRY.invoke(app, "org.create", {"name": "team", "spaceId": ORG})
            assert (caught.value.code, str(caught.value)) == ("unavailable", TEXT)
            assert caught.value.data == {"leg": "login-busy"}
            assert org_create_intent(app.mobe_home, f"group-{ORG}")["directorySpaceId"] == ORG
        assert app.space_ids() == set()
    finally:
        app.close()


@pytest.mark.parametrize("resumed", [False, True])
def test_the_creation_can_be_continued_later(busy_home, resumed: bool):
    home, issuer = busy_home
    port = make_registry_claim_port(home, issuer=issuer.url)
    plan = CreateClaimPlan(org=f"group-{ORG}", needs_claim=True, candidate_space_id=ORG, resumed_intent=resumed,
                           existing_space_id=None)
    with pytest.raises(CreateClaimFailed) as caught:
        execute_create_claim(port.claim_org, plan)
    assert caught.value.clear_intent is False
    assert (caught.value.error.code, caught.value.error.details) == ("unavailable", {"leg": "login-busy"})


def test_a_mailbox_step_says_the_service_is_busy(busy_home):
    home, issuer = busy_home
    with pytest.raises(Exception) as caught:
        mailbox_call(home, issuer)()
    logged: list[dict] = []
    error = mailbox_failure(lambda *_args, **fields: logged.append(fields), "invite", caught.value)
    assert (error.code, str(error)) == ("SERVICE_UNAVAILABLE", TEXT)
    assert error.details == {"phase": "token", "reason": "refused"}


def membership_request_error(home: Path, issuer: Issuer) -> DaemonRequestError:
    port = mailbox_port(home, issuer)
    requester = MailboxRequester(home, port, principal=lambda: ("", "", "", 0), derive_key=lambda: "",
                                 open_reply=lambda: {}, join=lambda _link: {})
    with pytest.raises(DaemonRequestError) as caught:
        requester._run("mailbox-post", lambda *, timeout: port.create_mailbox(ORG, timeout=timeout))
    return caught.value


def test_a_membership_request_says_the_service_is_busy(busy_home):
    error = membership_request_error(*busy_home)
    assert (error.code, str(error)) == ("SERVICE_UNAVAILABLE", TEXT)
    assert error.data == {"phase": "token", "reason": "refused"}


def test_the_organization_list_does_not_ask_for_a_sign_in(busy_home):
    home, issuer = busy_home
    with pytest.raises(Exception) as caught:
        registry_call(home, issuer)()
    assert str(org_registry._registry_failure(caught.value)) == (
        "organization registry failed (ORG_REGISTRY_UNAVAILABLE: login-busy)"
    )
    assert caught.value.diagnostics() == {"registryReason": "login-busy"}


def test_the_background_join_keeps_trying(busy_home):
    error = membership_request_error(*busy_home)
    lifecycle = SimpleNamespace(app=SimpleNamespace(stop_event=SimpleNamespace(is_set=lambda: False)))
    assert not org_registry.OrgRegistryLifecycle._join_fence(lifecycle, error)


@pytest.mark.parametrize("call", [registry_call, mailbox_call])
def test_the_background_poll_records_a_busy_service(busy_home, call):
    logged: list[dict] = []
    polls = PollHistory(lambda *_args, **fields: logged.append(fields), lambda: 0.0)
    polls.run("space", lambda _space: polls.query("registry", call(*busy_home)))
    assert [(entry["reason"], entry["step"], entry["reloginRequired"]) for entry in logged] == [
        ("login-busy", "token", False),
    ]
