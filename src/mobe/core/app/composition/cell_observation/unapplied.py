"""What a user reads while an Agent does not run with the settings asked for (#2237).

A cell actor publishes the document it has observed.  Whether the members run
with it is only known to reconcile, and what a change still waits for to the
effects.  ``read_settings`` joins them; nothing here decides or changes anything.

The two publish independently, so the revision, its digest and what every
member runs with all come from one reconcile snapshot.  A document is shown as
in effect only when that snapshot is about it and every member that is to run
has acknowledged it.  Before that the last confirmed revision is shown, 0
without any, and the state is ``UNCONFIRMED`` instead of active.  A cell that
gives nothing to run, or whose Agent was stopped, has nothing to confirm.

A reason is only given when the last apply did not succeed and the member still
does not have what the document asks for.  It goes away by itself as soon as
one of the two is over.  An Agent that was stopped shows none: it starts with
the newest settings.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.interface import MemberSettings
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
    rows = _harness_rows(app)
    oldest = document
    members = {}
    for member in reconciled.members:
        behind, why = _shortfall(app, agent, member, rows)
        if behind:
            oldest = min(oldest, (member.applied_revision, member.applied_document_digest))
        policy = member.policy_digest if behind or member.settings is not None else None
        members[member.name] = MemberInEffect(
            member.applied_revision if policy is not None else None,
            policy,
            None if why is None else _public(why),
        )
    first = next((item.reason for item in members.values() if item.reason is not None), None)
    newer = document[0] > seen[0]
    if state == "active":
        if first is not None:
            state, reason = "degraded", first
        elif oldest[0] == 0 or not (newer or document == seen):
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
    app: Any, agent: Any, member: Any, rows: Iterable[Any]
) -> tuple[bool, str | None]:
    """Whether a member lacks what the document asks for, and why the apply failed."""

    if member.settings is MemberSettings.CHANGING:
        return True, None
    if member.settings is MemberSettings.IN_EFFECT:
        return False, None
    if member.settings is None and member.last_error is None:
        return False, None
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
    if row is None:
        return (True, member.last_error) if _is_to_run(app, agent, names) else (False, None)
    if not row.running:
        return True, row.error or member.last_error
    effects = getattr(app, "_cell_reconcile_effects", None)
    waiting = effects.waiting_change(agent.actor, member.name) if effects is not None else None
    if waiting is None:
        return True, member.last_error
    if waiting.failure is None:
        return True, _WAITS_FOR_DOWNLOAD
    return True, _DOWNLOAD_FAILED.format(reason=waiting.failure)


def _is_to_run(app: Any, agent: Any, names: Container[str | None]) -> bool:
    """Whether a member of ``agent`` is meant to run although it has no harness."""

    return any(
        spec.name == agent.actor
        and spec.status == "running"
        and (spec.member or spec.name) in names
        for spec in app.desired_state.load().harnesses
    )


__all__ = ["UNCONFIRMED", "MemberInEffect", "SettingsInEffect", "read_settings"]
