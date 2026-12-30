"""Report product coverage separately from actual passes and release eligibility."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from . import paired
from .catalog import Case, approved_scope

LABELS = {
    "PASS": "通过",
    "FAIL": "失败",
    "BLOCKED": "受阻",
    "MISSING": "缺测试",
    "NOT_RUN": "未跑",
}
SCOPES = {"full": "原目标", "partial": "部分", "team": "另验"}


def evaluate(
    cases: list[Case],
    results: dict,
    identity: dict,
    finished: bool,
    *,
    devices: dict | None = None,
) -> dict:
    entries = {}
    blockers = []
    if not finished:
        blockers.append("流程未完整执行")
    if identity.get("pair_unavailable"):
        blockers.append(identity["pair_unavailable"])
    if identity.get("suite", "all") == "all" and not approved_scope(cases):
        blockers.append("验收编号或范围与 #3139 不符")
    deferred = {c.code: c.issue for c in cases if c.scope == "deferred"}
    required = [c for c in cases if c.scope != "deferred"]
    if set(results) - {c.code for c in required if c.test}:
        raise ValueError("unexpected results")
    for c in required:
        result = results.get(c.code, {"status": "NOT_RUN" if c.test else "MISSING"})
        status = result["status"]
        if (
            status not in LABELS
            or status == "PASS"
            and (not c.test or result.get("checks") != dict.fromkeys(c.checks, "PASS"))
        ):
            raise ValueError("inconsistent product evidence")
        entries[c.code] = {
            **result,
            "issue": c.issue,
            "name": c.name,
            "test": c.test,
            "scope": c.scope,
        }
        paired.combine(c, entries[c.code], identity, devices or {})
    if not entries or any(row["status"] != "PASS" for row in entries.values()):
        blockers.append("存在未通过的操作")
    if (
        identity.get("suite") == "all"
        and entries.get("team", {}).get("status") != "PASS"
    ):
        blockers.append("缺少同批三人普通协作通过记录")
    if (
        not identity.get("gate")
        or not identity.get("installed")
        or not identity.get("batch")
        or (identity["installed"]["source"] != identity.get("sha"))
    ):
        blockers.append("缺目标提交检查或实装证明")
    e2e = "BLOCKED" if blockers else "PASS"
    if identity.get("suite") != "all":
        blockers.append("单组仅供诊断")
    if (
        identity.get("track") != "stable"
        or identity.get("version") != "0.5.7"
        or not ({"clients", "wheels", "ios"} <= identity.get("parts", {}).keys())
    ):
        blockers.append("缺 0.5.7 同批正式候选包")
    result = {
        "identity": identity,
        "devices": paired.installations(identity, devices),
        "blockers": blockers,
        "cases": entries,
        "deferred": deferred,
        "e2e": e2e,
        "verdict": "BLOCKED" if blockers else "READY_FOR_MANUAL_TEST",
    }
    if identity.get("managed") and devices:
        result["device_packages"] = {
            role: {k: devices[role]["identity"][k] for k in ("platform", "installed")}
            for role in paired.ROLES
            if result["devices"][role] == "PASS"
        }
    return result


def registered(row: dict) -> bool:
    return bool(row["test"]) and (
        "paired" not in row or bool(row["paired"].get("adapter"))
    )


def counts(rows: list[dict]) -> str:
    totals = Counter(row["status"] for row in rows)
    columns = [
        len(rows),
        sum(registered(row) for row in rows),
        *(totals[k] for k in LABELS),
    ]
    return " | ".join(map(str, columns))


def progress(data: dict) -> list[str]:
    entries = data["cases"]
    rows = [row for code, row in entries.items() if code != "team"]
    if not rows:
        return []
    scope = Counter(row["scope"] for row in rows)
    connected = sum(registered(row) for row in rows)
    totals = Counter(row["status"] for row in rows)
    passed = totals["PASS"]
    count = len(rows)
    lines = [
        f"[#3139 范围](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280) · 本次应验 {count} 项（原目标 {scope['full']}、部分 {scope['partial']}），另有 {len(data['deferred'])} 项延期。",
        f"已接脚本 {connected} / {count}（{connected / count:.1%}） · 同批通过 {passed} / {count}（{passed / count:.1%}）。",
        " · ".join(
            f"{label} {totals[k]}" for k, label in LABELS.items() if k != "PASS"
        ),
    ]
    if "team" in entries:
        prepared = data["identity"].get("local_sessions", "NOT_RUN")
        lines.append(
            f"本机三个独立测试会话 · {LABELS[prepared]}。只检查临时账号、设备、入组和清理。"
        )
        lines.append(f"三人普通协作另验 · {LABELS[entries['team']['status']]}。")
    pairs = [(code, row) for code, row in entries.items() if "paired" in row]
    if pairs:
        bound = sum(bool(row["paired"].get("adapter")) for _, row in pairs)
        hosts = "、".join(f"{r} {LABELS[data['devices'][r]]}" for r in paired.ROLES)
        mode = (
            "内网 Mac 与 Linux " if data["identity"].get("managed") else "macOS 虚拟机"
        )
        lines += [
            "",
            "### 双机复验（并入原编号，不增加分母）",
            "",
            f"双机脚本 {bound} / {len(pairs)}。同批 {mode}实装核对 · {hosts}。iPhone 操作仍需真机取证。",
        ]
        for role, package in data.get("device_packages", {}).items():
            installed = package["installed"]
            lines.append(
                f"- {role} `{package['platform']}` · `{installed['file']}` · `{installed['sha256']}`"
            )
        lines += [
            "",
            "| 编号 | 单机 | A | B | 双机 | 原因 |",
            "|---|---|---|---|---|---|",
        ]
        for code, row in pairs:
            pair = row["paired"]
            sides = pair.get("roles", {})
            roles = " | ".join(
                LABELS[sides[r]["status"]] if r in sides else "—" for r in paired.ROLES
            )
            lines.append(
                f"| {code} | {LABELS[row['single']]} | {roles} | {LABELS[pair['status']]} | {pair.get('reason', '')} |"
            )
        lines.append("")
    return lines


def package_links(info: dict) -> list[str]:
    lines = []
    root = "https://github.com/Hyprial/mobe/actions/runs"
    if info.get("gate") and info.get("gate_attempt"):
        lines.append(
            f"- [dev push gate]({root}/{info['gate']}/attempts/{info['gate_attempt']})"
        )
    if "published" in info:
        doc = info["published"]
        lines.append(f"- [同批公开清单]({doc['manifest']}) · `{doc['sha256']}`")
    if "installed" in info:
        lines.append(
            f"- CLI `{info['installed']['file']}` · `{info['installed']['sha256']}`"
        )
    for name, part in info.get("parts", {}).items():
        run, attempt = part["run"].split("/")
        link = f"[{name} {run}/{attempt}]({root}/{run}/attempts/{attempt})"
        if name == "ios":
            lines.append(
                f"- {link} · TestFlight {part.get('marketing_version', '')} ({part['build']})"
            )
        elif "artifact" in part:
            lines.append(
                f"- {link} · [下载构建包]({root}/{run}/artifacts/{part['artifact']})"
            )
        elif name == "wheels" and part.get("parts"):
            lines.append(f"- {link} · 诊断构建")
            for target, item in sorted(part["parts"].items()):
                lines.append(
                    f"  - [{target}]({root}/{run}/artifacts/{item['artifact']})"
                )
        for filename, digest in part.get("files", {}).items():
            if filename.endswith((".dmg", ".apk", ".exe", ".deb", ".AppImage")):
                lines.append(f"  - `{filename}` · `{digest}`")
    return lines


def markdown(data: dict) -> str:
    info, entries = data["identity"], data["cases"]
    official = [row for code, row in entries.items() if code != "team"]
    lines = [
        f"## 本次 E2E · {data['e2e']}　交 RC 手测 · {data['verdict']}",
        "、".join(data["blockers"]) or "请交同批包给产品复验，尚未人工签收。",
        "",
    ]
    for key in (
        "sha",
        "controller",
        "suite",
        "catalog",
        "gate",
        "gate_attempt",
        "track",
        "package_version",
        "batch",
    ):
        if key in info:
            lines.append(f"- {key} `{info[key]}`")
    lines.extend(package_links(info))
    lines += [
        "",
        *progress(data),
        "双机项须登记两种脚本才计入已接脚本。实际覆盖须核对断言。",
        "",
        "| 模块 | 约定 | 已接脚本 | 通过 | 失败 | 受阻 | 缺测试 | 未跑 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for issue in sorted({row["issue"] for row in official}):
        link = f"[#{issue}](https://github.com/Hyprial/mobe/issues/{issue})"
        lines.append(
            f"| {link} | {counts([r for r in official if r['issue'] == issue])} |"
        )
    lines.append(f"| 合计 | {counts(official)} |")
    if "team" in entries:
        lines.append(f"| 三人协作 | {counts([entries['team']])} |")
    lines += [
        "",
        "### 逐项结果",
        "",
        "| 编号 | 范围 | 操作 | 结论 | 失败或受阻的步骤 |",
        "|---|---|---|---|---|",
    ]
    for code, row in entries.items():
        bad = [f"{k} {v}" for k, v in row.get("checks", {}).items() if v != "PASS"]
        lines.append(
            f"| {code} | {SCOPES[row['scope']]} | {row['name']} | {LABELS[row['status']]} | {row.get('reason') or ', '.join(bad)} |"
        )
    if data["deferred"]:
        lines += ["", "### 整项延期（不计入应验数）", ""]
        for issue in sorted(set(data["deferred"].values())):
            codes = [code for code, group in data["deferred"].items() if group == issue]
            lines.append(f"- #{issue}　{'、'.join(codes)}")
    return "\n".join(lines) + "\n"


def write(data: dict, folder: Path, summary: Path) -> None:
    text = markdown(data)
    (folder / "verdict.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (folder / "summary.md").write_text(text, encoding="utf-8")
    with summary.open("a", encoding="utf-8") as out:
        out.write(text)


def daily(data: dict, inventory: dict) -> str:
    info = data["identity"]
    url = f"https://github.com/Hyprial/mobe/actions/runs/{info['run']}/attempts/{info['attempt']}"
    rows = [
        "## 产品日测 · 本人逐项回填",
        "",
        "日期（上海）____　产品主测 ____　独立复验 ____　设备和系统 ____",
        f"提交 `{info.get('sha', '未选定')}` · [自动验收]({url}) · E2E {data['e2e']} · 交 RC 手测 {data['verdict']}",
        f"批次 `{info.get('batch', '未取得')}` · CI 装机版本 {info.get('installed', {}).get('version', '未安装')}",
        "产品实装 CLI / DMG / 后台 ____　iOS 真机与 TestFlight 构建号 ____",
        *package_links(info),
        "核对同份 identity.json 中的 CLI、DMG 和手机摘要或构建号。缺包标未测。",
        "",
        *progress(data),
        "",
    ]
    if "batch" not in info:
        rows += ["未取得可验批次。只登记未测原因、责任人和下一次复验时间。", ""]
    if data["blockers"]:
        rows += ["仅供探索，不能作为 RC 手测签收。", ""]
    rows += ["### 当日手测重点", ""]
    for task in inventory["daily"]:
        label = (
            f"#{task['issue']}"
            if "issue" in task
            else f"`{' '.join(task['ids']) or '本次变更'}`"
        )
        rows.append(f"- [ ] {label} {task['action']}")
    rows += [
        "",
        "执行人本人评论，逐项给出编号、实测时间、设备与版本、实际结果、脱敏证据、缺陷及复验人。",
        "手测计划 ____　通过 ____　失败 ____　受阻 ____　未测 ____　今日结论 ____",
        "换包重开。17:00 前研发定修复人、期限和复验时间，18:00 前产品主测本人确认实际结果，在 #3139 贴日测单链接。",
    ]
    return "\n".join(rows) + "\n"
