from __future__ import annotations

from mobe.core.runtime.agent.home.provisioner import AgentHomeError
from mobe.core.runtime.agent.home.effects import CleanupHome
from mobe.core.runtime.agent.home.provisioner import HomePayloadFile
from mobe.core.runtime.agent.home.provisioner import HomeProvisioningAttempt
from mobe.core.runtime.agent.home.provisioner import HomeReceipt
from collections.abc import Iterable, Iterator
from pathlib import Path
from mobe.core.runtime.agent.home.provisioner import WorkspaceSummary
from contextlib import contextmanager, nullcontext
import json
from dataclasses import replace
from functools import cached_property

from ._base import (
    Agent,
    AgentDestroySettlementUnknown,
    AgentEntityConflict,
    AgentError,
    AgentHomeReservation,
    DestroyPlan,
    RETIRED_SESSION_REF_RETENTION_MS,
    _LOG,
)
from .naming.id_form import stamp_agent_id


class _RegistryHomeDestroyMixin:
    def save_destroy_plan(self, plan: DestroyPlan, session_refs: tuple[str, ...]) -> tuple[tuple[DestroyPlan, Agent], ...]:
        with self._lock:
            with self._home_transaction():
                self.retire_session_refs(
                    plan.name, plan.entity_token, session_refs, reason="agent-destroyed",
                    destroy_attempt=f"plan:{plan.agent_id}", _plan=plan,
                )
                plans = self.list_destroy_plans()
                previous = self._retired_session_refs
                self._refresh_retired_session_refs_locked()
                retired, self._retired_session_refs = self._retired_session_refs, previous
            self._retired_session_refs = retired
        return plans

    def list_destroy_plans(self) -> tuple[tuple[DestroyPlan, Agent], ...]:
        with self._lock:
            plans = []
            for row in self._db.execute("SELECT * FROM agent_destroy_plans ORDER BY name"):
                try:
                    plans.append(self._destroy_plan_pair(row))
                except (AgentError, TypeError, ValueError):
                    if row["agent_id"] not in self._logged_invalid_destroy_plans:
                        self._logged_invalid_destroy_plans.add(row["agent_id"])
                        _LOG.warning("Ignoring invalid destroy plan for Agent %r", row["name"])
            return tuple(plans)

    @cached_property
    def _logged_invalid_destroy_plans(self) -> set[str]:
        return set()

    def _destroy_plan_pair(self, row) -> tuple[DestroyPlan, Agent]:
        ids = json.loads(row["registration_ids"])
        if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
            raise ValueError("invalid destroy plan registration ids")
        plan = DestroyPlan(row["agent_id"], row["entity_token"], row["name"], tuple(ids), row["step"], row["last_error"])
        agent = self.get(plan.name)
        if agent is None:
            record = self._db.execute(
                "SELECT payload FROM lifecycle_resources WHERE resource_key = ? AND NOT active",
                (f"agent-record:{plan.name}",),
            ).fetchone()
            if record is not None:
                agent = Agent.from_json(json.loads(record["payload"]), "destroy plan")
        if agent is None or agent.is_main or (
            agent.actor, agent.entity_token, agent._agent_id_or_none(), agent.owner, agent.machine,
        ) != (plan.name, plan.entity_token, plan.agent_id, self.owner, self.machine):
            raise AgentDestroySettlementUnknown(f"Agent {plan.name!r} has no matching destroy identity")
        return plan, agent

    def replace_destroy_plan(self, plan: DestroyPlan, step: str | None, last_error: str | None) -> None:
        values = (plan.agent_id, plan.entity_token, plan.name, json.dumps(plan.registration_ids), plan.step, plan.last_error)
        where = " WHERE agent_id=? AND entity_token=? AND name=? AND registration_ids=? AND step=? AND last_error IS ?"
        with self._lock, self._db:
            if step is None:
                updated = self._db.execute("DELETE FROM agent_destroy_plans" + where, values)
            else:
                updated = self._db.execute("UPDATE agent_destroy_plans SET step=?, last_error=?" + where, (step, last_error, *values))
            if not updated.rowcount:
                raise AgentEntityConflict(f"destroy plan for {plan.name!r} changed")

    def retire_session_refs(
        self,
        actor: str,
        entity_token: str,
        session_refs: Iterable[str],
        *,
        reason: str,
        destroy_attempt: str,
        keep: str | None = None,
        _plan: DestroyPlan | None = None,
    ) -> int:
        """Fence the exact incarnation's remembered and currently known refs.

        ``keep`` is the one ref that stays valid: it is left out, and an
        earlier retirement of it with this same ``reason`` is released in the
        same transaction, so a ref retired by a destroy is never released.
        """

        if not actor or not entity_token or not reason or not destroy_attempt:
            raise AgentError("retired session identity and reason must not be empty")
        name = self.actor_key(actor)
        refs = set(session_refs)
        if any(not item for item in refs):
            raise AgentError("retired session refs must not be empty")
        retired_at_ms = int(self._clock())
        cutoff = retired_at_ms - RETIRED_SESSION_REF_RETENTION_MS
        with self._lock, (self._db if _plan is None else nullcontext()):
            row = self._db.execute(
                "SELECT * FROM agents WHERE actor = ?", (name,)
            ).fetchone()
            if row is None or str(row["entity_token"]) != entity_token:
                raise AgentEntityConflict(
                    f"agent {actor!r} changed while its sessions were retired"
                )
            if _plan is not None:
                agent = self._row_agent(row)
                if (agent.actor, agent.owner, agent.machine, agent._agent_id_or_none()) != (
                    _plan.name, self.owner, self.machine, _plan.agent_id,
                ) or agent.is_main:
                    raise AgentEntityConflict(f"Agent {actor!r} cannot be planned for deletion")
                if any(plan.name == name or plan.agent_id == _plan.agent_id for plan, _ in self.list_destroy_plans()):
                    raise AgentEntityConflict(f"Agent {actor!r} already has a destroy plan")
                self._db.execute("DELETE FROM agent_destroy_plans WHERE name=? OR agent_id=?", (name, _plan.agent_id))
                self._db.execute(
                    "INSERT INTO agent_destroy_plans VALUES (?, ?, ?, ?, ?, ?)",
                    (_plan.agent_id, entity_token, name, json.dumps(_plan.registration_ids), _plan.step, _plan.last_error),
                )
            refs.update(
                str(item["session_ref"])
                for item in self._db.execute(
                    "SELECT session_ref FROM agent_session_ref_history "
                    "WHERE actor = ? AND entity_token = ?",
                    (name, entity_token),
                )
            )
            released = 0
            if keep is not None:
                refs.discard(keep)
                released = self._db.execute(
                    "DELETE FROM retired_session_refs "
                    "WHERE actor = ? AND session_ref = ? AND reason = ?",
                    (str(row["uri"]), keep, reason),
                ).rowcount
                if released:
                    self._refresh_retired_session_refs_locked()
            if not refs:
                return released
            self._db.execute(
                "DELETE FROM retired_session_refs WHERE retired_at_ms < ?", (cutoff,)
            )
            before = self._db.total_changes
            self._db.executemany(
                "INSERT INTO retired_session_refs"
                "(actor, entity_token, session_ref, retired_at_ms, reason, destroy_attempt) "
                "VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(actor, session_ref) DO NOTHING",
                (
                    (
                        str(row["uri"]), entity_token, item, retired_at_ms,
                        reason, destroy_attempt,
                    )
                    for item in sorted(refs)
                ),
            )
            changed = self._db.total_changes - before
            stamp_agent_id(self._db, "retired_session_refs", entity_token)
            if _plan is None:
                self._refresh_retired_session_refs_locked()
            return changed + released

    def rollback_retired_session_refs(self, destroy_attempt: str) -> tuple[str, ...]:
        """Release what *destroy_attempt* retired; returns the URIs of the Agents affected."""

        if not destroy_attempt:
            raise AgentError("destroy attempt must not be empty")
        with self._lock, self._db:
            affected = tuple(
                str(row["actor"])
                for row in self._db.execute(
                    "SELECT DISTINCT actor FROM retired_session_refs "
                    "WHERE destroy_attempt = ? ORDER BY actor",
                    (destroy_attempt,),
                )
            )
            self._db.execute(
                "DELETE FROM retired_session_refs WHERE destroy_attempt = ?",
                (destroy_attempt,),
            )
            self._refresh_retired_session_refs_locked()
        return affected

    def prepare_destroy_record(
        self, actor: str, expected_entity_token: str | None = None,
        *, allow_home_leftovers: bool = False, cleanup_reason: str | None = None,
    ) -> tuple[bool, AgentHomeReservation | None]:
        """Delete one record and claim its home cleanup."""
        name = self.local_actor(actor)
        if name is None:
            return False, None
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            previous = self._db.execute(
                "SELECT * FROM agents WHERE actor = ?", (name,)
            ).fetchone()
            if previous is None:
                return False, None
            prior_agent = self._row_agent(previous)
            if (
                expected_entity_token is not None
                and prior_agent.entity_token != expected_entity_token
            ):
                raise AgentEntityConflict(
                    f"agent {actor!r} changed since destroy was requested"
                )
            self._db.execute("DELETE FROM agents WHERE actor = ?", (name,))
            self._record_cleanup_locked(prior_agent, cleanup_reason)
            revoked = self._revoke_home_locked(prior_agent, allow_leftovers=allow_home_leftovers)
            self._record_external_resource_locked(
                f"agent-record:{name}", False, prior_agent.to_json()
            )
        with self._lock:
            self._restore_dispositions.pop(name, None)
            self._agent_blocks.pop(name, None)
        if revoked is None:
            return True, None
        return True, AgentHomeReservation(
            "destroy", prior_agent, CleanupHome(revoked), changed=True
        )
    def prepare_destroy_settlement(
        self, actor: str, expected_entity_token: str
    ) -> tuple[str | None, AgentHomeReservation | None]:
        """Settle one exact destroy from live identity or durable revoke facts.

        ``None`` disposition means CleanupHome still owns settlement.  A bare
        missing Agent is never success: replay requires the inactive
        ``agent-record`` for the expected incarnation and, when a home existed,
        its exact revoked/cleaned receipt.
        """

        planned = any(plan.entity_token == expected_entity_token for plan, _ in self.list_destroy_plans())
        current = self.get(actor)
        if current is not None:
            if current.entity_token != expected_entity_token:
                return "stale-incarnation", None
            changed, reservation = self.prepare_destroy_record(
                actor, expected_entity_token, allow_home_leftovers=planned,
                cleanup_reason="destroyed" if planned else "landing-rolled-back",
            )
            assert changed
            if planned:
                return self.prepare_destroy_settlement(actor, expected_entity_token)
            return ("destroyed", None) if reservation is None else (None, reservation)

        name = self.local_actor(actor)
        if name is None:
            raise AgentDestroySettlementUnknown(
                f"no local Agent settlement identity for {actor!r}"
            )
        claim_key = f"agent-home-effect:create:{name}"
        with self._lock:
            record = self._db.execute(
                "SELECT active,payload FROM lifecycle_resources "
                "WHERE resource_key=?",
                (f"agent-record:{name}",),
            ).fetchone()
            home = self._db.execute(
                "SELECT active,payload FROM lifecycle_resources "
                "WHERE resource_key=?",
                (f"agent-home:{name}",),
            ).fetchone()
            claim = self._db.execute(
                "SELECT payload FROM lifecycle_resources WHERE resource_key=?",
                (claim_key,),
            ).fetchone()
        if record is None or bool(record["active"]):
            raise AgentDestroySettlementUnknown(
                f"no durable destroy settlement for {name!r}"
            )
        try:
            prior_agent = Agent.from_json(
                json.loads(str(record["payload"])), "destroy settlement"
            )
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError(
                "invalid-registry-receipt", name, "destroy-settlement"
            ) from error
        if prior_agent.entity_token != expected_entity_token:
            return "stale-incarnation", None
        if home is None:
            return "already-cleaned", None
        if bool(home["active"]) and not planned:
            raise AgentDestroySettlementUnknown(
                f"Agent {name!r} has an active home without a live identity"
            )
        try:
            receipt = HomeReceipt.from_json(json.loads(str(home["payload"])))
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError(
                "invalid-registry-receipt", name, "destroy-settlement"
            ) from error
        if planned and (receipt.entity_token != expected_entity_token or receipt.actor != name):
            return "leftover", None
        if receipt.entity_token != expected_entity_token:
            raise AgentHomeError("cleanup-fenced", name, "destroy-settlement")
        if bool(home["active"]):
            raise AgentDestroySettlementUnknown(f"Agent {name!r} still has an active home")
        if receipt.status == "cleaned":
            return "already-cleaned", None
        if receipt.status != "revoked":
            raise AgentDestroySettlementUnknown(
                f"Agent {name!r} home is not revoked or cleaned"
            )
        claim_payload = None if claim is None else str(claim["payload"])
        if claim_payload is not None:
            payload = json.loads(claim_payload)
            if planned and not isinstance(payload, dict):
                raise AgentHomeError("invalid-registry-receipt", name, "destroy-settlement")
            if (
                not isinstance(payload, dict)
                or Agent.from_json(payload.get("agent"), "failed create claim").entity_token
                != expected_entity_token
                or HomeReceipt.from_json(payload.get("replacement")).resource_token
                != receipt.resource_token
            ):
                if planned:
                    return "leftover", None
                raise AgentDestroySettlementUnknown(
                    f"Agent {name!r} create claim does not own home cleanup"
                )
        return None, AgentHomeReservation(
            "settle-destroy", prior_agent, CleanupHome(receipt),
            claim_key if claim_payload is not None else None,
            claim_payload,
            changed=True,
        )
    def prepare_cleanup_revoked_home(
        self, actor: str
    ) -> AgentHomeReservation | None:
        if self._home is None:
            return None
        name = self.local_actor(actor)
        if name is None:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{name}",),
            ).fetchone()
            incumbent = self._db.execute(
                "SELECT 1 FROM agents WHERE actor = ?", (name,)
            ).fetchone()
        if row is None or bool(row["active"]) or incumbent is not None:
            return None
        try:
            receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError(
                "invalid-registry-receipt", name, "cleanup-registry"
            ) from error
        if receipt.actor != name:
            raise AgentHomeError("receipt-mismatch", name, "cleanup-registry")
        if receipt.status != "revoked":
            return None
        return AgentHomeReservation(
            "cleanup-home", None, CleanupHome(receipt), changed=True
        )
    def commit_cleanup_home(
        self, reservation: AgentHomeReservation, cleaned: HomeReceipt
    ) -> None:
        plan = reservation.plan
        if not isinstance(plan, CleanupHome):
            raise TypeError("not an Agent cleanup reservation")
        prior = plan.receipt
        if (
            cleaned.actor != prior.actor or cleaned.status != "cleaned"
            or cleaned.entity_token != prior.entity_token
            or cleaned.path != prior.path or cleaned.owner_uid != prior.owner_uid
        ):
            raise AgentHomeError("cleanup-fenced", prior.actor, "cleanup-completion")
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{prior.actor}",),
            ).fetchone()
            incumbent = self._db.execute(
                "SELECT 1 FROM agents WHERE actor = ?", (prior.actor,)
            ).fetchone()
            if row is None or bool(row["active"]) or incumbent is not None:
                raise AgentHomeError("cleanup-fenced", prior.actor, "cleanup-commit")
            current = HomeReceipt.from_json(json.loads(str(row["payload"])))
            if current != prior:
                raise AgentHomeError("cleanup-fenced", prior.actor, "cleanup-commit")
            if reservation.claim_key is not None:
                claim = self._db.execute(
                    "SELECT payload FROM lifecycle_resources WHERE resource_key=?",
                    (reservation.claim_key,),
                ).fetchone()
                if (
                    claim is None
                    or str(claim["payload"]) != reservation.claim_payload
                ):
                    raise AgentHomeError(
                        "cleanup-fenced", prior.actor, "cleanup-commit"
                    )
            self._record_home_resource_locked(cleaned, False)
            if reservation.claim_key is not None:
                self._db.execute(
                    "DELETE FROM lifecycle_resources WHERE resource_key=?",
                    (reservation.claim_key,),
                )
    def ensure_home(self, actor: str, *, expected_entity_token: str | None = None) -> HomeReceipt:
        """Provision or validate the current entity's home in two phases.

        A ready home also carries its empty per-agent secret store, so the
        reported readiness and the credential commands agree.  The store is
        materialised while the lifecycle row is still an inactive claim, so a
        failure compensates a home the rollback branch below can downgrade
        instead of leaving an active ready receipt pointing at a removed
        tree.  A ``cleaned`` row is retryable, the same way the create path
        treats it, so the repair path can rebuild after such a rollback.
        """

        agent = self.require(actor)
        if expected_entity_token is not None and agent.entity_token != expected_entity_token:
            raise AgentEntityConflict(f"agent {actor!r} changed before home preparation")
        if self._home is None:
            raise AgentHomeError("not-configured", agent.actor, "provision")
        with self._lock:
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{agent.actor}",),
            ).fetchone()
        if row is not None:
            try:
                receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
            except (ValueError, json.JSONDecodeError) as error:
                raise AgentHomeError(
                    "invalid-registry-receipt", agent.actor, "ensure"
                ) from error
            if bool(row["active"]) and receipt.status == "ready":
                if receipt.actor != agent.actor or receipt.entity_token != agent.entity_token:
                    raise AgentHomeError("receipt-mismatch", agent.actor, "ensure")
                self._home.validate(receipt)
                self._home.ensure_secret_store(receipt)
                return receipt
            if bool(row["active"]) or receipt.status != "cleaned":
                raise AgentHomeError("operation-pending", agent.actor, "ensure")
            with self._lock, self._db:
                released = self._db.execute(
                    "DELETE FROM lifecycle_resources WHERE resource_key = ? "
                    "AND active = 0 AND payload = ?",
                    (f"agent-home:{agent.actor}", str(row["payload"])),
                )
            if released.rowcount != 1:
                raise AgentHomeError("operation-pending", agent.actor, "ensure")

        claim = self._home.claim_receipt(
            actor=agent.actor, entity_token=agent.entity_token
        )
        with self._lock, self._db:
            current = self.require(agent.actor)
            if current.entity_token != agent.entity_token:
                raise AgentHomeError("create-fenced", agent.actor, "ensure-claim")
            row = self._db.execute(
                "SELECT 1 FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{agent.actor}",),
            ).fetchone()
            if row is not None:
                raise AgentHomeError("operation-pending", agent.actor, "ensure-claim")
            self._record_home_resource_locked(claim, False)
        attempt: HomeProvisioningAttempt | None = None
        try:
            attempt = self._home.provision_claimed(claim)
            self._home.ensure_secret_store(claim)
            with self._lock, self._db:
                current = self.require(agent.actor)
                row = self._db.execute(
                    "SELECT active, payload FROM lifecycle_resources "
                    "WHERE resource_key = ?",
                    (f"agent-home:{agent.actor}",),
                ).fetchone()
                if current.entity_token != agent.entity_token or row is None or bool(row["active"]):
                    raise AgentHomeError("create-fenced", agent.actor, "ensure-commit")
                stored = HomeReceipt.from_json(json.loads(str(row["payload"])))
                if stored != claim:
                    raise AgentHomeError("create-fenced", agent.actor, "ensure-commit")
                self._record_home_resource_locked(claim, True)
            return claim
        except BaseException:
            removed = False
            if attempt is not None:
                removed = self._home.compensate(attempt)
                if not removed:
                    _LOG.warning(
                        "agent-home compensation left a residue: actor=%s "
                        "resource_token=%s phase=ensure; it surfaces as "
                        "unowned-residue on the next create until cleaned",
                        attempt.receipt.actor,
                        attempt.receipt.resource_token,
                    )
            with self._lock, self._db:
                row = self._db.execute(
                    "SELECT active, payload FROM lifecycle_resources "
                    "WHERE resource_key = ?",
                    (f"agent-home:{agent.actor}",),
                ).fetchone()
                if row is not None and not bool(row["active"]):
                    try:
                        stored = HomeReceipt.from_json(json.loads(str(row["payload"])))
                    except (ValueError, json.JSONDecodeError):
                        stored = None
                    if stored == claim:
                        self._record_home_resource_locked(
                            replace(claim, status="cleaned" if removed else "revoked"),
                            False,
                        )
            raise
    def home_receipt(
        self,
        actor: str,
        *,
        require_ready: bool = True,
        validate_mirror: bool = True,
        expected_entity_token: str | None = None,
    ) -> HomeReceipt:
        """Read home authority from SQLite, optionally validating its mirror."""

        agent = self.require(actor)
        if expected_entity_token is not None and agent.entity_token != expected_entity_token:
            raise AgentEntityConflict(f"agent {actor!r} changed before home access")
        with self._lock:
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{agent.actor}",),
            ).fetchone()
        if row is None:
            raise AgentHomeError("not-provisioned", agent.actor, "read-registry")
        try:
            receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError("invalid-registry-receipt", agent.actor, "read-registry") from error
        if receipt.entity_token != agent.entity_token:
            raise AgentHomeError("receipt-mismatch", agent.actor, "read-registry")
        if require_ready and (not bool(row["active"]) or receipt.status != "ready"):
            raise AgentHomeError("revoked", agent.actor, "read-registry")
        if require_ready and validate_mirror:
            if self._home is None:
                # Not ``assert``: this is control flow (a registry opened
                # without a provisioner can still hold home rows), and an
                # assert vanishes under ``python -O`` — the typed error keeps
                # the fence loud in every build.
                raise AgentHomeError("not-configured", agent.actor, "validate")
            self._home.validate(receipt)
        return receipt
    def confirm_home_authority(self, receipt: HomeReceipt) -> None:
        """Fence publication against entity or resource-token replacement."""

        current = self.home_receipt(
            receipt.actor, require_ready=True, validate_mirror=False
        )
        if (
            current.entity_token != receipt.entity_token
            or current.resource_token != receipt.resource_token
            or current.path != receipt.path
        ):
            raise AgentHomeError(
                "receipt-mismatch", receipt.actor, "confirm-home-authority"
            )
    def destroy_landing_home(self, actor: str, *, expected_entity_token: str) -> bool:
        """Settle only the captured incarnation, including an already-revoked home."""
        with self._lock:
            disposition, reservation = self.prepare_destroy_settlement(actor, expected_entity_token)
            if disposition == "stale-incarnation":
                raise AgentEntityConflict(f"agent {actor!r} changed before landing rollback")
            if reservation is not None:
                receipt = reservation.plan.receipt
                cleaned = self.home_provisioner.cleanup(receipt, expected_token=receipt.resource_token)
                self.commit_cleanup_home(reservation, cleaned)
            return True
    def materialise_landing_home(
        self, actor: str, staged_root: str, *, expected_entity_token: str,
        expected_files: tuple[HomePayloadFile, ...],
    ) -> str:
        """Standalone registry path; daemon callers use its existing FS owner."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            receipt = self.home_receipt(actor, expected_entity_token=expected_entity_token)
            home = self.home_provisioner.materialise_payload(receipt, Path(staged_root), expected_files)
            self.confirm_home_authority(receipt)
            return str(home)
    def confirm_landing_home(self, actor: str, *, expected_entity_token: str) -> str:
        with self._lock:
            receipt = self.home_receipt(
                actor, expected_entity_token=expected_entity_token, validate_mirror=False,
            )
            return receipt.path
    def workspace_path(self, actor: str) -> Path:
        """Return the private default workspace path without creating it."""

        if self._home is None:
            raise AgentHomeError("not-configured", actor, "workspace")
        name = self.native_actor(actor)
        return self._home.agents_root / name / "workspace"
    def ensure_workspace(self, actor: str) -> Path:
        """Create the current incarnation's workspace under its home receipt."""

        if self._home is None:
            raise AgentHomeError("not-configured", actor, "workspace")
        receipt = self.home_receipt(actor)
        return self._home.ensure_workspace(receipt)
    def workspace_summary(self, actor: str) -> WorkspaceSummary:
        """Inventory the current incarnation's workspace without following links."""

        if self._home is None:
            raise AgentHomeError("not-configured", actor, "workspace-summary")
        receipt = self.home_receipt(actor)
        return self._home.workspace_summary(receipt)
    def cleanup_home(self, actor: str, *, expected_token: str) -> HomeReceipt:
        """Clean a destroyed/revoked home only under its durable token fence."""

        if self._home is None:
            raise AgentHomeError("not-configured", actor, "cleanup")
        name = self.local_actor(actor)
        if name is None:
            raise AgentHomeError("cleanup-fenced", actor, "cleanup-registry")
        # Phase 1 is a read-only durable claim check.  Filesystem traversal is
        # deliberately outside both the registry lock and SQLite transaction;
        # phase 2 below revalidates the exact token and absent incarnation
        # before publishing the cleaned receipt.
        with self._lock:
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{name}",),
            ).fetchone()
            incumbent = self._db.execute(
                "SELECT 1 FROM agents WHERE actor = ?", (name,)
            ).fetchone()
            if row is None or bool(row["active"]) or incumbent is not None:
                raise AgentHomeError("cleanup-fenced", name, "cleanup-registry")
            try:
                receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
            except (ValueError, json.JSONDecodeError) as error:
                raise AgentHomeError("invalid-registry-receipt", name, "cleanup-registry") from error
            if receipt.actor != name:
                raise AgentHomeError("receipt-mismatch", name, "cleanup-registry")
        cleaned = self._home.cleanup(receipt, expected_token=expected_token)
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{name}",),
            ).fetchone()
            incumbent = self._db.execute(
                "SELECT 1 FROM agents WHERE actor = ?", (name,)
            ).fetchone()
            if row is None or bool(row["active"]) or incumbent is not None:
                raise AgentHomeError("cleanup-fenced", name, "cleanup-commit")
            try:
                current = HomeReceipt.from_json(json.loads(str(row["payload"])))
            except (ValueError, json.JSONDecodeError) as error:
                raise AgentHomeError(
                    "invalid-registry-receipt", name, "cleanup-commit"
                ) from error
            if current != receipt or current.resource_token != expected_token:
                raise AgentHomeError("cleanup-fenced", name, "cleanup-commit")
            self._record_home_resource_locked(cleaned, False)
            return cleaned
    def cleanup_revoked_home(self, actor: str) -> HomeReceipt | None:
        """Resume destroy cleanup only when a durable revoked receipt exists.

        This is the crash-convergence entry point used by both a subsequent
        create and a repeated destroy.  Merely knowing the actor name never
        authorizes deletion: a missing, active, cleaned, malformed, or
        still-owned lifecycle row is either a no-op or a loud refusal.
        """

        if self._home is None:
            return None
        name = self.local_actor(actor)
        if name is None:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT active, payload FROM lifecycle_resources WHERE resource_key = ?",
                (f"agent-home:{name}",),
            ).fetchone()
            if row is None or bool(row["active"]):
                return None
            try:
                receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
            except (ValueError, json.JSONDecodeError) as error:
                raise AgentHomeError(
                    "invalid-registry-receipt", name, "cleanup-registry"
                ) from error
            if receipt.actor != name:
                raise AgentHomeError("receipt-mismatch", name, "cleanup-registry")
            if receipt.status != "revoked":
                return None
        return self.cleanup_home(name, expected_token=receipt.resource_token)
    @contextmanager
    def _home_transaction(self) -> Iterator[list[HomeProvisioningAttempt]]:
        """Serialize DB/FS reservations and compensate caught SQL failures."""

        attempts: list[HomeProvisioningAttempt] = []
        with self._lock:
            try:
                with self._db:
                    self._db.execute("BEGIN IMMEDIATE")
                    yield attempts
            except BaseException:
                if self._home is not None:
                    for attempt in reversed(attempts):
                        self._compensate_home_fs(attempt, "saga-rollback")
                raise
    def _provision_home_locked(
        self, agent: Agent, *, allow_revoked: bool = False
    ) -> HomeProvisioningAttempt | None:
        if self._home is None:
            return None
        row = self._db.execute(
            "SELECT payload FROM lifecycle_resources WHERE resource_key = ?",
            (f"agent-home:{agent.actor}",),
        ).fetchone()
        incumbent = None
        if row is not None:
            try:
                incumbent = HomeReceipt.from_json(json.loads(str(row["payload"])))
            except (ValueError, json.JSONDecodeError) as error:
                raise AgentHomeError(
                    "invalid-registry-receipt", agent.actor, "reserve"
                ) from error
        return self._home.provision(
            actor=agent.actor,
            entity_token=agent.entity_token,
            incumbent=incumbent,
            allow_revoked=allow_revoked,
        )
    def _record_home_resource_locked(self, receipt: HomeReceipt, active: bool) -> None:
        self._db.execute(
            "INSERT INTO lifecycle_resources VALUES(?, ?, ?, ?) "
            "ON CONFLICT(resource_key) DO UPDATE SET "
            "resource_token=excluded.resource_token, active=excluded.active, "
            "payload=excluded.payload",
            (
                f"agent-home:{receipt.actor}",
                receipt.resource_token,
                int(active),
                json.dumps(receipt.to_json(), sort_keys=True),
            ),
        )
    def _revoke_home_locked(self, agent: Agent, *, allow_leftovers: bool = False) -> HomeReceipt | None:
        self._db.execute(
            "DELETE FROM native_auth_imports WHERE actor = ? AND entity_token = ?",
            (agent.actor, agent.entity_token),
        )
        row = self._db.execute(
            "SELECT payload FROM lifecycle_resources WHERE resource_key = ?",
            (f"agent-home:{agent.actor}",),
        ).fetchone()
        if row is None:
            return None
        try:
            receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError(
                "invalid-registry-receipt", agent.actor, "revoke"
            ) from error
        if allow_leftovers and (receipt.actor, receipt.entity_token) != (agent.actor, agent.entity_token):
            return None
        if receipt.entity_token != agent.entity_token:
            raise AgentHomeError("receipt-mismatch", agent.actor, "revoke")
        revoked = replace(receipt, status="revoked")
        self._record_home_resource_locked(revoked, False)
        return revoked
    def _compensate_home_locked(self, agent: Agent) -> None:
        """Remove a half-built home when its create saga rolls back."""

        if self._home is None:
            return
        row = self._db.execute(
            "SELECT payload FROM lifecycle_resources WHERE resource_key = ?",
            (f"agent-home:{agent.actor}",),
        ).fetchone()
        if row is None:
            return
        try:
            receipt = HomeReceipt.from_json(json.loads(str(row["payload"])))
        except (ValueError, json.JSONDecodeError) as error:
            raise AgentHomeError(
                "invalid-registry-receipt", agent.actor, "compensate"
            ) from error
        if receipt.entity_token != agent.entity_token:
            raise AgentHomeError("receipt-mismatch", agent.actor, "compensate")
        removed = self._home.compensate(HomeProvisioningAttempt(receipt, True))
        # A non-empty home means files this rollback never placed still exist;
        # keep a diagnosable revoked residue rather than dropping authority for
        # on-disk state.  Either way the resource goes inactive so a fresh
        # create re-provisions from zero.
        status = "cleaned" if removed else "revoked"
        self._record_home_resource_locked(replace(receipt, status=status), False)
