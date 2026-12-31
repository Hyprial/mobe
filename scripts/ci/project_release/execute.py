"""Run registered adapters once each with isolated user state and no Actions token.

Scripts receive a bounded request and must return exactly one result per selected
ID. Returning zero alone, stale results, partial assertions, TAP skips or
non-success exits cannot turn the product report green. No raw test output,
account data, screenshots, issuer URLs or exception messages are uploaded.
"""

from __future__ import annotations

from collections import defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

from .catalog import Case, ROOT, unique
from . import device_lab, fixtures, paired

WORKERS = 4
HEARTBEAT = 60

SKIP = re.compile(
    rb"(?i)\b(?:not[_ -]?run|skipped|xfail(?:ed)?|xpass(?:ed)?|todo)\b|#\s*skip\b"
)


def decode(output: Path, job: dict) -> dict:
    if not output.is_file() or output.is_symlink() or output.stat().st_size > 1_000_000:
        raise ValueError("missing evidence")
    response = json.loads(output.read_text(encoding="utf-8"), object_pairs_hook=unique)
    expected = {"token", "sha", "batch", "results"}
    if "pair" in job and isinstance(response, dict) and "pair" in response:
        expected.add("pair")
    if not isinstance(response, dict) or set(response) != expected:
        raise ValueError("unexpected response")
    if any(response[k] != job[k] for k in ("token", "sha", "batch")):
        raise ValueError("stale or mixed-batch evidence")
    if (
        not isinstance(response["results"], dict)
        or response["results"].keys() != job["cases"].keys()
    ):
        raise ValueError("missing or unrequested result")
    rows = {}
    for code, checks in response["results"].items():
        if not isinstance(checks, dict) or set(checks) != set(job["cases"][code]):
            raise ValueError("missing or unrequested assertion")
        if any(val not in ("PASS", "FAIL", "BLOCKED") for val in checks.values()):
            raise ValueError("unknown assertion status")
        result = (
            "FAIL"
            if "FAIL" in checks.values()
            else "BLOCKED"
            if "BLOCKED" in checks.values()
            else "PASS"
        )
        rows[code] = {"status": result, "checks": checks}
        if "pair" in job:
            witness = paired.validated_witness(response.get("pair"), job["pair"])
            if witness is not None:
                rows[code]["witness"] = witness
            elif result == "PASS":
                raise ValueError("paired pass requires correlated evidence")
            elif result == "BLOCKED":
                reason = paired.reason(response.get("pair"), job["pair"])
                if reason:
                    rows[code]["reason"] = reason
    return rows


def python_executable() -> str:
    return str(ROOT / ".venv/bin/python")


class _WorkspaceError(OSError):
    """A validated failure remains a failure even when cleanup also fails."""

    def __init__(self, rows: dict):
        super().__init__("temporary storage setup or cleanup failed")
        self.failures = {k: v for k, v in rows.items() if v["status"] == "FAIL"}


@contextmanager
def _workspace():
    validated = {}
    try:
        with tempfile.TemporaryDirectory(prefix="product-") as directory:
            yield Path(directory), validated
    except OSError:
        raise _WorkspaceError(validated) from None


def _provider_stop(path: str, cases: list[Case], log: Path, reason: str) -> str:
    """Only name a registered single-case stage. Never copy output from the adapter."""
    adapters = {"F19.04": "agent-directory.mjs", "F19.06": "service-origin.mjs"}
    if len(cases) != 1 or cases[0].issue != 3180 or cases[0].code not in adapters:
        return reason
    code = cases[0].code
    if cases[0].test != path or path != f"gui/tests/acceptance/product/{adapters[code]}":
        return reason
    stages = {
        b"identities": "独立账号与组织",
        b"exposure": "服务授权准备",
        b"targets": "组织名录同步",
        b"browser": "隔离浏览器启动",
        b"cleanup": "隔离环境清理",
    }
    if code == "F19.04":
        stages.update({
            b"directory": "管理组织名录",
            b"recipient": "已授权成员查看名录",
            b"observer": "未授权成员查看名录",
            b"retention": "移除名录后核对原会话与授权",
        })
    else:
        stages.update({
            b"namesakes": "核对同名服务",
            b"delivery": "同名服务定向送达",
            b"provider-left": "提供者退出后原会话",
        })
    marker = b"provider-check "
    result = reason
    try:
        if log.is_file() and not log.is_symlink():
            with log.open("rb") as stream:
                for line in stream:
                    if line.startswith(marker) and line.endswith(b"\n"):
                        stage = stages.get(line[len(marker):-1].removesuffix(b"\r"))
                        if stage:
                            result = f"{reason} · {stage}"
    except OSError:
        return reason
    return result


def run_file(
    path: str,
    cases: list[Case],
    sha: str,
    batch: str,
    work: Path,
    timeout: int = 900,
    *,
    pair: dict | None = None,
) -> dict:
    def blocked(reason: str) -> dict:
        return {c.code: {"status": "BLOCKED", "reason": reason} for c in cases}

    job = {
        "token": secrets.token_hex(16),
        "sha": sha,
        "batch": batch,
        "cases": {c.code: list(c.checks) for c in cases},
    }
    if pair is not None:
        job["pair"] = pair
    with _workspace() as (root, validated):
        scratch = root / "tmp"
        scratch.mkdir(mode=0o700)
        output = root / "results.json"
        binary = ROOT / ".venv/bin"
        env = {
            k: os.environ[k]
            for k in ("PATH", "MOBE_BROWSER_EXECUTABLE", "LANG")
            if k in os.environ
        }
        env.update(
            {
                "PATH": f"{binary}{os.pathsep}{env['PATH']}",
                "HOME": str(root),
                "TMPDIR": str(scratch),
                "MOBE_PRODUCT_REQUEST": json.dumps(job),
                "MOBE_PRODUCT_RESULTS": str(output),
                "MOBE_PRODUCT_PACKAGES": str(work),
                "MOBE_BIN": str(binary / "mobe"),
                "MOBE_NETWORK_ISOLATED": "1",
                "MOBE_SERVICE_AUTOINSTALL": "0",
                "MOBE_DAEMON_AUTOSTART": "0",
                "CI": "true",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        relay = work / "test-tools" / "mobe-tailcat-labrelay"
        if (
            pair is None
            and relay.is_file()
            and not relay.is_symlink()
            and os.access(relay, os.X_OK)
        ):
            env.update(fixtures.go_cache(work))
            env["MOBE_TAILCAT_LABRELAY"] = str(relay)
        if pair is not None:
            try:
                lab = device_lab.locate(work, pair, cases[0].code)
            except (OSError, KeyError, TypeError, ValueError):
                return blocked("device")
            env["MOBE_PRODUCT_DEVICE_ROOT"] = str(lab)
        executable = python_executable() if path.endswith(".py") else "node"
        log = root / "output.log"
        try:
            with log.open("wb") as sink:
                proc = subprocess.run(
                    [executable, path],
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=sink,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                )
            if proc.returncode != 0:
                return blocked(_provider_stop(path, cases, log, f"exit {proc.returncode}"))
            with log.open("rb") as stream:
                if any(SKIP.search(line) for line in stream):
                    return blocked("skipped or not run")
            validated.update(decode(output, job))
            return validated
        except subprocess.TimeoutExpired:
            return blocked(_provider_stop(path, cases, log, "timeout"))
        except (OSError, TypeError, ValueError, KeyError):
            return blocked("invalid or missing evidence")


def _checkpoint(folder: Path, name: str, data: dict) -> None:
    temporary = folder / (name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(folder / name)


def run(cases: list[Case], sha: str, batch: str, work: Path) -> None:
    """Run each ordinary adapter once. Only the coordinator updates reports.

    After a storage error, drain submitted work without starting any more
    scripts on the host or marking the batch complete.
    """
    groups = defaultdict(list)
    for case in cases:
        if case.scope != "deferred" and case.test:
            groups[case.test].append(case)
    ordinary = [c for c in cases if c.scope not in {"deferred", "team"}]
    mapped = sum(bool(c.test) for c in ordinary)
    team = next((c.test for c in cases if c.scope == "team"), None)
    todo = deque(sorted(groups.items(), key=lambda item: item[0] != team))
    total = len(todo)
    active = {}
    results = {}
    scripts = []
    start = time.monotonic()
    print(
        f"Single-host scripts: {total}, workers: {min(total, WORKERS)}, "
        f"mapped product IDs: {mapped}/{len(ordinary)}, team: {team or 'none'}",
        flush=True,
    )

    def checkpoint():
        ordered = {c.code: results[c.code] for c in cases if c.code in results}
        _checkpoint(work / "report", "results.json", ordered)
        _checkpoint(
            work / "report",
            "timings.json",
            {
                "sha": sha,
                "batch": batch,
                "workers": min(total, WORKERS),
                "total": total,
                "mapped_ids": mapped,
                "required_ids": len(ordinary),
                "scripts": scripts,
                "seconds": round(time.monotonic() - start, 2),
            },
        )

    checkpoint()
    ping = start + HEARTBEAT
    storage_failed = False
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while todo or active:
            while todo and len(active) < WORKERS:
                path, items = todo.popleft()
                ids = [c.code for c in items]
                print(
                    f"Starting {total - len(todo)}/{total} {path} {','.join(ids)}",
                    flush=True,
                )
                started = time.monotonic()
                future = pool.submit(run_file, path, items, sha, batch, work)
                active[future] = (path, ids, started)
            done, _ = wait(
                active,
                timeout=max(0, ping - time.monotonic()),
                return_when=FIRST_COMPLETED,
            )
            now = time.monotonic()
            for future in done:
                path, ids, started = active.pop(future)
                try:
                    rows = future.result()
                except OSError as error:
                    storage_failed = True
                    todo.clear()
                    reason = "temporary storage setup or cleanup failed"
                    rows = {
                        code: {"status": "BLOCKED", "reason": reason} for code in ids
                    }
                    if isinstance(error, _WorkspaceError):
                        rows.update(error.failures)
                    print(f"::error::{path} {reason}", flush=True)
                statuses = {code: row["status"] for code, row in rows.items()}
                elapsed = round(now - started, 2)
                results.update(rows)
                scripts.append({"path": path, "seconds": elapsed, "results": statuses})
                checkpoint()
                detail = " ".join(f"{k}={v}" for k, v in statuses.items())
                print(
                    f"Finished {len(scripts)}/{total} {path} {elapsed}s {detail}",
                    flush=True,
                )
            if active and (not done or now >= ping):
                running = " | ".join(
                    f"{path} {','.join(ids)} {int(now - since)}s"
                    for path, ids, since in active.values()
                )
                print(
                    f"{len(scripts)}/{total} finished, running: {running}", flush=True
                )
                ping = now + HEARTBEAT
    if storage_failed:
        raise OSError("incomplete single-host run")
