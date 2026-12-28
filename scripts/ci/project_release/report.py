"""Report product coverage separately from actual passes and release eligibility."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .catalog import Case
from .execute import STATUSES

LABELS = {"PASS": "通过", "FAIL": "失败", "BLOCKED": "受阻", "MISSING": "缺测试"}


def evaluate(cases: list[Case], results: dict, identity: dict, finished: bool) -> dict:
    entries = {}
    blockers = []
    if not finished:
        blockers.append("流程未完整执行")
    if set(results) - {c.code for c in cases if c.test}:
        raise ValueError("unexpected results")
    for c in cases:
        result = results.get(c.code, {"status": "BLOCKED" if c.test else "MISSING"})
        status = result["status"]
        if (
            status not in STATUSES
            or status == "PASS"
            and (not c.test or result.get("checks") != dict.fromkeys(c.checks, "PASS"))
        ):
            raise ValueError("inconsistent product evidence")
        entries[c.code] = {"issue": c.issue, "name": c.name, "test": c.test, **result}
    if not entries or any(row["status"] != "PASS" for row in entries.values()):
        blockers.append("存在未通过的操作")
    if (
        not identity.get("gate")
        or not identity.get("installed")
        or not identity.get("batch")
        or (identity["installed"]["source"] != identity.get("sha"))
    ):
        blockers.append("缺目标提交检查或实装证明")
    e2e = "BLOCKED" if blockers else "PASS"
    if identity.get("suite") != "all" or "team" not in entries:
        blockers.append("单组仅供诊断")
    if (
        identity.get("track") != "stable"
        or identity.get("version") != "0.5.7"
        or not ({"clients", "wheels", "ios"} <= identity.get("parts", {}).keys())
    ):
        blockers.append("缺 0.5.7 同批正式候选包")
    return {
        "identity": identity,
        "blockers": blockers,
        "cases": entries,
        "e2e": e2e,
        "verdict": "BLOCKED" if blockers else "READY_FOR_MANUAL_TEST",
    }


def counts(rows: list[dict]) -> str:
    totals = Counter(row["status"] for row in rows)
    columns = [
        len(rows),
        sum(bool(row["test"]) for row in rows),
        *(totals[k] for k in STATUSES),
    ]
    return " | ".join(map(str, columns))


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
        "登记脚本不表示通过。三人协作单列。",
        "",
        "| 模块 | 约定 | 已接测试 | 通过 | 失败 | 受阻 | 缺测试 |",
        "|---|---:|---:|---:|---:|---:|---:|",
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
        "| 编号 | 操作 | 结论 | 失败或受阻的步骤 |",
        "|---|---|---|---|",
    ]
    for code, row in entries.items():
        bad = [f"{k} {v}" for k, v in row.get("checks", {}).items() if v != "PASS"]
        lines.append(
            f"| {code} | {row['name']} | {LABELS[row['status']]} | {row.get('reason') or ', '.join(bad)} |"
        )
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
    ]
    if "batch" not in info:
        rows += ["未取得可验批次。只登记未测原因、责任人和下一次复验时间。", ""]
    if data["blockers"]:
        rows += ["仅供探索，不能作为 RC 手测签收。", ""]
    for task in inventory["daily"]:
        ids = " ".join(task["ids"]) or "本次变更"
        rows.append(f"- [ ] `{ids}` {task['action']}")
    rows += [
        "",
        "执行人本人评论，逐项给出编号、实测时间、设备与版本、实际结果、脱敏证据、缺陷及复验人。",
        "换包重开。17:00 研发定修复人，18:00 产品本人写通过、失败、未测项和结论，在 #3139 贴日测单链接。",
    ]
    return "\n".join(rows) + "\n"
