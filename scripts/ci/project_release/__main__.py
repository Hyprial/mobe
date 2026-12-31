"""Read-only acceptance steps. Only plan has access to the workflow token.

The controller and its catalog stay fixed at github.sha. Packages are verified
against the selected target commit. A failed setup or interrupted suite leaves
an explicit incomplete report, even when no adapter could run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
from urllib.error import URLError
import zipfile

from . import catalog, execute, fixtures, managed, packages, report, source


def save(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def read(path: Path) -> dict:
    return json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=catalog.unique
    )


def plan(work: Path) -> None:
    folder = work / "report"
    folder.mkdir(parents=True)
    suite = os.environ.get("PRODUCT_SUITE") or "all"
    catalog.load(suite)
    shutil.copyfile(catalog.SOURCE, folder / "product-cases.json")
    info = {
        "catalog": catalog.digest(catalog.SOURCE),
        "suite": suite,
        "run": os.environ["GITHUB_RUN_ID"],
        "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    }
    save(folder / "identity.json", info)
    requested = os.environ.get("TARGET_SHA", "")
    if managed.requested():
        managed.check_dispatch()
        managed.check_selection(suite, requested)
        info["managed"] = True
    info.update(source.select_target(os.environ["GITHUB_SHA"], requested))
    save(folder / "identity.json", info)
    refs = source.parse_manifest(os.environ.get("PRODUCT_MANIFEST", ""))
    if info.get("managed") and managed.daily():
        if refs:
            raise ValueError("scheduled pair cannot accept a supplied manifest")
        if pin := os.environ.get("PAIR_PUBLICATION"):
            refs = source.daily_manifest(info["sha"], info["version"])
            if not refs or refs["pointer"]["sha256"] != pin:
                raise ValueError("daily publication changed after admission")
    if info.get("managed") and not refs:
        refs = {"track": "diagnostic"}
    if refs and not requested:
        raise ValueError("pin the full dev commit when supplying a manifest")
    if not requested and suite == "all":
        try:
            refs = source.daily_manifest(info["sha"], info["version"])
        except (URLError, TimeoutError):
            print(
                "Daily package pointer unavailable. Only diagnostic results are possible."
            )
    go = ""
    if not refs or suite in {"3178", "3179"}:
        path = "sidecar/mobe-tailcat/go.mod"
        mod = (
            (catalog.ROOT / path).read_text(encoding="utf-8")
            if refs
            else source.git("show", f"{info['sha']}:{path}")
        )
        match = re.search(r"^go ([0-9]+[.][0-9]+(?:[.][0-9]+)?)$", mod, re.MULTILINE)
        if not match:
            raise ValueError("missing target Go version")
        go = match[1]
    if refs:
        info.update(packages.acquire(work, info, refs))
    else:
        source.git(
            "worktree",
            "add",
            "--detach",
            str(work.parent / "product-source"),
            info["sha"],
        )
        info.update(
            track="diagnostic",
            parts={},
            package_version=f"{info['version']}+g{info['sha'][:7]}",
        )
    save(folder / "identity.json", info)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        print(
            f"sha={info['sha']}",
            f"build={str(not refs).lower()}",
            f"go={go}",
            sep="\n",
            file=out,
        )


def install(work: Path) -> None:
    state = work / "report/identity.json"
    info = read(state)
    info["installed"] = packages.install(work, info)
    info["batch"] = packages.batch(info)
    save(state, info)
    fixtures.prepare(work, info["suite"])


def single_summary(timings: dict, summary: Path) -> None:
    rows = sorted(timings["scripts"], key=lambda row: row["seconds"], reverse=True)
    with summary.open("a", encoding="utf-8") as stream:
        print(
            f"## 单机脚本 {len(rows)}/{timings['total']} · {timings['workers']} 路并行"
            f" · {timings['seconds']} 秒",
            f"单机脚本已登记 {timings['mapped_ids']}/{timings['required_ids']} 个产品编号。"
            "三人协作 team 单独统计。",
            "仅列出耗时最长的十个脚本。全部明细见 `product-single` 的 `timings.json`。"
            "双机与最终验收结论请看同次 `project-release` 报告。",
            "| 脚本 | 秒 | 编号与单机结果 |\n|---|---:|---|",
            sep="\n\n",
            file=stream,
        )
        for row in rows[:10]:
            detail = " ".join(f"{code}={value}" for code, value in row["results"].items())
            print(f"| `{row['path']}` | {row['seconds']} | {detail} |", file=stream)


def run(work: Path) -> None:
    (work / "finished").unlink(missing_ok=True)
    state = work / "report/identity.json"
    info = read(state)
    if catalog.digest(catalog.SOURCE) != info["catalog"]:
        raise ValueError("inventory changed")
    execute.run(catalog.load(info["suite"]), info["sha"], info["batch"], work)
    if read(state) != info or catalog.digest(catalog.SOURCE) != info["catalog"]:
        raise ValueError("identity or inventory changed during execution")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        single_summary(read(work / "report/timings.json"), Path(summary))
    (work / "finished").write_text(catalog.digest(work / "report/results.json"))


def status_code(data: dict) -> int:
    """Daily E2E may go green before the release owner selects formal builds."""
    info = data["identity"]
    if data["e2e"] != "PASS":
        return 1
    if info.get("track") in ("internal", "diagnostic") or info.get("suite") != "all":
        return 0
    return int(data["verdict"] != "READY_FOR_MANUAL_TEST")


def summarize(work: Path, *, devices: dict | None = None) -> int:
    folder = work / "report"
    folder.mkdir(parents=True, exist_ok=True)
    state, evidence, done = (
        folder / "identity.json",
        folder / "results.json",
        work / "finished",
    )
    info = read(state) if state.exists() else {}
    cases = catalog.load(info.get("suite", "all"))
    finished = (
        evidence.is_file()
        and done.is_file()
        and done.read_text() == catalog.digest(evidence)
        and info.get("catalog") == catalog.digest(catalog.SOURCE)
    )
    data = report.evaluate(
        cases,
        read(evidence) if evidence.exists() else {},
        info,
        finished,
        devices=devices,
    )
    report.write(data, folder, Path(os.environ["GITHUB_STEP_SUMMARY"]))
    if info.get("suite") == "all":
        daily = report.daily(data, read(folder / "product-cases.json"))
        (folder / "daily.md").write_text(daily, encoding="utf-8")
    print("E2E", data["e2e"], "RC", data["verdict"], *data["blockers"])
    return status_code(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("plan", "install", "run", "report"))
    step = parser.parse_args().step
    work = Path(os.environ["RUNNER_TEMP"]) / "product-release"
    try:
        if step == "report":
            return summarize(work)
        {"plan": plan, "install": install, "run": run}[step](work)
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        print(f"::error::project-release {step} failed ({reason})")
        if step == "report":
            folder = work / "report"
            folder.mkdir(parents=True, exist_ok=True)
            save(
                folder / "verdict.json",
                {"verdict": "BLOCKED", "reason": "invalid inventory or evidence"},
            )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
