#!/usr/bin/env python3
"""Run the GUI wiring acceptance matrix on dev-hosted flows.

The matrix is a manifest, not a second test suite: each runnable flow invokes
an existing ``gui/tests/acceptance/*.acceptance.mjs`` file, so browser,
isolated home, real daemon and Contract Mock behavior stay in those files.
Blocked flows name the external dependency instead of pretending to pass.

Usage:
  uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --list
  ... --run ACC-2
  ... --all --evidence /tmp/gui-wiring-acceptance.json

The acceptance files require a built GUI (``npm --prefix gui run build``) and
Chromium; a missing build is BLOCKED, never PASS.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
ACCEPTANCE = Path("gui/tests/acceptance")
PASS = 0
FAIL = 1
BLOCKED = 2


@dataclass(frozen=True)
class Flow:
    ident: str
    name: str
    state: str
    reason: str
    commands: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    note: str = ""
    parts: tuple[Flow, ...] = ()
    observation: str = ""


FLOWS = (
    Flow("ACC-1", "登录/登出/重登", "BLOCKED", "真实 OIDC/BetterAuth 服务；dev 没有隔离自动化登录验收"),
    Flow("ACC-2", "组织创建/邀请/加入/成员/文件", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "org/org-create.acceptance.mjs")),
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "org/org-surfaces.acceptance.mjs")),
    )),
    Flow("ACC-3", "Agent 创建/丢响应恢复", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "agents/agent-create-loss.acceptance.mjs")),
    )),
    Flow("ACC-4", "1:1 会话与群聊", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "chat/chat-daemon.acceptance.mjs")),
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "chat/group-daemon-flow.acceptance.mjs")),
    )),
    Flow("ACC-5", "设备/provider Key/平台接入", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "shell/settings.acceptance.mjs")),
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "agents/lark-unbind.acceptance.mjs")),
    ), "provider 真实 Magpie 联调未包含，单独 BLOCKED"),
    Flow("ACC-6", "declared-only 页面不可用（全部 19 项）", "BLOCKED", "ACC-6-feed 验收动态和 3 项通知不可用能力，其余 16 项由 GUI15 验收"),
    Flow("ACC-6-feed", "动态全流程和 3 项通知不可用能力", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(ACCEPTANCE / "feed/feed-unavailable.acceptance.mjs")),
    )),
)


def unavailable_flow(root: Path, registered: tuple[Flow, ...]) -> Flow:
    feed = next((flow for flow in registered if flow.ident == "ACC-6-feed"), None)
    if feed and feed.commands and all((root / cmd[-1]).is_file() for cmd in feed.commands):
        feed = replace(feed, observation="3 declared-only IPC refusals")
    else:
        feed = Flow("ACC-6-feed", "动态全流程和 3 项通知不可用能力", "BLOCKED", "等待 GUI14 合入 ACC-6-feed 验收入口")
    path = ACCEPTANCE / "shell/remaining-unavailable.acceptance.mjs"
    remaining = Flow("ACC-6-remaining", "账号、设备、Agent 与会话 16 项不可用能力", "RUNNABLE", "", (
        ("node", "--test", "--test-concurrency=1", str(path)),
    ), observation="PASS ACC-6 remaining: 16 declared-only")
    return Flow("ACC-6", "全部 19 项 declared-only 能力", feed.state, feed.reason, parts=(feed, remaining))


def top_level_flows() -> Iterator[Flow]:
    """Compose the checkout's registered feed runner with GUI15, and execute both exactly once."""
    for flow in FLOWS:
        if flow.ident == "ACC-6":
            yield unavailable_flow(ROOT, FLOWS)
        elif flow.ident != "ACC-6-feed":
            yield flow


def listed_flows() -> Iterator[Flow]:
    for flow in top_level_flows():
        yield flow
        yield from flow.parts


def by_id(ident: str) -> Flow:
    for flow in listed_flows():
        if flow.ident == ident:
            return flow
    raise SystemExit(f"unknown flow: {ident}")


def built() -> bool:
    return (ROOT / "gui" / "dist" / "index.html").is_file()


def run_flow(flow: Flow, timeout: float = 1800) -> dict[str, object]:
    if flow.parts:
        parts = [run_flow(part, timeout) for part in flow.parts]
        state = next((s for s in ("FAIL", "BLOCKED") if any(p["state"] == s for p in parts)), "PASS")
        reason = "；".join(f"{p['id']} {p['reason']}" for p in parts if p["reason"])
        commands = [command for part in parts for command in part["commands"]]
        summaries = [{key: part[key] for key in ("id", "state", "reason")} for part in parts]
        return {"id": flow.ident, "name": flow.name, "state": state, "reason": reason,
                "commands": commands, "parts": summaries}
    if flow.state == "BLOCKED":
        return {"id": flow.ident, "name": flow.name, "state": "BLOCKED", "reason": flow.reason, "commands": []}
    if not built():
        return {"id": flow.ident, "name": flow.name, "state": "BLOCKED", "reason": "gui/dist missing; run npm --prefix gui run build", "commands": []}
    env = {**os.environ, "MOBE_ACCEPTANCE_DRIVERS": "daemon"}
    results = []
    state, reason = "PASS", ""
    for command in flow.commands:
        result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        tail = (result.stdout + result.stderr)[-2000:]
        results.append({"command": list(command), "returncode": result.returncode, "tail": tail})
        if result.returncode != 0:
            state, reason = "FAIL", "one command failed"
            break
        if flow.observation and flow.observation not in result.stdout:
            state, reason = "BLOCKED", f"未取得浏览器验收记录 {flow.observation}"
            break
    return {
        "id": flow.ident, "name": flow.name,
        "state": state, "reason": reason,
        "note": flow.note, "commands": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print the matrix without running")
    selected = parser.add_mutually_exclusive_group()
    selected.add_argument("--run", metavar="ACC-N", help="run one flow")
    selected.add_argument("--all", action="store_true", help="run every flow; BLOCKED flows are recorded and exit 2")
    parser.add_argument("--timeout", type=float, default=1800, help="per-command timeout in seconds")
    parser.add_argument("--evidence", type=Path, help="write the JSON result")
    args = parser.parse_args(argv)
    if args.list:
        for flow in listed_flows():
            print(f"{flow.ident}\t{flow.state}\t{flow.name}\t{flow.reason}\t{flow.note}")
        return PASS
    if args.run:
        selected = [by_id(args.run)]
    elif args.all:
        selected = list(top_level_flows())
    else:
        parser.error("one of --list, --run or --all is required")
    results = [run_flow(flow, args.timeout) for flow in selected]
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps({"flows": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for result in results:
        print(f"{result['id']}\t{result['state']}\t{result['name']}\t{result.get('reason', '')}")
    if any(result["state"] == "FAIL" for result in results):
        return FAIL
    if any(result["state"] == "BLOCKED" for result in results):
        return BLOCKED
    return PASS


if __name__ == "__main__":
    raise SystemExit(main())
