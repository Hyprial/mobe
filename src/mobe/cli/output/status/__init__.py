"""Human cell diagnostics shared by agent list and top; no state derivation.

The 主 Agent label and the reset views render the daemon's ``main`` field and
``agent.reset(.preview)`` answers as given (#1519); nothing here decides
which Agent is main or what a reset clears.

A running program without a state is not at its input box yet (#2473). Its row
says so in place of ``online``, by the reason of the run state alone.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.cli.output.render import render_generic

_STATES = frozenset({
    "unknown", "starting", "idle", "in-turn", "blocked", "suspected-stuck",
    "stopping", "not-running",
})
_WAITING = {
    "trust-wait": "等你在终端里确认是否信任这个文件夹",
    "program-starting": "正在启动",
    "no-input-yet": "还没到输入框，可能在等你确认，请打开终端看看",
}
_REASONS = frozenset({
    *_WAITING,
    "source-unavailable", "process-exited", "start-pending", "stop-pending",
    "carrier-stale", "conflicting-facts", "observation-gap", "partial-turn-coverage",
    "permission-wait", "provider-block", "turn-over-budget", "producer-quiet",
    "turn-open", "no-open-turn",
})
_SUSPICIONS = frozenset({"turn-over-budget", "producer-quiet", "permission-wait-long"})


def _label(value: object, allowed: frozenset[str]) -> str:
    # A diagnostic label must never become a raw prompt/provider error renderer.
    return value if isinstance(value, str) and value in allowed else "unknown"


def _age(value: object) -> str:
    # Only the daemon's monotonic-derived duration is a measured turn age.
    # Neither lastKnown nor wall-time subtraction can fill in a missing age.
    if type(value) is not int or value < 0:
        return "-"
    seconds = value // 1000
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h{minutes % 60:02d}m"
    return f"{hours // 24}d{hours % 24:02d}h"


def format_run_state(value: object) -> str:
    """Format only supplied facts; absent fields do not imply idle or exit."""
    if not isinstance(value, Mapping):
        return "unknown (unsupported) turn-age=- permission=unknown"
    state = _label(value.get("state"), _STATES)
    reason = _label(value.get("reason"), _REASONS)
    base = _label(value.get("baseState"), _STATES - {"blocked", "suspected-stuck"})
    certainty = _label(value.get("certainty"), frozenset({"observed", "inferred", "unknown"}))
    scope = _label(value.get("scope"), frozenset({"whole-session", "carrier-deliveries"}))
    health = _label(value.get("observationHealth"), frozenset({
        "current", "stale", "unavailable", "partial", "resync-required",
    }))
    coverage = value.get("coverage")
    wait = coverage.get("permissionWait") if isinstance(coverage, Mapping) else None
    permission = "supported" if wait is True else "unsupported" if wait is False else "unknown"
    text = (
        f"{state} ({reason}) turn-age={_age(value.get('turnAgeMs'))} base={base}"
        f" certainty={certainty} scope={scope} health={health} permission={permission}"
    )
    if value.get("providerBlocked") is True:
        text += " provider-blocked=true"
    suspicions = value.get("suspicions")
    if isinstance(suspicions, list) and suspicions:
        # Stable deduplication also bounds unexpected future/invalid labels.
        text += " suspicions=" + ",".join(dict.fromkeys(
            _label(item, _SUSPICIONS) for item in suspicions
        ))
    return text


def agent_label(row: Mapping[str, Any]) -> str:
    """The human name of one agent row: ``display(a.<id>)``, or the display alone."""
    display = row.get("displayName") or row.get("actor") or "-"
    agent_id = row.get("agentId")
    return f"{display}({agent_id})" if isinstance(agent_id, str) and agent_id else str(display)


def _list_label(row: Mapping[str, Any]) -> str:
    label = agent_label(row)
    return f"{label}（主 Agent）" if row.get("main") is True else label


_OLD_PROGRAMS = {
    "ended": "更新 mobe 时，旧版打开的程序已经结束；如果当时正在回答，那次没答完的回答丢了。消息都还在",
    "not-ended": "还不能确认旧版打开的程序已经结束，所以没有启动新的。消息都还在；"
                 "发消息给它、手动启动或重启 mobe 时会再试一次，一直不行就重启电脑",
    "unknown": "认不出这个程序是不是更新 mobe 之前打开的，所以没有动它。如果它收不到新消息，请停止这个 Agent 再启动",
}


def _session_note(row: Mapping[str, Any]) -> dict[str, str]:
    notes = {}
    if row.get("restoreStatus") == "new-session":
        notes["restoreStatus"] = "没有可以接续的会话，已新开"
    if row.get("restoreStatus") == "waiting-for-model":
        notes["restoreStatus"] = "在等选模型"
    if row.get("sessionInUse"):
        notes["sessionInUse"] = "；".join(
            f"成员 {item['member']} 没有启动：会话正被成员 {item['usedBy']} 使用" for item in row["sessionInUse"])
    if row.get("oldPrograms"):
        notes["oldPrograms"] = "；".join(
            f"成员 {item['member']}：{_OLD_PROGRAMS.get(item['result'], item['result'])}" for item in row["oldPrograms"])
    return notes


def _waiting_status(row: Mapping[str, Any]) -> dict[str, str]:
    run = row.get("runState")
    text = _WAITING.get(str(run.get("reason"))) if isinstance(run, Mapping) else None
    return {"status": text} if text else {}


def render_agent_list(data: Mapping[str, Any]) -> str:
    """Keep the generic status detail, with a shared human-only run summary.

    A row being deleted shows ``正在删除`` for its status ahead of any run
    state; the daemon's answer is unchanged and ``--json`` keeps ``deleting``.
    """
    visible = dict(data)
    visible["agents"] = [
        {"agent": _list_label(row), **row, "runState": format_run_state(row.get("runState")),
         **_waiting_status(row),
         **({"status": "正在删除"} if row.get("status") == "deleting" else {}),
         **_session_note(row)}
        for row in data["agents"]
    ]
    return render_generic(visible)


def render_agent_row(data: Mapping[str, Any]) -> str:
    """One agent answer (``agent rename``): the generic view headed by its label."""
    visible = dict(data)
    row = data.get("agent")
    if isinstance(row, Mapping):
        visible["agent"] = {"agent": agent_label(row), **row, **_session_note(row)}
    return render_generic(visible)


_RESET_ITEMS = {
    "customDeny": "自定义工具权限规则（禁止）", "customAllow": "自定义工具权限规则（允许）",
    "harness": "harness", "modelBindings": "模型绑定", "launchSpecs": "启动配置",
    "harnessArgs": "启动参数", "cwd": "工作目录（回到默认）", "preferredHarness": "默认 harness",
    "provider": "provider", "model": "模型", "lastHarness": "上次使用的 harness",
    "lastSessionId": "上次的会话", "runtimeCapabilities": "上次启动的运行信息",
    "address": "地址", "displayName": "名字", "avatar": "头像", "memory": "记忆",
    "conversations": "对话历史", "groups": "群成员身份", "adapters": "平台接入",
    "main": "主 Agent 标记",
}


def _reset_items(values: object) -> str:
    if not isinstance(values, list) or not values:
        return "-"
    return "、".join(_RESET_ITEMS.get(str(value), str(value)) for value in values)


def _reset_rules_note(items: object, main: bool) -> str | None:
    """What happens to custom tool rules; the main Agent has no default deny rules (#1652)."""
    custom = set(map(str, items)) & {"customDeny", "customAllow"} if isinstance(items, list) else set()
    if not custom:
        return None
    if not main:
        return "重新选 harness 后使用默认的工具权限规则，自定义规则需要重新设置。"
    if "customDeny" in custom:
        return "重置后主 Agent 没有任何禁止规则，自定义规则需要重新设置。"
    return "重新选 harness 后，自定义规则需要重新设置。"


def _reset_removed(data: Mapping[str, Any], items: object, verb: str) -> list[str]:
    lines = []
    members = data.get("removedMembers")
    if isinstance(members, list) and members:
        lines.append(f"  {verb}附加 harness 成员：{'、'.join(map(str, members))}")
    note = _reset_rules_note(items, data.get("main") is True)
    if note is not None:
        lines.append(f"  注意：{note}")
    return lines


def _reset_name(data: Mapping[str, Any]) -> str:
    return str(data.get("displayName") or data.get("agent") or "-")


def render_reset_preview(preview: Mapping[str, Any]) -> str:
    """What ``agent.reset.preview`` says a reset clears and keeps, for the stderr prompt."""
    lines = [f"重置 {_reset_name(preview)}" + ("（主 Agent）" if preview.get("main") is True else "")]
    if preview.get("running") is True:
        lines.append("  先停止：它正在运行")
    lines.append(f"  清除：{_reset_items(preview.get('clears'))}")
    lines.extend(_reset_removed(preview, preview.get("clears"), "移除"))
    lines.append(f"  保留：{_reset_items(preview.get('keeps'))}")
    lines.append("  之后需要重新选择 harness。")
    return "\n".join(lines)


def render_agent_reset(data: Mapping[str, Any]) -> str:
    """The ``agent.reset`` answer: what was stopped, cleared and kept."""
    stopped = data.get("stopped")
    return "\n".join((
        f"已重置 {_reset_name(data)}，现在没有 harness",
        f"  已停止：{', '.join(map(str, stopped)) if isinstance(stopped, list) and stopped else '-'}",
        f"  已清除：{_reset_items(data.get('cleared'))}",
        *_reset_removed(data, data.get("cleared"), "已移除"),
        f"  已保留：{_reset_items(data.get('kept'))}",
    ))
