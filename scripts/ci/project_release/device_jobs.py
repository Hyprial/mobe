"""Workflow steps for two independent hosts and the single final report.

Only a trusted dev checkout can plan, install and collect these jobs. Fetch and
rendezvous use a read-only, step-scoped token. The tests never receive it.
Artifacts are scoped to a single run attempt. Rerun the entire workflow to
produce a new batch; do not combine individual job retries across attempts.

Targeted module runs can check both installations before the first adapter
lands. Daily runs dispatch the pair only for registered work. A job can fail
during key cleanup. Signal uploads only after validating and writing the
receipt. A failed matrix retains failures but no passes.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import time
import zipfile

from . import __main__ as cli
from . import catalog, execute, managed, packages, paired, sessions, source
from .lab import entry


def selected(info: dict) -> list[catalog.Case]:
    return [
        case
        for case in catalog.load(info["suite"])
        if case.pair_test and (not info.get("managed") or case.code in entry.DESKTOP)
    ]


def lab_active(info: dict) -> bool:
    """An explicit desktop module can check its environment before an adapter lands."""
    return any(
        entry.enabled(case.code) and (case.pair_test or info["suite"] != "all")
        for case in catalog.load(info["suite"])
    )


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
    if info.get("managed", False) is not managed.requested():
        raise ValueError("wrong pair mode")
    if info.get("managed"):
        managed.check_dispatch()
        managed.check_selection(info["suite"], info["sha"])
    if info["batch"] != packages.batch(info):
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
        if managed.daily() and (
            not info.get("managed") or not managed.available(starting=False)
        ):
            info["pair_unavailable"] = (
                "双机预留已过期"
                if info.get("managed")
                else "双机未就绪，或同批提交和安装包未获准入"
            )
            cli.save(folder / "identity.json", info)
            print("::warning::" + info["pair_unavailable"])
            return
    cases = catalog.load(info["suite"])
    diagnostics = info["suite"] != "all" and any(
        c.code in catalog.PAIRED for c in cases
    )
    if not diagnostics and not selected(info):
        return
    evidence = folder / "results.json"
    if catalog.digest(evidence) != (work / "finished").read_text():
        raise ValueError("incomplete single-host evidence")
    plan = work / "handoff.json"
    cli.save(plan, {"identity": info, "single": cli.read(evidence)})
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        if info.get("managed"):
            print("managed=true", file=out)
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


def rendezvous(info: dict, timeout: int = 600, *, lab: bool = False) -> None:
    """Do not start an operation while the other VM is still provisioning."""
    group = "managed" if info.get("managed") else "devices"
    names = {f"{group} ({r})" for r in paired.ROLES}
    required = {"Verify paired installation"}
    if lab:
        required.add("Publish public lab identity")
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
            if required
            <= {
                s["name"]
                for s in j.get("steps", [])
                if s.get("conclusion") == "success"
            }
        }
        if len(peers) == 2 and ready == names:
            return
        time.sleep(5)
    raise TimeoutError("peer not ready")


def installed(work: Path, info: dict) -> None:
    if info.get("managed"):
        native = managed.target(role())
        expected = packages.native_wheel(info, native)
        actual = packages.install(work, info, target=native)
    else:
        expected = info["installed"]
        actual = packages.install(work, info)
    if actual != expected:
        raise ValueError("second install does not match")
    cli.save(work / "installed.json", actual)


def run_case(work, info, current, case, tls, pending=None):
    """Keep the original adapter path for manually provided, validated devices."""

    def launch():
        invocation = paired.request(info, case.code, current)
        start = time.time_ns()
        row = execute.run_file(
            case.pair_test, [case], info["sha"], info["batch"], work, pair=invocation
        )[case.code]
        return {**row, "started": start, "ended": time.time_ns()}

    if entry.enabled(case.code):
        row = entry.run(work, info, current, case.code, launch, tls, pending)
    else:
        row = launch()
        location = work / "device-lab" / paired.session(info, case.code) / current
        if (
            row.get("status") == "BLOCKED"
            and row.get("reason") == "device"
            and not os.path.lexists(location)
        ):
            row["reason"] = "phone" if case.code in paired.WITH_PHONE else "relay"
    return {**row, "session": paired.session(info, case.code)}


def worker(work: Path, info: dict) -> bool:
    current = role()
    native = managed.target(current) if info.get("managed") else None
    proof = paired.binding(info, current, native)
    if cli.read(work / "installed.json") != proof["installed"]:
        raise ValueError("missing local install")
    plan = selected(info)
    active = lab_active(info)
    tls = entry.trust(work, info, current) if active else None
    pending: set[str] = set()
    if active and not plan:
        entry.probe(work, info, current, tls, pending)
    cases = {}
    for case in plan:
        if pending:
            break
        cases[case.code] = run_case(work, info, current, case, tls, pending)
    validate(info)
    cli.save(
        work / "receipt.json",
        {"identity": proof, "cases": cases},
    )
    return not pending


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
        "step",
        choices=("stage", "fetch", "install", "register", "wait", "run", "collect"),
    )
    step = parser.parse_args().step
    work = Path(os.environ["RUNNER_TEMP"]) / "product-release"
    try:
        if step == "stage":
            stage(work)
            return 0
        data = read_plan(work)
        info = data["identity"]
        if step != "collect" and info.get("managed"):
            if os.environ.get(entry.ENDPOINT) != managed.endpoint():
                raise ValueError("managed device requires its local mapping")
        if step == "fetch":
            native = managed.target(role()) if info.get("managed") else None
            packages.paired_wheel(work, info, target=native)
        elif step == "install":
            installed(work, info)
        elif step == "register":
            if lab_active(info):
                entry.register(work, info, role())
                with Path(os.environ["GITHUB_OUTPUT"]).open(
                    "a", encoding="utf-8"
                ) as out:
                    print("active=true", file=out)
        elif step == "wait":
            active = lab_active(info)
            rendezvous(info, lab=active)
            if active:
                entry.fetch_peer(work, info, role())
        elif step == "run":
            stopped = worker(work, info)
            if output := os.environ.get("GITHUB_OUTPUT"):
                with Path(output).open("a", encoding="utf-8") as out:
                    print("receipt=true", file=out)
            if not stopped:
                print("::error::device shutdown unconfirmed, further setup stopped")
                return 1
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
