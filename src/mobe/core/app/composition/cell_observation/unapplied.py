"""What a user reads while an Agent does not run with the settings asked for (#2237).

A cell actor publishes the document it has observed.  Whether the members run
with it is only known to reconcile, and what a change still waits for to the
effects.  ``read_settings`` joins them; nothing here decides or changes anything.

A reason is only given when the last apply did not succeed and the member still
does not have what the document asks for.  It goes away by itself as soon as
one of the two is over.  An Agent that was stopped shows none: it starts with
the newest settings.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from mobe.core.domain.cells.interface import MemberSettings
from mobe.kernel import redact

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
    """The newest document revision every member runs with."""

    revision: int
    document_digest: str
    state: str
    reason: str | None
    members: dict[str, MemberInEffect] = field(default_factory=dict)


def read_settings(app: Any, agent: Any, snapshot: Any) -> SettingsInEffect:
    """The settings in effect for the cell of ``agent`` that ``snapshot`` shows."""

    seen = SettingsInEffect(
        int(snapshot.effective_revision),
        str(getattr(snapshot, "effective_document_digest", "")),
        str(snapshot.state.value),
        snapshot.reason,
    )
    coordinator = getattr(app, "_cell_reconcile_coordinator", None)
    reconciled = coordinator.snapshot(snapshot.cell_id) if coordinator is not None else None
    if reconciled is None or reconciled.agent_id != agent.agent_id:
        return seen
    rows = _harness_rows(app)
    late = reconciled.revision < seen.revision
    oldest = (seen.revision, seen.document_digest)
    members = {}
    for member in reconciled.members:
        behind, reason = _shortfall(app, agent, member, rows)
        if behind or (late and member.settings is MemberSettings.IN_EFFECT):
            oldest = min(oldest, (member.applied_revision, member.applied_document_digest))
        members[member.name] = MemberInEffect(
            member.applied_revision if member.policy_digest is not None else None,
            member.policy_digest,
            None if reason is None else redact(reason),
        )
    state, reason = seen.state, seen.reason
    first = next((item.reason for item in members.values() if item.reason is not None), None)
    if first is not None and state == "active":
        state, reason = "degraded", first
    return SettingsInEffect(*oldest, state, reason, members)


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
    if member.settings is not MemberSettings.NOT_IN_EFFECT:
        return False, None
    names = {member.launch_member, agent.actor if member.name == agent.uri else None}
    row = next(
        (
            row
            for row in rows
            if row.name == agent.actor and row.harness_id.partition(":")[2] in names
        ),
        None,
    )
    if row is None:
        return (True, member.last_error) if _is_to_run(app, agent) else (False, None)
    if not row.running:
        return True, row.error or member.last_error
    effects = getattr(app, "_cell_reconcile_effects", None)
    waiting = effects.waiting_change(agent.actor, member.name) if effects is not None else None
    if waiting is None:
        return True, member.last_error
    if waiting.failure is None:
        return True, _WAITS_FOR_DOWNLOAD
    return True, _DOWNLOAD_FAILED.format(reason=waiting.failure)


def _is_to_run(app: Any, agent: Any) -> bool:
    """Whether a harness of ``agent`` is meant to run although none is there."""

    return any(
        spec.name == agent.actor and spec.status == "running"
        for spec in app.desired_state.load().harnesses
    )


__all__ = ["MemberInEffect", "SettingsInEffect", "read_settings"]
