"""No local caller becomes the user agent's session, or pulls or sends as it through one.

No request binds an interactive session to an actor by registration any more
(S9-A, 2026-12-08: ``session.register`` and ``session.register_guarded`` were
deleted with their refusal tests).  A fenced pull or send as the user agent
therefore has no session to present.  The internal start funnel goes through
the name gate and answers INVALID_ARGUMENT (S9 layer C/E, 2026-12-09:
``lifecycle.start`` is deleted from the wire, so the case drives the funnel); the worker relay serves only a managed
worker's own session, which the user agent never has.

Unfenced claims are outside this file: the sender-authentication rollout
switch decides them for every agent alike; the enforce-mode test pins that
the switch refuses the user agent too.

Decision (S9-A, 2026-12-08): the fenced-call case no longer first attempts a
registration (it was refused on the older daemon too, so nothing was ever
written) and no longer probes ``session.refresh``/``session.heartbeat``,
which are deleted; the fenced message calls keep their answers.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, local_user_agent
from tests.support.user_cell.retained import install_retained_user_agent
from mobe.kernel import WorkerBinding, agent_uri_actor, ipc_errors
from tests.identity.agents.registry.entity.support import (
    NODE,
    OWNER,
    _close_test_applications as _close_test_applications,
    application,
)

CODE = "USER_AGENT_IMMUTABLE"


def _ensured(tmp_path: Path):  # type: ignore[no-untyped-def]
    app = application(tmp_path)
    install_retained_user_agent(app)
    agent = local_user_agent(app.agents.list(), OWNER)
    assert agent is not None
    return app, agent


def _spellings(agent) -> dict[str, str]:  # type: ignore[no-untyped-def]
    actor_id = agent_uri_actor(agent.uri)
    assert actor_id is not None and actor_id.startswith("a.")
    return {
        "name": USER_AGENT_NAME,
        "name-uri": f"agent:{OWNER}:{NODE}:{USER_AGENT_NAME}",
        "id-uri": agent.uri,
        "id": actor_id,
    }


def _code(app, method: str, params: dict[str, object], origin: str | None = "ipc") -> str | None:  # type: ignore[no-untyped-def]
    try:
        app.handle(method, params, _trusted_message_origin=origin)
    except DaemonRequestError as error:
        return error.code
    return None



def test_fenced_session_calls_as_the_user_agent_have_no_session(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)
    app.handle("agent.create", {"name": "plain"})
    plain = app.agents.get("plain").uri
    fence = {"actor": agent.uri, "sessionRef": "ua-session"}
    attempts = {
        "message.pending.list": {**fence, "fetched": True},
        "message.send": {"from": agent.uri, "sessionRef": "ua-session", "to": [plain],
                         "summary": "hi", "message": "hi", "idempotencyKey": "ua-send"},
    }

    answers = {method: _code(app, method, params) for method, params in attempts.items()}

    assert None not in answers.values(), answers
    assert set(answers.values()) <= {
        ipc_errors.STALE_SESSION, ipc_errors.SESSION_SUPERSEDED, CODE,
    }, answers


def test_enforced_sender_authentication_refuses_an_unfenced_user_agent_claim(
    tmp_path: Path,
) -> None:
    app, agent = _ensured(tmp_path)
    app._sender_auth_enforced = True

    for method, params in (
        ("message.pending.list", {"actor": agent.uri}),
        ("message.send", {"from": agent.uri, "to": [f"agent:{OWNER}:{NODE}:plain"],
                          "summary": "hi", "message": "hi", "idempotencyKey": "ua-send"}),
    ):
        assert _code(app, method, params) == ipc_errors.SENDER_NOT_AUTHENTICATED, method


def _funnel_code(app, params: dict[str, object]) -> str | None:  # type: ignore[no-untyped-def]
    try:
        app._ipc_lifecycle_start("lifecycle.start", params)  # noqa: SLF001
    except DaemonRequestError as error:
        return error.code
    return None


def test_a_funnel_start_of_the_user_agent_is_refused_by_the_name_gate(
    tmp_path: Path,
) -> None:
    app, agent = _ensured(tmp_path)

    answers = {
        form: _funnel_code(app, {"name": actor, "provider": "codex"})
        for form, actor in _spellings(agent).items()
    }

    assert answers == dict.fromkeys(_spellings(agent), ipc_errors.INVALID_ARGUMENT)
    assert app.desired_state.load().harnesses == ()


def test_the_worker_relay_has_no_worker_session_for_the_user_agent(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)
    binding = WorkerBinding(agent.uri, "ua-session", app.epoch)

    for method in ("message.pending.list", "message.send"):
        request = {"version": 1, "id": "r-1", "method": method, "params": {}}
        assert _code(app, "worker.channel.request", binding.envelope(request)) == (
            ipc_errors.STALE_SESSION
        ), method
