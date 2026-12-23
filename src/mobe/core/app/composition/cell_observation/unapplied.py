"""What a user reads while an Agent does not run with the settings asked for (#2237).

A cell actor publishes the document it has observed.  Whether the members run
with it is only known to reconcile, and what a change still waits for to the
effects.  ``read_settings`` joins them; nothing here decides or changes anything.

The two publish independently, so the revision, its digest and what every
member runs with all come from one reconcile snapshot.  A document is shown as
in effect only when that snapshot is about it and every member that is to run
has acknowledged it.  Before that the last confirmed revision is shown and the
state stays active: this is every change on its way.  Without a confirmed one
the revision is 0 and the state ``UNCONFIRMED``.  A cell that gives nothing to
run, or whose Agent was stopped, has nothing to confirm.

A reason is only given when the last apply did not succeed and the member still
does not have what the document asks for.  It goes away by itself as soon as
one of the two is over.  An Agent that was stopped shows none: it starts with
the newest settings.

``phase`` is given where only the harness row or the stored failure tells it: a
member that waits for its download is starting, one whose download failed or
was interrupted is failed, also in later daemon lives.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mobe.core.app.application.messaging.status.snapshots import download_note
from mobe.core.domain.cells.interface import MemberSettings
from mobe.core.runtime.agent import stored_start_failure
from mobe.kernel import redact, redact_homes

UNCONFIRMED = "unknown"
_WAITS_FOR_DOWNLOAD = (
    "新设置还没生效，仍在使用旧设置：正在下载依赖 claude-agent-sdk，下载完成后会自动应用"
)
_DOWNLOAD_FAILED = (
    "新设置未生效，仍在使用旧设置：下载依赖 claude-agent-sdk 失败（{reason}）。"
    "请处理后停止并重新启动该 Agent"
)


@dataclass(frozen=True, slots=True)
class MemberInEffect:
    """What one member runs with, and why that is not what the document says."""

    policy_revision: int | None
    policy_digest: str | None
    reason: str | None = None
    phase: str | None = None


@dataclass(frozen=True, slots=True)
class SettingsInEffect:
    """The newest document revision every member runs with.

    ``observed`` is a document newer than the one the caller has read.
    """

    revision: int
    document_digest: str
    state: str
    reason: str | None
    members: dict[str, MemberInEffect] = field(default_factory=dict)
    observed: tuple[int, str] | None = None


def read_settings(app: Any, agent: Any, snapshot: Any) -> SettingsInEffect:
    """The settings in effect for the cell of ``agent`` that ``snapshot`` shows."""

    seen = (
        int(snapshot.effective_revision),
        str(getattr(snapshot, "effective_document_digest", "")),
    )
    state, reason = str(snapshot.state.value), snapshot.reason
    coordinator = getattr(app, "_cell_reconcile_coordinator", None)
    reconciled = coordinator.snapshot(snapshot.cell_id) if coordinator is not None else None
    if reconciled is None or reconciled.agent_id != agent.agent_id:
        return SettingsInEffect(0, "", UNCONFIRMED if state == "active" else state, reason)
    document = (reconciled.effective_revision, reconciled.effective_document_digest)
    rows, stored = _harness_rows(app), app.desired_state.load()
    oldest = document
    members = {}
    for member in reconciled.members:
        behind, why, phase = _shortfall(app, agent, member, rows, stored)
        if behind:
            oldest = min(oldest, (member.applied_revision, member.applied_document_digest))
        policy = member.policy_digest if behind or member.settings is not None else None
        members[member.name] = MemberInEffect(
            member.applied_revision if policy is not None else None,
            policy,
            None if why is None else _public(why),
            phase,
        )
    first = next((item.reason for item in members.values() if item.reason is not None), None)
    newer, conflict = document[0] > seen[0], document[0] == seen[0] and document != seen
    if state == "active":
        if first is not None:
            state, reason = "degraded", first
        elif oldest[0] == 0 or conflict:
            state = UNCONFIRMED
    return SettingsInEffect(*oldest, state, reason, members, document if newer else None)


def _public(reason: str) -> str:
    return redact_homes(redact(reason), (str(Path.home()),))


def _harness_rows(app: Any) -> tuple[Any, ...]:
    read = getattr(
        getattr(getattr(app, "_harnesses", None), "actor", None), "read_harnesses", None
    )
    return tuple(read()) if callable(read) else ()


def _shortfall(
    app: Any, agent: Any, member: Any, rows: Iterable[Any], stored: Any
) -> tuple[bool, str | None, str | None]:
    """Whether a member lacks what the document asks for, why, and its phase if known here."""

    if member.settings is MemberSettings.CHANGING:
        return True, None, None
    if member.settings is MemberSettings.IN_EFFECT:
        return False, None, None
    names = {
        member.launch_member or member.name,
        agent.actor if member.name == agent.uri else None,
    }
    row = next(
        (
            row
            for row in rows
            if row.name == agent.actor
            and row.harness_id in {f"{row.runtime}:{name}" for name in names}
        ),
        None,
    )
    waits = row is not None and not row.running and row.state != "failed" and (
        row.awaits_dependency or row.download_marked
    )
    if waits:
        return True, row.error or member.last_error, "starting"
    spec = _stored_spec(agent, names, stored)
    failure = None if spec is None else stored_start_failure(stored, spec)
    if failure is not None and (row is None or not row.running):
        state, error = (None, None) if row is None else (row.state, row.error)
        phase = "failed" if row is None or state == "failed" else None
        return True, download_note(spec, failure[0], state, error), phase
    if member.settings is None and member.last_error is None:
        return False, None, None
    if row is None:
        to_run = spec is not None and spec.status == "running"
        return to_run, member.last_error if to_run else None, None
    if not row.running:
        return True, row.error or member.last_error, None
    effects = getattr(app, "_cell_reconcile_effects", None)
    waiting = effects.waiting_change(agent.actor, member.name) if effects is not None else None
    if waiting is None:
        return True, member.last_error, None
    if waiting.failure is None:
        return True, _WAITS_FOR_DOWNLOAD, None
    return True, _DOWNLOAD_FAILED.format(reason=waiting.failure), None


def _stored_spec(agent: Any, names: Container[str | None], stored: Any) -> Any | None:
    return next(
        (
            spec
            for spec in stored.harnesses
            if spec.name == agent.actor and (spec.member or spec.name) in names
        ),
        None,
    )


__all__ = ["UNCONFIRMED", "MemberInEffect", "SettingsInEffect", "read_settings"]
