"""Workflow steps for two independent hosts and the single final report.

Only a trusted dev checkout can plan, install and collect these jobs. Fetch and
rendezvous use a read-only, step-scoped token. The tests never receive it.
Artifacts are scoped to a single run attempt. Rerun the entire workflow to
produce a new batch; do not combine individual job retries across attempts.

Targeted module runs can check both installations before the first adapter
lands. Daily runs reserve two Macs only for registered work. A job can fail
after uploading a receipt, so a failed matrix retains failures but no passes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import zipfile

from . import __main__ as cli
from . import catalog, execute, packages, paired, sessions, source


def selected(info: dict) -> list[catalog.Case]:
    return [c for c in catalog.load(info["suite"]) if c.pair_test]


def validate(info: dict) -> None:
    job = (
        os.environ["GITHUB_RUN_ID"],
        os.environ["GITHUB_RUN_ATTEMPT"],
        os.environ["GITHUB_SHA"],
    )
    if job != (info["run"], info["attempt"], info["controller"]):
        raise ValueError("different run, attempt or controller")
    if info["catalog"] != catalog.digest(catalog.SOURCE):
        raise ValueError("different catalog")
    body = {k: info[k] for k in ("sha", "track", "parts", "installed")}
    if (
        info["batch"]
        != hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    ):
        raise ValueError("different package batch")
    if not info.get("gate") or info["installed"]["source"] != info["sha"]:
        raise ValueError("unverified install")


def stage(work: Path) -> None:
    folder = work / "report"
    info = cli.read(folder / "identity.json")
    validate(info)
    if info["suite"] == "all":
        info["local_sessions"] = sessions.probe(work)
        cli.save(folder / "identity.json", info)
        print("E2E-033 local three-session environment", info["local_sessions"])
    cases = catalog.load(info["suite"])
    diagnostics = info["suite"] != "all" and any(
        c.code in catalog.PAIRED for c in cases
    )
    if not diagnostics and not any(c.pair_test for c in cases):
        return
    evidence = folder / "results.json"
    if catalog.digest(evidence) != (work / "finished").read_text():
        raise ValueError("incomplete single-host evidence")
    plan = work / "handoff.json"
    cli.save(plan, {"identity": info, "single": cli.read(evidence)})
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        print("digest=" + catalog.digest(plan), file=out)


def read_plan(work: Path) -> dict:
    path = work / "handoff.json"
    if catalog.digest(path) != os.environ["PAIR_PLAN_DIGEST"]:
        raise ValueError("different handoff")
    data = cli.read(path)
    validate(data["identity"])
    return data


def role() -> str:
    current = os.environ["PAIR_ROLE"]
    if current not in paired.ROLES:
        raise ValueError("invalid pair role")
    return current


def rendezvous(info: dict, timeout: int = 600) -> None:
    """Do not start an operation while the other VM is still provisioning."""
    names = {"Product device " + r for r in paired.ROLES}
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = source.api(
            f"actions/runs/{info['run']}/attempts/{info['attempt']}/jobs?per_page=100"
        )
        peers = [j for j in result["jobs"] if j["name"] in names]
        if any(
            j.get("conclusion") in ("failure", "cancelled", "timed_out") for j in peers
        ):
            raise ValueError("peer unavailable")
        ready = {
            j["name"]
            for j in peers
            if any(
                s["name"] == "Verify paired installation"
                and s.get("conclusion") == "success"
                for s in j.get("steps", [])
            )
        }
        if len(peers) == 2 and ready == names:
            return
        time.sleep(5)
    raise TimeoutError("peer not ready")


def installed(work: Path, info: dict) -> None:
    actual = packages.install(work, info)
    if actual != info["installed"]:
        raise ValueError("second install does not match")
    cli.save(work / "installed.json", actual)


def worker(work: Path, info: dict) -> None:
    current = role()
    if cli.read(work / "installed.json") != info["installed"]:
        raise ValueError("missing local install")
    cases = {}
    for case in selected(info):
        invocation = paired.request(info, case.code, current)
        start = time.time_ns()
        row = execute.run_file(
            case.pair_test, [case], info["sha"], info["batch"], work, pair=invocation
        )[case.code]
        cases[case.code] = {
            **row,
            "session": invocation["session"],
            "started": start,
            "ended": time.time_ns(),
        }
    validate(info)
    cli.save(
        work / "receipt.json",
        {"identity": paired.binding(info, current), "cases": cases},
    )


def collect(work: Path, data: dict) -> int:
    folder = work / "report"
    folder.mkdir(exist_ok=True)
    info = data["identity"]
    cli.save(folder / "identity.json", info)
    cli.save(folder / "results.json", data["single"])
    shutil.copyfile(catalog.SOURCE, folder / "product-cases.json")
    devices = {}
    for side in paired.ROLES:
        name = f"device-{info['run']}-{info['attempt']}-{side}"
        file = work / "receipts" / name / "receipt.json"
        if (
            file.is_file()
            and not file.is_symlink()
            and file.stat().st_size <= 1_000_000
        ):
            try:
                devices[side] = cli.read(file)
            except (ValueError, OSError):
                print(f"::warning::unreadable device {side} receipt")
    if os.environ.get("PAIR_JOBS_RESULT") == "success":
        (work / "finished").write_text(catalog.digest(folder / "results.json"))
    else:
        for job in devices.values():
            if isinstance(job, dict) and isinstance(job.get("cases"), dict):
                job["cases"] = {
                    code: item
                    for code, item in job["cases"].items()
                    if isinstance(item, dict) and item.get("status") == "FAIL"
                }
    return cli.summarize(work, devices=devices)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "step", choices=("stage", "fetch", "install", "wait", "run", "collect")
    )
    step = parser.parse_args().step
    work = Path(os.environ["RUNNER_TEMP"]) / "product-release"
    try:
        if step == "stage":
            stage(work)
            return 0
        data = read_plan(work)
        info = data["identity"]
        if step == "fetch":
            packages.paired_wheel(work, info)
        elif step == "install":
            installed(work, info)
        elif step == "wait":
            rendezvous(info)
        elif step == "run":
            worker(work, info)
        else:
            return collect(work, data)
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as error:
        print(f"::error::paired {step} blocked ({type(error).__name__})")
        if step == "collect":
            folder = work / "report"
            folder.mkdir(exist_ok=True, parents=True)
            cli.save(
                folder / "verdict.json",
                {
                    "verdict": "BLOCKED",
                    "reason": "invalid or incomplete device evidence",
                },
            )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
