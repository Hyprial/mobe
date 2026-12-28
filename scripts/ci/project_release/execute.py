"""Run registered adapters once each with isolated user state and no Actions token.

Scripts receive a bounded request and must return exactly one result per selected
ID. Returning zero alone, stale results, partial assertions, TAP skips or
non-success exits cannot turn the product report green. No raw test output,
account data, screenshots, issuer URLs or exception messages are uploaded.
"""

from __future__ import annotations

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from .catalog import Case, ROOT, unique

SKIP = re.compile(
    rb"(?i)\b(?:not[_ -]?run|skipped|xfail(?:ed)?|xpass(?:ed)?|todo)\b|#\s*skip\b"
)
STATUSES = ("PASS", "FAIL", "BLOCKED", "MISSING")


def decode(output: Path, job: dict) -> dict:
    if not output.is_file() or output.is_symlink() or output.stat().st_size > 1_000_000:
        raise ValueError("missing evidence")
    response = json.loads(output.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(response, dict) or set(response) != {
        "token",
        "sha",
        "batch",
        "results",
    }:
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
    return rows


def python_executable() -> str:
    return str(ROOT / ".venv/bin/python")


def run_file(
    path: str, cases: list[Case], sha: str, batch: str, work: Path, timeout: int = 900
) -> dict:
    def blocked(reason: str) -> dict:
        return {c.code: {"status": "BLOCKED", "reason": reason} for c in cases}

    job = {
        "token": secrets.token_hex(16),
        "sha": sha,
        "batch": batch,
        "cases": {c.code: list(c.checks) for c in cases},
    }
    with tempfile.TemporaryDirectory(prefix="product-") as directory:
        root = Path(directory)
        output = root / "results.json"
        binary = ROOT / ".venv/bin"
        env = {
            k: os.environ[k]
            for k in ("PATH", "TMPDIR", "MOBE_BROWSER_EXECUTABLE", "LANG")
            if k in os.environ
        }
        env.update(
            {
                "PATH": f"{binary}{os.pathsep}{env['PATH']}",
                "HOME": directory,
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
                return blocked(f"exit {proc.returncode}")
            with log.open("rb") as stream:
                if any(SKIP.search(line) for line in stream):
                    return blocked("skipped or not run")
            return decode(output, job)
        except subprocess.TimeoutExpired:
            return blocked("timeout")
        except (OSError, TypeError, ValueError, KeyError):
            return blocked("invalid or missing evidence")


def run(cases: list[Case], sha: str, batch: str, work: Path) -> None:
    groups = defaultdict(list)
    for case in cases:
        if case.test:
            groups[case.test].append(case)
    results = {}
    out = work / "report" / "results.json"
    for path, items in groups.items():
        print(f"Testing {path} ({len(items)})", flush=True)
        results.update(run_file(path, items, sha, batch, work))
        out.write_text(json.dumps(results, indent=2))
    if not groups:
        out.write_text("{}")
