#!/usr/bin/env python3
# Controlled Windows/Linux diagnostic and persistence trial for 0.5.6.2
# organization data and daemon startup (slices/windows-org-start.md).
#
# Runs independent isolated homes in one run so one failure never aborts the
# others, isolating hypotheses:
#   case1_fresh_init: fresh empty home, `mobe init --json`, no synthetic
#     identity, no wiring.
#   case2_identity_default_mkdir_no_wiring: synthetic identity with default
#     mkdir() (exact fe9fd95398 home), no sitecustomize wiring.
#   case3_identity_default_mkdir_with_wiring: same as case2 + sitecustomize
#     wiring (differs only in wiring).
#   case4_short_root_with_wiring: same as case3 under a very short root path
#     (e.g. D:\t\c4 on Windows, /tmp/mt4 on Linux).
#   case2b_identity_private_mkdir_no_wiring: synthetic identity with
#     secure_private_directory(mode=0o700) on home/state, no wiring (isolates
#     Windows inherited DACL unsafe-acl refusal).
#   case3b_identity_private_mkdir_with_wiring: same as case2b + sitecustomize
#     wiring; if daemon starts, runs `mobe org create`, `mobe org list`, stop,
#     removes wiring, restarts stock 0.5.6.2, verifies `mobe org list` and
#     SQLite table counts/digests.
#   case5_org_data_without_wiring_fallback: if case3b did not create+readback
#     org data while case2 or case2b could start stock 0.5.6.2, creates one org
#     in-process via 0.5.6.2's DaemonApplication + registry_claim_fixture (no
#     sitecustomize) and then starts 100% stock 0.5.6.2 to read it back.
#   case6_public_internal_start: installs current public `internal` wheel into
#     a separate isolated tool root and tests starting it on copies of the
#     prepared homes (without wiring) to compare 0.5.6.2 vs internal.
#
# Public-repo safety: captures every subprocess and prints only one sanitized
# JSON summary (verdicts, error codes, integer exit codes, exception class
# names, relative `mobe/<file>.py:<line>` frames, row counts, SHA-256 digests).
"""Controlled 0.5.6.2 org-data and daemon-start diagnostic trial."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import sys
import tempfile
from typing import Any

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from org_data_trial_diag import (  # noqa: E402
    BASELINE_TAG,
    BASELINE_VERSION,
    CmdResult,
    DEFAULT_INSTALL_BASE,
    DEFAULT_ORG_NAME,
    DEFAULT_OWNER,
    INSTALL_TIMEOUT_SECONDS,
    SYNTHETIC_ISSUER,
    build_isolated_env,
    classify_installer_failure,
    compare_sqlite_snapshots,
    ensure_support_dirs,
    extract_safe_daemon_diagnostics,
    install_scoped_registry_fixture,
    parse_last_json_object,
    prepare_synthetic_home_code,
    prepend_path,
    remove_scoped_registry_fixture,
    run_cmd,
    run_mobe_json,
    sanitize_code,
    sanitize_enum,
    sha256_text,
    snapshot_sqlite_tables,
    summarize_daemon_start,
    summarize_org_create,
    summarize_org_list,
    validate_isolated_root,
)

__all__ = [
    "CmdResult",
    "build_isolated_env",
    "classify_installer_failure",
    "compare_sqlite_snapshots",
    "extract_safe_daemon_diagnostics",
    "install_scoped_registry_fixture",
    "remove_scoped_registry_fixture",
    "run_trial",
    "sha256_text",
    "snapshot_sqlite_tables",
    "summarize_org_create",
    "summarize_org_list",
    "validate_isolated_root",
]


def _extract_installer(repo_root: Path, dest_dir: Path, base_env: Mapping[str, str], *, ref: str | None) -> Path:
    installer_name = "install.ps1" if sys.platform == "win32" else "install.sh"
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / installer_name
    if ref is None:
        source = repo_root / installer_name
        if not source.is_file():
            raise RuntimeError(f"missing checkout {installer_name}")
        path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        return path
    res = run_cmd(["git", "show", f"{ref}:{installer_name}"], env=base_env, cwd=repo_root, timeout=30.0)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"could not extract {ref}:{installer_name}")
    path.write_text(res.stdout, encoding="utf-8", newline="\n")
    return path


def _install_track(
    repo_root: Path,
    tool_root: Path,
    base_env: Mapping[str, str],
    *,
    track: str,
    installer_ref: str | None,
) -> tuple[bool, Path | None, Path | None, Path | None, dict[str, Any]]:
    ensure_support_dirs(tool_root, include_tool_dirs=True)
    env = build_isolated_env(base_env, tool_root, tool_root=tool_root)
    uv_path = shutil.which("uv", path=env.get("PATH"))
    if not uv_path:
        return False, None, None, None, {"ok": False, "code": "uv_missing"}
    try:
        installer = _extract_installer(repo_root, tool_root / "tmp" / f"installer-{track}", base_env, ref=installer_ref)
    except RuntimeError:
        return False, None, None, None, {"ok": False, "code": "installer_extract_failed"}

    install_env = {
        **prepend_path(env, [tool_root / "uv-bin", Path(uv_path).parent]),
        "MOBE_TRACK": track,
        "MOBE_DL_BASE": DEFAULT_INSTALL_BASE,
    }
    if sys.platform == "win32":
        install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return False, None, None, None, {"ok": False, "code": "powershell_missing"}
        argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer)]
    else:
        argv = ["sh", str(installer)]

    res = run_cmd(argv, env=install_env, timeout=INSTALL_TIMEOUT_SECONDS)
    info: dict[str, Any] = {
        "ok": res.returncode == 0,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "code": None if res.returncode == 0 else classify_installer_failure(res.stderr),
    }
    if res.returncode != 0:
        return False, None, None, None, info

    tool_dir = (tool_root / "uv-tools").resolve()
    tool_bin_dir = (tool_root / "uv-bin").resolve()
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    tool_python = tool_dir / "mobe" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not mobe_bin.is_file():
        info.update(ok=False, code="mobe_binary_missing")
        return False, None, None, None, info
    if not tool_python.is_file():
        info.update(ok=False, code="tool_python_missing")
        return False, None, None, None, info

    ver_env = prepend_path(env, [mobe_bin.parent])
    ver_res, ver_payload = run_mobe_json(mobe_bin, ["version", "--json"], env=ver_env)
    info["version"] = {
        "ok": isinstance(ver_payload, dict) and ver_payload.get("ok") is True and ver_res.returncode == 0,
        "returncode": ver_res.returncode,
        "timedOut": ver_res.timed_out,
        "packageVersion": sanitize_enum(ver_payload.get("packageVersion")) if isinstance(ver_payload, dict) else None,
        "installKind": sanitize_enum(ver_payload.get("installKind")) if isinstance(ver_payload, dict) else None,
        "track": sanitize_enum(ver_payload.get("track")) if isinstance(ver_payload, dict) else None,
    }
    return True, mobe_bin, tool_python, tool_dir, info


def _prepare_home(
    case_root: Path,
    tool_python: Path,
    tool_dir: Path,
    cli_env: Mapping[str, str],
    *,
    private_dirs: bool,
) -> dict[str, Any]:
    res = run_cmd(
        [
            str(tool_python),
            "-c",
            prepare_synthetic_home_code(private_dirs=private_dirs),
            str(case_root / "home"),
            str(case_root / "state"),
            str(tool_dir),
            DEFAULT_OWNER,
            SYNTHETIC_ISSUER,
        ],
        env=cli_env,
        timeout=60.0,
    )
    payload = parse_last_json_object(res.stdout)
    out = {
        "ok": res.returncode == 0 and isinstance(payload, dict) and payload.get("ok") is True,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "privateDirs": private_dirs,
        "mobeFromToolDir": isinstance(payload, dict) and payload.get("mobeFromToolDir") is True,
        "nodeIdDigest": sanitize_enum(payload.get("nodeIdDigest")) if isinstance(payload, dict) else None,
        "errorType": sanitize_enum(payload.get("errorType")) if isinstance(payload, dict) else None,
    }
    if not out["ok"]:
        out["diagnostics"] = extract_safe_daemon_diagnostics(case_root / "state", payload, stderr_text=res.stderr)
    return out


def _stop_daemon(mobe_bin: Path, env: Mapping[str, str]) -> dict[str, Any]:
    clean_env = dict(env)
    clean_env.pop("PYTHONPATH", None)
    res, payload = run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=clean_env, timeout=45.0)
    return {
        "ok": res.returncode == 0 and isinstance(payload, dict) and payload.get("ok") is True,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "code": sanitize_code(payload.get("code")) if isinstance(payload, dict) else None,
    }


def _run_fresh_init_case(
    case_root: Path, tool_root: Path, mobe_bin: Path, base_env: Mapping[str, str]
) -> dict[str, Any]:
    ensure_support_dirs(case_root, include_tool_dirs=False)
    env = prepend_path(build_isolated_env(base_env, case_root, tool_root=tool_root), [mobe_bin.parent])
    started = False
    out: dict[str, Any] = {"ok": False}
    try:
        res, payload = run_mobe_json(mobe_bin, ["init", "--json"], env=env)
        summary, _ = summarize_daemon_start(payload, res)
        out["init"] = summary
        if summary["ok"]:
            started = True
            out["ok"] = True
        else:
            out["diagnostics"] = extract_safe_daemon_diagnostics(case_root / "state", payload, stderr_text=res.stderr)
        return out
    finally:
        if started:
            out["stop"] = _stop_daemon(mobe_bin, env)


def _run_start_case(
    case_root: Path,
    tool_root: Path,
    repo_root: Path,
    mobe_bin: Path,
    tool_python: Path,
    tool_dir: Path,
    base_env: Mapping[str, str],
    *,
    private_dirs: bool,
    with_wiring: bool,
    run_org_roundtrip: bool,
    org_name: str,
) -> tuple[dict[str, Any], tuple[str, str] | None]:
    ensure_support_dirs(case_root, include_tool_dirs=False)
    cli_env = prepend_path(build_isolated_env(base_env, case_root, tool_root=tool_root), [mobe_bin.parent])
    out: dict[str, Any] = {
        "ok": False,
        "rootLength": len(str(case_root.resolve())),
        "privateDirs": private_dirs,
        "withWiring": with_wiring,
    }
    created_ref: tuple[str, str] | None = None
    daemon_running = False
    try:
        prep = _prepare_home(case_root, tool_python, tool_dir, cli_env, private_dirs=private_dirs)
        out["prepare"] = prep
        if not prep["ok"]:
            return out, None

        run_env = dict(cli_env)
        if with_wiring:
            install_scoped_registry_fixture(run_env, case_root, repo_root, tool_dir)

        start1_res, start1_payload = run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=run_env)
        start1_summary, (epoch1, pid1) = summarize_daemon_start(start1_payload, start1_res)
        out["start"] = start1_summary
        if not start1_summary["ok"]:
            out["diagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", start1_payload, stderr_text=start1_res.stderr
            )
            return out, None
        daemon_running = True

        if not run_org_roundtrip:
            out["stop"] = _stop_daemon(mobe_bin, run_env)
            daemon_running = not out["stop"]["ok"]
            out["ok"] = bool(out["stop"]["ok"])
            return out, None

        create_res, create_payload = run_mobe_json(mobe_bin, ["org", "create", org_name, "--json"], env=run_env)
        create_summary, created_ref = summarize_org_create(create_payload, create_res, expected_name=org_name)
        out["orgCreate"] = create_summary
        if not create_summary["ok"] or created_ref is None:
            out["diagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", create_payload, stderr_text=create_res.stderr
            )
            return out, None
        created_org, created_space_id = created_ref

        list1_res, list1_payload = run_mobe_json(mobe_bin, ["org", "list", "--json"], env=run_env)
        out["orgListBeforeRestart"] = summarize_org_list(
            list1_payload,
            list1_res,
            expected_org=created_org,
            expected_space_id=created_space_id,
            expected_name=org_name,
        )
        out["stopBeforeRestart"] = _stop_daemon(mobe_bin, run_env)
        if not out["stopBeforeRestart"]["ok"]:
            return out, created_ref
        daemon_running = False

        remove_scoped_registry_fixture(run_env, case_root)
        sqlite_before = snapshot_sqlite_tables(case_root)

        stock_env = dict(cli_env)
        stock_env.pop("PYTHONPATH", None)
        start3_res, start3_payload = run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=stock_env)
        start3_summary, (epoch3, pid3) = summarize_daemon_start(start3_payload, start3_res)
        out["stockRestart"] = start3_summary
        if not start3_summary["ok"]:
            out["stockRestartDiagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", start3_payload, stderr_text=start3_res.stderr
            )
            return out, created_ref
        daemon_running = True

        list3_res, list3_payload = run_mobe_json(mobe_bin, ["org", "list", "--json"], env=stock_env)
        list3_summary = summarize_org_list(
            list3_payload,
            list3_res,
            expected_org=created_org,
            expected_space_id=created_space_id,
            expected_name=org_name,
        )
        out["orgListAfterRestart"] = list3_summary
        out["stopAfterRestart"] = _stop_daemon(mobe_bin, stock_env)
        if out["stopAfterRestart"]["ok"]:
            daemon_running = False

        sqlite_after = snapshot_sqlite_tables(case_root)
        sqlite_diff = compare_sqlite_snapshots(sqlite_before, sqlite_after)
        restarted = (
            (epoch1 is not None and epoch3 is not None and epoch1 != epoch3)
            or (pid1 is not None and pid3 is not None and pid1 != pid3)
        )
        out["persistence"] = {
            "daemonRestarted": restarted,
            "sqliteBeforeRestart": sqlite_before,
            "sqliteAfterRestart": sqlite_after,
            "sqliteComparison": sqlite_diff,
        }
        out["ok"] = bool(
            out["orgListBeforeRestart"].get("createdOrgPresent")
            and list3_summary.get("createdOrgPresent")
            and list3_summary.get("spaceIdMatched")
            and list3_summary.get("nameMatches")
            and list3_summary.get("role") == "owner"
            and list3_summary.get("state") == "active"
            and restarted
            and out["stopAfterRestart"]["ok"]
            and create_summary["tailnetInitialized"] is False
            and create_summary["publishedIsNone"] is True
            and sqlite_diff["dbCountBefore"] > 0
            and sqlite_diff["dbCountAfter"] > 0
        )
        return out, created_ref
    finally:
        if daemon_running:
            _stop_daemon(mobe_bin, cli_env)


def _inprocess_seed_org_code() -> str:
    return (
        "import hashlib, json, sys\n"
        "from pathlib import Path\n"
        "from uuid import uuid4\n"
        "try:\n"
        "    import mobe\n"
        "    from mobe.core.app.application import DaemonApplication\n"
        "    from mobe.core.domain.cells.kinds.org.network.create.handler import ipc_org_create\n"
        "    from tests.support.org_registry_claim import registry_claim_fixture\n"
        "    home = Path(sys.argv[1]).resolve()\n"
        "    state = Path(sys.argv[2]).resolve()\n"
        "    tool_dir = Path(sys.argv[3]).resolve()\n"
        "    org_name = sys.argv[4]\n"
        "    if not Path(mobe.__file__).resolve().is_relative_to(tool_dir):\n"
        "        print(json.dumps({'ok': False, 'errorType': 'ToolDirMismatch'}))\n"
        "        raise SystemExit(1)\n"
        "    with registry_claim_fixture():\n"
        "        app = DaemonApplication(mobe_home=home, state_dir=state)\n"
        "        app.start()\n"
        "        try:\n"
        "            created = ipc_org_create(app, {'name': org_name, 'spaceId': str(uuid4())})\n"
        "        finally:\n"
        "            app.close()\n"
        "    print(json.dumps({'ok': True, 'org': created['org'], 'spaceId': created['spaceId']}))\n"
        "except Exception as exc:\n"
        "    print(json.dumps({'ok': False, 'errorType': type(exc).__name__}))\n"
        "    raise SystemExit(1)\n"
    )


def _run_case5_inprocess_seed_then_stock_read(
    case_root: Path,
    tool_root: Path,
    repo_root: Path,
    mobe_bin: Path,
    tool_python: Path,
    tool_dir: Path,
    base_env: Mapping[str, str],
    *,
    private_dirs: bool,
    org_name: str,
) -> tuple[dict[str, Any], tuple[str, str] | None]:
    ensure_support_dirs(case_root, include_tool_dirs=False)
    cli_env = prepend_path(build_isolated_env(base_env, case_root, tool_root=tool_root), [mobe_bin.parent])
    out: dict[str, Any] = {"ok": False, "privateDirs": private_dirs}
    daemon_running = False
    try:
        prep = _prepare_home(case_root, tool_python, tool_dir, cli_env, private_dirs=private_dirs)
        out["prepare"] = prep
        if not prep["ok"]:
            return out, None

        seed_env = {**cli_env, "PYTHONPATH": str(repo_root.resolve())}
        seed_res = run_cmd(
            [
                str(tool_python),
                "-c",
                _inprocess_seed_org_code(),
                str(case_root / "home"),
                str(case_root / "state"),
                str(tool_dir),
                org_name,
            ],
            env=seed_env,
            timeout=120.0,
        )
        seed_payload = parse_last_json_object(seed_res.stdout)
        created_org = seed_payload.get("org") if isinstance(seed_payload, dict) and isinstance(seed_payload.get("org"), str) else None
        created_space = seed_payload.get("spaceId") if isinstance(seed_payload, dict) and isinstance(seed_payload.get("spaceId"), str) else None
        out["inprocessSeed"] = {
            "ok": seed_res.returncode == 0 and created_org is not None and created_space is not None,
            "returncode": seed_res.returncode,
            "timedOut": seed_res.timed_out,
            "errorType": sanitize_enum(seed_payload.get("errorType")) if isinstance(seed_payload, dict) else None,
            "orgDigest": sha256_text(created_org)[:16] if created_org else None,
            "spaceIdDigest": sha256_text(created_space)[:16] if created_space else None,
        }
        if not out["inprocessSeed"]["ok"] or created_org is None or created_space is None:
            out["seedDiagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", seed_payload, stderr_text=seed_res.stderr
            )
            return out, None

        stock_env = dict(cli_env)
        stock_env.pop("PYTHONPATH", None)
        start_res, start_payload = run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=stock_env)
        start_summary, _ = summarize_daemon_start(start_payload, start_res)
        out["stockStart"] = start_summary
        if not start_summary["ok"]:
            out["diagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", start_payload, stderr_text=start_res.stderr
            )
            return out, (created_org, created_space)
        daemon_running = True

        list_res, list_payload = run_mobe_json(mobe_bin, ["org", "list", "--json"], env=stock_env)
        list_summary = summarize_org_list(
            list_payload,
            list_res,
            expected_org=created_org,
            expected_space_id=created_space,
            expected_name=org_name,
        )
        out["orgList"] = list_summary
        out["stop"] = _stop_daemon(mobe_bin, stock_env)
        if out["stop"]["ok"]:
            daemon_running = False
        out["sqlite"] = snapshot_sqlite_tables(case_root)
        out["ok"] = bool(
            list_summary.get("createdOrgPresent")
            and list_summary.get("spaceIdMatched")
            and list_summary.get("nameMatches")
            and list_summary.get("role") == "owner"
            and list_summary.get("state") == "active"
            and out["stop"]["ok"]
        )
        return out, (created_org, created_space)
    finally:
        if daemon_running:
            _stop_daemon(mobe_bin, cli_env)


def _run_internal_on_existing_home(
    case_root: Path,
    internal_tool_root: Path,
    internal_mobe_bin: Path,
    base_env: Mapping[str, str],
    *,
    expected_org_ref: tuple[str, str] | None,
    org_name: str,
) -> dict[str, Any]:
    env = prepend_path(
        build_isolated_env(base_env, case_root, tool_root=internal_tool_root),
        [internal_mobe_bin.parent],
    )
    out: dict[str, Any] = {"ok": False}
    daemon_running = False
    try:
        before_sqlite = snapshot_sqlite_tables(case_root)
        start_res, start_payload = run_mobe_json(internal_mobe_bin, ["daemon", "start", "--json"], env=env)
        start_summary, _ = summarize_daemon_start(start_payload, start_res)
        out["start"] = start_summary
        if not start_summary["ok"]:
            out["diagnostics"] = extract_safe_daemon_diagnostics(
                case_root / "state", start_payload, stderr_text=start_res.stderr
            )
            return out
        daemon_running = True
        if expected_org_ref is not None:
            list_res, list_payload = run_mobe_json(internal_mobe_bin, ["org", "list", "--json"], env=env)
            out["orgList"] = summarize_org_list(
                list_payload,
                list_res,
                expected_org=expected_org_ref[0],
                expected_space_id=expected_org_ref[1],
                expected_name=org_name,
            )
        out["stop"] = _stop_daemon(internal_mobe_bin, env)
        if out["stop"]["ok"]:
            daemon_running = False
        after_sqlite = snapshot_sqlite_tables(case_root)
        out["sqliteComparison"] = compare_sqlite_snapshots(before_sqlite, after_sqlite)
        org_ok = True if expected_org_ref is None else bool(
            out["orgList"].get("createdOrgPresent")
            and out["orgList"].get("spaceIdMatched")
            and out["orgList"].get("nameMatches")
        )
        out["ok"] = bool(out["stop"]["ok"] and org_ok)
        return out
    finally:
        if daemon_running:
            _stop_daemon(internal_mobe_bin, env)


def _short_case_root(resolved_root: Path) -> Path:
    if sys.platform == "win32":
        anchor = resolved_root.anchor or "D:\\"
        return Path(anchor) / "mt" / f"c4-{secrets.token_hex(2)}"
    return Path("/tmp") / f"mt4-{secrets.token_hex(2)}"


def run_trial(repo_root: Path, root: Path, *, org_name: str = DEFAULT_ORG_NAME) -> dict[str, Any]:
    """Run all isolated diagnostic cases and report sanitized results without early abort."""
    resolved_root = validate_isolated_root(root)
    if resolved_root.exists():
        shutil.rmtree(resolved_root)
    resolved_root.mkdir(parents=True, exist_ok=True)
    base_env = {k: v for k, v in os.environ.items() if k not in {
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    }}
    cases: dict[str, Any] = {}
    result: dict[str, Any] = {
        "verdict": "FAIL",
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "targetVersion": BASELINE_VERSION,
        "installs": {},
        "cases": cases,
    }

    tool_0562 = resolved_root / "tool-0562"
    ok_0562, mobe_0562, py_0562, dir_0562, info_0562 = _install_track(
        repo_root, tool_0562, base_env, track="stable", installer_ref=BASELINE_TAG
    )
    result["installs"]["baseline0562"] = info_0562
    pkg_ver = (info_0562.get("version") or {}).get("packageVersion")
    if not ok_0562 or mobe_0562 is None or py_0562 is None or dir_0562 is None or pkg_ver != BASELINE_VERSION:
        result["verdict"] = "BLOCKED"
        return result

    cases["case1_fresh_init"] = _run_fresh_init_case(resolved_root / "c1", tool_0562, mobe_0562, base_env)

    c2_root = resolved_root / "c2"
    cases["case2_identity_default_mkdir_no_wiring"], _ = _run_start_case(
        c2_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
        private_dirs=False, with_wiring=False, run_org_roundtrip=False, org_name=org_name,
    )

    c3_root = resolved_root / "c3"
    cases["case3_identity_default_mkdir_with_wiring"], _ = _run_start_case(
        c3_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
        private_dirs=False, with_wiring=True, run_org_roundtrip=False, org_name=org_name,
    )

    c4_root = _short_case_root(resolved_root)
    try:
        validate_isolated_root(c4_root)
        cases["case4_short_root_with_wiring"], _ = _run_start_case(
            c4_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
            private_dirs=False, with_wiring=True, run_org_roundtrip=False, org_name=org_name,
        )
    except OSError as exc:
        cases["case4_short_root_with_wiring"] = {"ok": False, "errorType": type(exc).__name__}
    finally:
        if c4_root.exists():
            shutil.rmtree(c4_root, ignore_errors=True)

    c2b_root = resolved_root / "c2b"
    cases["case2b_identity_private_mkdir_no_wiring"], _ = _run_start_case(
        c2b_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
        private_dirs=True, with_wiring=False, run_org_roundtrip=False, org_name=org_name,
    )

    c3b_root = resolved_root / "c3b"
    cases["case3b_identity_private_mkdir_with_wiring"], org_ref_3b = _run_start_case(
        c3b_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
        private_dirs=True, with_wiring=True, run_org_roundtrip=True, org_name=org_name,
    )

    org_home_root: Path | None = c3b_root if cases["case3b_identity_private_mkdir_with_wiring"]["ok"] else None
    org_home_ref: tuple[str, str] | None = org_ref_3b if org_home_root is not None else None

    if org_home_root is not None:
        cases["case5_org_data_without_wiring_fallback"] = {"skipped": True, "reason": "already_proven_by_case3b"}
    elif cases["case2b_identity_private_mkdir_no_wiring"]["ok"] or cases["case2_identity_default_mkdir_no_wiring"]["ok"]:
        c5_root = resolved_root / "c5"
        use_private = bool(cases["case2b_identity_private_mkdir_no_wiring"]["ok"])
        cases["case5_org_data_without_wiring_fallback"], org_ref_5 = _run_case5_inprocess_seed_then_stock_read(
            c5_root, tool_0562, repo_root, mobe_0562, py_0562, dir_0562, base_env,
            private_dirs=use_private, org_name=org_name,
        )
        if cases["case5_org_data_without_wiring_fallback"]["ok"]:
            org_home_root = c5_root
            org_home_ref = org_ref_5
    else:
        cases["case5_org_data_without_wiring_fallback"] = {"skipped": True, "reason": "stock_no_wiring_start_failed"}

    tool_internal = resolved_root / "tool-internal"
    ok_int, mobe_int, _py_int, _dir_int, info_int = _install_track(
        repo_root, tool_internal, base_env, track="internal", installer_ref=None
    )
    result["installs"]["publicInternal"] = info_int
    if ok_int and mobe_int is not None:
        cases["case6a_internal_on_case2_default_mkdir"] = _run_internal_on_existing_home(
            c2_root, tool_internal, mobe_int, base_env,
            expected_org_ref=None, org_name=org_name,
        )
        source_b = org_home_root if org_home_root is not None else c2b_root
        cases["case6b_internal_on_private_or_org_home"] = _run_internal_on_existing_home(
            source_b, tool_internal, mobe_int, base_env,
            expected_org_ref=org_home_ref, org_name=org_name,
        )
    else:
        cases["case6_public_internal"] = {"ok": False, "code": "internal_install_failed"}

    result["verdict"] = "PASS" if (
        cases["case1_fresh_init"]["ok"]
        and (
            cases["case3b_identity_private_mkdir_with_wiring"]["ok"]
            or cases["case5_org_data_without_wiring_fallback"].get("ok") is True
        )
        and cases.get("case6b_internal_on_private_or_org_home", {}).get("ok") is True
    ) else "FAIL"
    return result


def _default_root() -> Path:
    token = secrets.token_hex(4)
    if sys.platform == "win32":
        runner_temp = os.environ.get("RUNNER_TEMP")
        base = Path(runner_temp) if runner_temp else Path(tempfile.gettempdir())
        return base / f"mobe-org-trial-{token}"
    return Path("/tmp") / f"mobe-org-trial-{token}"


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint emitting a single sanitized JSON report."""
    parser = argparse.ArgumentParser(description="Controlled 0.5.6.2 org-data and daemon-start diagnostic trial.")
    parser.add_argument("--root", type=Path, default=None, help="Isolated root directory outside user home.")
    parser.add_argument("--org-name", default=DEFAULT_ORG_NAME, help="Organization display name.")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[2]
    root = args.root if args.root is not None else _default_root()
    summary = run_trial(repo_root, root, org_name=args.org_name)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary.get("verdict") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
