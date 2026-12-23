# Decision record (d-main-agent-impl, 2026-12-20, #1518; t1rd rulings of the
# same day):
# - One idempotent step makes sure a home with a committed owner (the serving
#   account, active login and home binding agree) has exactly one main Agent.
#   It runs during startup, before the request surface serves ``agent.list``;
#   a failure is logged, startup continues, and the next ``agent.list``
#   retries once per failure.  A home that never failed never retries from a
#   read, so reads stay side-effect free.
# - The step creates through the registered ``agent.create`` authority with a
#   name and nothing else, so the main Agent is in exactly the state a
#   harness-less create produces, then marks it with the incarnation-fenced
#   mark-main command.
# - No adoption by name: the name is ``mobe``; when an Agent already holds it
#   the step uses ``mobe-2``, ``mobe-3``, … and leaves that Agent alone.  A
#   create that loses a race (``AGENT_EXISTS``) moves to the next name.
# - Between create and mark a durable claim (``main-agent-claim.json`` in the
#   state directory) names the Agent being created, when, and a pre-chosen
#   ``entityToken`` written with the new row in the same create transaction.
#   After a crash the next run marks the claimed Agent only when it was created
#   at or after the claim and carries that exact ``entityToken``, so a user's
#   Agent with the same name is never adopted even after a failed create.
#   Old-format claims without ``entityToken`` are ignored and never adopt.
# - When a create stops after storing ``agent-home-effect:create:<name>`` and
#   before committing the row, retry reuses the existing valid claim's
#   ``entityToken`` without advancing ``atMs`` so the home-create replay
#   converges on the same incarnation.  Unclaimed pending home-create
#   reservations whose token does not match a valid claim are skipped rather
#   than materialized into a stray unmarked Agent.
# - Public ``agent.create`` shares the per-application ``_main_agent_lock``
#   with ``_ensure_main_agent`` and durably invalidates any matching claim
#   before creating, so a user's Agent created over an interrupted main-Agent
#   reservation is never marked as main even across a crash or concurrent race.
# - Login promotion restarts the application, so the startup step also covers
#   a fresh login and an upgraded home.  Serving ``auth.relogin`` confirms the
#   same committed identity and cannot change the owner, so it needs no step.
# - The internal user agent (``mobe-user``) is untouched: its hidden creation
#   stays retired (cdaa691f4c4).
# - A home without a committed owner (no login, or an operator override such
#   as ``MOBE_USER_ID``/``MOBE_OWNER``, which no product launch path sets)
#   gets no main Agent; the step logs ``agent.main.skipped`` with the reason.
"""The device's main Agent: idempotent creation and lazy retry."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from mobe.kernel import (
    DaemonRequestError,
    atomic_json_write,
    fsync_directory,
    ipc_errors,
)

from .reset import _AgentResetMixin

MAIN_AGENT_NAME = "mobe"
CLAIM_FILE = "main-agent-claim.json"
_NAME_ATTEMPTS = 100
_LOCK = threading.Lock()

__all__ = ["CLAIM_FILE", "MAIN_AGENT_NAME", "_MainAgentMixin"]


def candidate_names():
    yield MAIN_AGENT_NAME
    for suffix in range(2, _NAME_ATTEMPTS + 1):
        yield f"{MAIN_AGENT_NAME}-{suffix}"


class _MainAgentMixin(_AgentResetMixin):
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _main_agent_lock(self) -> threading.RLock:
        with _LOCK:
            lock = getattr(self, "_main_agent_op_lock", None)
            if lock is None:
                lock = threading.RLock()
                self._main_agent_op_lock = lock
            return lock

    def _main_agent_claim_path(self) -> Path:
        return Path(self.state_dir) / CLAIM_FILE

    def _read_main_agent_claim(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self._main_agent_claim_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            isinstance(value, dict)
            and isinstance(value.get("actor"), str)
            and value["actor"]
            and type(value.get("atMs")) is int
            and isinstance(value.get("entityToken"), str)
            and bool(value["entityToken"])
        ):
            return value
        return None

    def _write_main_agent_claim(self, actor: str, entity_token: str) -> None:
        path = self._main_agent_claim_path()
        atomic_json_write(
            path,
            {
                "actor": actor,
                "atMs": int(self._agent_registry.now_ms()),
                "entityToken": entity_token,
            },
        )
        fsync_directory(path.parent)

    def _clear_main_agent_claim(self) -> None:
        path = self._main_agent_claim_path()
        try:
            path.unlink()
        except FileNotFoundError:
            return
        fsync_directory(path.parent)

    def _invalidate_main_agent_claim_for(self, actor: str) -> None:
        claim = self._read_main_agent_claim()
        if claim is not None and claim["actor"] == actor:
            self._clear_main_agent_claim()

    def _claimed_main_candidate(self) -> Any | None:
        claim = self._read_main_agent_claim()
        if claim is None or self.agents.find_destroy_plan(claim["actor"]) is not None:
            return None
        agent = self.agents.current(claim["actor"])
        if (
            agent is None
            or agent.created_at_ms < claim["atMs"]
            or agent.entity_token != claim["entityToken"]
        ):
            return None
        return agent

    def _ensure_main_agent(self) -> Any | None:
        """Return the main Agent, creating it on a home with a committed owner."""

        if self._bound_inbox_uid() is None:
            self._log(
                "info", "agents", "agent.main.skipped", reason="no-committed-owner",
                detail="the serving account, active login and home binding do not agree "
                "(for example MOBE_USER_ID or MOBE_OWNER overrides the login)",
            )
            return None
        with self._main_agent_lock():
            existing = self._agent_registry.main_agent()
            if existing is not None:
                self._clear_main_agent_claim()
                return self.agents.require(existing.actor)
            claimed = self._claimed_main_candidate()
            if claimed is not None:
                return self._mark_main_agent(claimed)
            claim = self._read_main_agent_claim()
            for name in candidate_names():
                if self.agents.current(name) is not None or self.agents.find_destroy_plan(name) is not None:
                    continue
                pending_token = self._agent_registry.pending_create_entity_token(name)
                if claim is not None and claim["actor"] == name:
                    entity_token = claim["entityToken"]
                    if pending_token is not None and pending_token != entity_token:
                        continue
                else:
                    if pending_token is not None:
                        continue
                    entity_token = uuid.uuid4().hex
                    self._write_main_agent_claim(name, entity_token)
                try:
                    self.agent_request(
                        "agent.create", {"name": name}, entity_token=entity_token
                    )
                except DaemonRequestError as error:
                    if error.code == ipc_errors.AGENT_EXISTS:
                        continue
                    raise
                created = self.agents.require(name)
                if created.entity_token != entity_token:
                    continue
                return self._mark_main_agent(
                    created, expected_entity_token=entity_token
                )
            raise DaemonRequestError(
                ipc_errors.AGENT_EXISTS, "every main Agent name candidate is taken"
            )

    def _mark_main_agent(
        self, agent: Any, *, expected_entity_token: str | None = None
    ) -> Any:
        token = (
            agent.entity_token
            if expected_entity_token is None
            else expected_entity_token
        )
        marked = self.agents.mark_main(agent.actor, expected_entity_token=token)
        self._clear_main_agent_claim()
        self._log("info", "agents", "agent.main.created", actor=marked.uri, agent=marked.actor)
        return marked

    def _startup_ensure_main_agent(self) -> None:
        """The startup step: never fatal; a failure arms one retry on the next list."""

        try:
            self._ensure_main_agent()
            self._main_agent_retry = False
        except Exception as error:  # noqa: BLE001 - startup stays available
            self._main_agent_retry = True
            self._log(
                "warn", "agents", "agent.main.ensure_failed",
                exceptionClass=type(error).__name__, detail=str(error),
            )

    def _retry_main_agent_if_pending(self) -> None:
        if getattr(self, "_main_agent_retry", False):
            self._startup_ensure_main_agent()
