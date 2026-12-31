"""Report product coverage separately from actual passes and release eligibility."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

from . import paired
from .catalog import DEFAULT_CHECKS, PATHS, Case, approved_scope

LABELS = {
    "PASS": "通过",
    "FAIL": "失败",
    "BLOCKED": "受阻",
    "MISSING": "缺测试",
    "NOT_RUN": "未跑",
}
SCOPES = {"full": "原目标", "partial": "部分", "team": "另验"}
REPO = "https://github.com/Hyprial/mobe"
DEFAULT_KEYS = frozenset(DEFAULT_CHECKS)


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


def adapter(path: str | None, info: dict) -> str:
    """Link the registered entry point at the controller, never at the package SHA."""
    if not path:
        return "未登记"
    if not PATHS.fullmatch(path) or "//" in path:
        return "入口路径未核对"
    kind = "浏览器" if path.endswith(".mjs") else "Python"
    label = f"{kind} · {Path(path).name}"
    control = info.get("controller", "")
    if not re.fullmatch(r"[0-9a-f]{40}", control):
        return label
    return f"[{label}]({REPO}/blob/{control}/{path})"


def assertions(row: dict) -> str:
    """Only display returned check names and statuses, never device evidence."""
    checks = row.get("checks", {})
    if not checks:
        return row.get("reason") or "无断言回执"
    groups = []
    for status in ("FAIL", "BLOCKED", "PASS"):
        keys = [f"`{key}`" for key, value in checks.items() if value == status]
        if keys:
            groups.append(f"{LABELS[status]} {'、'.join(keys)}")
    if checks.keys() == DEFAULT_KEYS:
        groups.append("未细分步骤")
    return " · ".join(groups)


def single_assertions(code: str, row: dict) -> str:
    """A paired failure may have replaced the top-level reason in the verdict."""
    if "single" not in row or row.get("checks"):
        return assertions(row)
    status = row["single"]
    detail = f"单机{LABELS[status]} · 无断言回执"
    if status in {"MISSING", "NOT_RUN"}:
        return detail
    return f"{detail} · 原始结果见同批 `results.json` 中的 `{code}`"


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
    if passed:
        generic = sum(
            row["status"] == "PASS" and row.get("checks", {}).keys() == DEFAULT_KEYS
            for row in rows
        )
        lines.append(
            f"通过的 {passed} 项中，{generic} 项单机回执仅列通用断言。"
            "编号通过数不能折算为分端检查点通过数。"
        )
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
            "| 编号 | 单机 | A | B | 双机 | 原因 | 双机入口 | 双端断言 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for code, row in pairs:
            pair = row["paired"]
            sides = pair.get("roles", {})
            roles = " | ".join(
                LABELS[sides[r]["status"]] if r in sides else "—" for r in paired.ROLES
            )
            detail = "<br>".join(
                f"{r} {assertions(sides[r])}" for r in paired.ROLES if r in sides
            )
            lines.append(
                f"| {code} | {LABELS[row['single']]} | {roles} | {LABELS[pair['status']]} | {pair.get('reason', '')} "
                f"| {adapter(pair.get('adapter'), data['identity'])} | {detail or '无双机断言回执'} |"
            )
        lines.append("")
    return lines


def package_links(info: dict) -> list[str]:
    root = f"{REPO}/actions/runs"
    parts = info.get("parts", {})
    available = {
        "DMG": any(
            name.endswith(".dmg") for name in parts.get("clients", {}).get("files", {})
        ),
        "后台包集": any(
            name.endswith(".whl") for name in parts.get("wheels", {}).get("files", {})
        ),
        "iOS": bool(parts.get("ios", {}).get("build")),
    }
    lines = [
        f"- 测试提交 `{info.get('controller', '未选定')}` · 受测提交 `{info.get('sha', '未选定')}`",
        "- 同批产物 · "
        + " · ".join(
            f"{name} {'有记录' if present else '缺记录'}"
            for name, present in available.items()
        ),
        "- 产物记录仅供对包。DMG 原生窗口、CLI GUI 浏览器和 iPhone 真机分别取证。",
    ]
    if info.get("run") and info.get("attempt"):
        lines.append(
            f"- [本次自动验收]({root}/{info['run']}/attempts/{info['attempt']})"
        )
    if info.get("gate") and info.get("gate_attempt"):
        lines.append(
            f"- [dev push gate]({root}/{info['gate']}/attempts/{info['gate_attempt']})"
        )
    if "published" in info:
        doc = info["published"]
        lines.append(f"- [同批公开清单]({doc['manifest']}) · `{doc['sha256']}`")
    installed = info.get("installed", {})
    if installed.get("file") and installed.get("sha256"):
        lines.append(
            f"- 实装 CLI `{installed['file']}` · SHA-256 `{installed['sha256']}`"
        )
        if installed.get("source") and installed["source"] != info.get("sha"):
            lines.append(
                f"- **实装来源与受测提交不符** · 实装来源 `{installed['source']}`"
            )
    else:
        lines.append("- CLI 未实装或缺实装记录")
    for name, part in parts.items():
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
            if filename.endswith((".whl", ".dmg", ".apk", ".exe", ".deb", ".AppImage")):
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
        "### 逐项结果与待复验步骤",
        "",
        "单机入口按登记文件标注。Python 可调用 CLI、后台或浏览器，具体端以脚本和断言为准。"
        "通用断言只区分操作、结果和恢复。未单列的步骤、界面细节和其他端仍需按 "
        f"[#3139 第四节]({REPO}/issues/3139) 与 [#3114 原型]({REPO}/issues/3114) 逐项复验。",
        "",
        "| 编号 | 范围 | 操作 | 自动结论 | 单机入口 | 单机断言回执 |",
        "|---|---|---|---|---|---|",
    ]
    for code, row in entries.items():
        lines.append(
            f"| {code} | {SCOPES[row['scope']]} | {row['name']} | {LABELS[row['status']]} "
            f"| {adapter(row['test'], info)} | {single_assertions(code, row)} |"
        )
    if "team" in entries:
        lines += [
            "",
            "三人协作分开核对入组、问答、撤权恢复和手机接续。"
            "桌面步骤通过后仍需核对 `section-2`、`section-7` 及同批 iPhone 操作。",
        ]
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
    rows = [
        "## 产品日测 · 本人逐项回填",
        "",
        "日期（上海）____　产品主测 ____　独立复验 ____　设备和系统 ____",
        f"E2E {data['e2e']} · 交 RC 手测 {data['verdict']}",
        f"批次 `{info.get('batch', '未取得')}` · CI 装机版本 {info.get('installed', {}).get('version', '未安装')}",
        "产品实装 CLI / DMG / 后台 ____　iOS 真机与 TestFlight 构建号 ____",
        *package_links(info),
        "核对同份 identity.json 中的 CLI、DMG 和手机摘要或构建号。缺包标未测。",
        f"按 [#3139 第四节]({REPO}/issues/3139) 与 [#3114 原型]({REPO}/issues/3114) 分端复验。"
        "对照 summary.md 的实测断言，未列明的端和步骤仍待核验。",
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
        "执行人本人评论，按编号、端和操作记录实测时间、设备与版本、实际结果、脱敏证据、缺陷及复验人。",
        "自动与手测不一致时保留首次失败，另附修复 PR、同批复验记录及仍未验证的步骤。",
        "手测计划 ____　通过 ____　失败 ____　受阻 ____　未测 ____　今日结论 ____",
        "换包重开。17:00 前研发定修复人、期限和复验时间，18:00 前产品主测本人确认实际结果，在 #3139 贴日测单链接。",
    ]
    return "\n".join(rows) + "\n"
