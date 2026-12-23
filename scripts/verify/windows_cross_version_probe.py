#!/usr/bin/env python3
# Probe v2: real cross-version Windows update through the newer staged updater,
# with stopped-daemon before/after data checks, negative controls, real local
# CLI messages, SQLite table row-count checks, and leftover pile-up check.
# - Baseline: internal build 0.5.6.3+gce98c1e (downloaded from public
#   https://dl.hyprial.com/wheel/internal/, SHA-256 verified against the pinned
#   digest, served alone on loopback and installed with public install.ps1).
# - Target: current public internal build on https://dl.hyprial.com (VOID if
#   equal to baseline version or SHA-256).
# - Same-condition data checks: seeds settings and real local CLI messages as
#   local operator `user:probe` -> `probe-beta` (plus `--on-behalf-of
#   probe-alpha` and `mobe message ack`, verified via `inbox`, `conversation
#   list`, `history`, and `status`, with no login/account/org). Stops daemon
#   and confirms PID exit before both `before` and `after` snapshots (zero
#   filename exemptions) and SQLite table row counts.
# - Graceful message-seed fallback: if seeding fails, records `messages:
#   "UNTESTED"` plus error `code` / delivery enum values (never raw error text)
#   and continues update, file/SQLite checks, and controls, ending with
#   `PASS_WITHOUT_MESSAGES` (non-zero exit) when all other checks pass.
# - Negative controls: copies the stopped post-update home to two temp dirs
#   (deleted immediately), deletes one user file and corrupts one identity file,
#   and verifies the strict evaluator flags both; otherwise marks the case VOID.
# - Leftover pile-up (manual-with-agent only, after main verdict): reinstalls
#   baseline and runs a second update with an extra tool python.exe, setting
#   `leftoversPileUp` to true iff `.mobe-upgrade-*` count grows.
# - Public output discipline: named fields only, no env, no raw stdout/stderr
#   or free-text CLI errors, no absolute paths, no command lines, no logs.
"""Windows cross-version staged-updater probe v2."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from functools import partial
import hashlib
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp
import windows_cross_version_deferred as wcvd
import windows_update_recovery_probe as wr
import windows_user_steps_probe as wusp

BASELINE_VERSION = "0.5.6.3+gce98c1e"
BASELINE_SHA256 = "5e1a257fd2c5b944cbb151ff901401fd829ed7d5aa261f46f858ccc901178d5b"
BASELINE_WHEEL_CANDIDATES = (
    f"mobe-{BASELINE_VERSION}-cp312-abi3-win_amd64.whl",
    f"mobe-{BASELINE_VERSION}-py3-none-win_amd64.whl",
)
TARGET_TRACK = "internal"
DOWNLOAD_TIMEOUT_SECONDS = 300.0
FOLLOWUP_UPGRADE_TIMEOUT_SECONDS = 180.0
STOP_CONFIRM_TIMEOUT_SECONDS = 30.0
MAX_SAMPLE_FILES = 5
_UPGRADE_STAGE_PREFIX = ".mobe-upgrade-"
OPERATOR_IDENTITY = "user:probe"
ORG_DATA_UNTESTED_REASON = "isolated probe runs without login, test account, or org membership"


def _cli_error_fields(res: ap.CmdResult, payload: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {"returncode": res.returncode, "timedOut": res.timed_out}
    if not isinstance(payload, dict):
        return out
    if isinstance(payload.get("ok"), bool):
        out["ok"] = payload["ok"]
    if isinstance(payload.get("code"), str) and payload["code"]:
        out["code"] = payload["code"]
    deliveries = payload.get("deliveries")
    if deliveries is None and isinstance(payload.get("data"), dict):
        deliveries = payload["data"].get("deliveries")
    if isinstance(deliveries, list):
        projected = [
            {k: row[k] for k in ("accepted", "queued", "code", "reason") if k in row and isinstance(row[k], (bool, str))}
            for row in deliveries
            if isinstance(row, dict)
        ]
        projected = [item for item in projected if item]
        if projected:
            out["deliveries"] = projected
    return out


def _first_error_code(report: dict[str, Any]) -> str:
    if isinstance(report.get("code"), str) and report["code"]:
        return report["code"]
    deliveries = report.get("deliveries")
    if isinstance(deliveries, list):
        for row in deliveries:
            if isinstance(row, dict):
                for key in ("code", "reason"):
                    if isinstance(row.get(key), str) and row[key]:
                        return row[key]
    return str(report.get("step") or "seed_failed")


def _download_baseline_wheel(dest_dir: Path, *, dl_base: str = ap.DEFAULT_INSTALL_BASE) -> tuple[Path | None, dict[str, Any]]:
    base = dl_base.rstrip("/")
    last_status: int | None = None
    for name in BASELINE_WHEEL_CANDIDATES:
        url = f"{base}/wheel/{TARGET_TRACK}/{quote(name, safe='')}"
        req = urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"})
        try:
            with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp:
                data = resp.read()
        except HTTPError as exc:
            last_status = exc.code
            if exc.code == 404:
                continue
            return None, {"ok": False, "wheel": name, "httpStatus": exc.code, "code": "baseline_download_http_error"}
        except Exception as exc:
            return None, {"ok": False, "wheel": name, "errorType": type(exc).__name__, "code": "baseline_download_failed"}
        actual_sha = hashlib.sha256(data).hexdigest().lower()
        if actual_sha != BASELINE_SHA256:
            return None, {"ok": False, "wheel": name, "sha256Match": False, "code": "baseline_sha256_mismatch"}
        wheel_path = dest_dir / name
        wheel_path.write_bytes(data)
        return wheel_path, {"ok": True, "wheel": name, "sha256Match": True, "sizeBytes": len(data)}
    return None, {"ok": False, "httpStatus": last_status, "code": "baseline_wheel_not_found"}


class _LoopbackSingleWheelServer:
    """Serve a single verified wheel under /wheel/<track>/ on 127.0.0.1."""

    def __init__(self, wheel_path: Path, sha256: str, *, track: str = TARGET_TRACK) -> None:
        self._wheel_path = wheel_path
        self._sha256 = sha256.lower()
        self._track = track
        self._stage: tempfile.TemporaryDirectory[str] | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def __enter__(self) -> _LoopbackSingleWheelServer:
        self._stage = tempfile.TemporaryDirectory(prefix="mobe-baseline-srv-")
        track_dir = Path(self._stage.name) / "wheel" / self._track
        track_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self._wheel_path, track_dir / self._wheel_path.name)
        (track_dir / "SHA256SUMS").write_text(f"{self._sha256}  {self._wheel_path.name}\n", encoding="utf-8")
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), partial(ap._QuietHandler, directory=self._stage.name))
        self.base_url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._stage is not None:
            self._stage.cleanup()


def _install_baseline_with_public_installer(
    base_env: dict[str, str], *, loopback_dl_base: str, installer_base: str = ap.DEFAULT_INSTALL_BASE
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    uv_path, tool_bin_dir, tool_dir = ap._resolve_uv_paths(base_env)
    ap._receipt_path(base_env).unlink(missing_ok=True)
    wr._safe_run_cmd([str(uv_path), "tool", "uninstall", "mobe"], env=base_env, timeout=60.0)
    install_env = {
        **ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent]),
        "MOBE_TRACK": TARGET_TRACK,
        "MOBE_DL_BASE": loopback_dl_base,
    }
    install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}

    installer_url = f"{installer_base.rstrip('/')}/install.ps1"
    try:
        req = urllib.request.Request(installer_url, headers={"User-Agent": "mobe-autoupdate-probe"})
        with urllib.request.urlopen(req, timeout=ap.MANIFEST_TIMEOUT_SECONDS) as resp:
            script_text = resp.read().decode("utf-8")
    except Exception as exc:
        return False, None, None, {"ok": False, "code": "public_installer_download_failed", "errorType": type(exc).__name__}

    with tempfile.TemporaryDirectory(prefix="mobe-public-installer-") as raw_tmp:
        installer_path = Path(raw_tmp) / "install.ps1"
        installer_path.write_text(script_text, encoding="utf-8", newline="\n")
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return False, None, None, {"ok": False, "returncode": 127, "code": "powershell_missing"}
        completed = wr._safe_run_cmd(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer_path)],
            env=install_env,
            timeout=ap.INSTALL_TIMEOUT_SECONDS,
        )

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out}
    if completed.returncode != 0:
        err_tail = completed.stderr.rpartition("mobe install:")[2] or wr._last_stderr_line(completed.stderr) or ""
        info["error"] = ap._sanitize_free_text(err_tail)
        return False, None, None, info
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    if not mobe_bin.is_file():
        info.update(ok=False, code="mobe_executable_missing")
        return False, None, None, info
    return True, mobe_bin, tool_dir, info


def _entry_stats(path: Path) -> tuple[int, int, list[str]]:
    if path.is_symlink() or path.is_file():
        try:
            return 1, path.lstat().st_size, [path.name]
        except OSError:
            return 1, 0, [path.name]
    if not path.is_dir():
        return 0, 0, []
    files, total_bytes = 0, 0
    samples: list[str] = []
    for item in sorted(path.rglob("*"), key=lambda p: p.as_posix()):
        if item.is_file() and not item.is_symlink():
            files += 1
            if len(samples) < MAX_SAMPLE_FILES:
                samples.append(item.relative_to(path).as_posix())
            try:
                total_bytes += item.stat().st_size
            except OSError:
                continue
    return files, total_bytes, samples


def _scan_upgrade_leftovers(tool_dir: Path) -> dict[str, Any]:
    if not tool_dir.is_dir():
        return {"count": 0, "totalSizeBytes": 0, "entries": []}
    entries: list[dict[str, Any]] = []
    total_size = 0
    for item in sorted(tool_dir.glob(f"{_UPGRADE_STAGE_PREFIX}*"), key=lambda p: p.name):
        file_count, size_bytes, sample_files = _entry_stats(item)
        total_size += size_bytes
        entries.append({
            "name": item.name, "kind": "dir" if item.is_dir() and not item.is_symlink() else "file",
            "fileCount": file_count, "sizeBytes": size_bytes, "sampleFiles": sample_files,
        })
    return {"count": len(entries), "totalSizeBytes": total_size, "entries": entries}


def _snapshot_sqlite_table_rows(mobe_home: Path) -> dict[str, dict[str, int]]:
    if not mobe_home.is_dir():
        return {}
    tables_by_db: dict[str, dict[str, int]] = {}
    for item in sorted(mobe_home.rglob("*"), key=lambda p: p.as_posix()):
        if not item.is_file():
            continue
        try:
            with item.open("rb") as stream:
                if stream.read(16) != b"SQLite format 3\x00":
                    continue
        except OSError:
            continue
        rel = item.relative_to(mobe_home).as_posix()
        counts: dict[str, int] = {}
        try:
            conn = sqlite3.connect(f"file:{item}?mode=ro", uri=True, timeout=5.0)
            try:
                rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
                for (table_name,) in rows:
                    quoted = table_name.replace('"', '""')
                    cnt_row = conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()
                    counts[str(table_name)] = int(cnt_row[0]) if cnt_row else 0
            finally:
                conn.close()
        except sqlite3.Error:
            counts["__error__"] = -1
        tables_by_db[rel] = counts
    return tables_by_db


def _compare_sqlite_table_rows(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]
) -> dict[str, Any]:
    shrunk: list[dict[str, Any]] = []
    for db_name, before_tables in sorted(before.items()):
        after_tables = after.get(db_name)
        if after_tables is None:
            shrunk.append({"db": db_name, "table": "*", "before": sum(before_tables.values()), "after": -1})
            continue
        for table_name, before_cnt in sorted(before_tables.items()):
            after_cnt = after_tables.get(table_name, -1)
            if after_cnt < before_cnt:
                shrunk.append({"db": db_name, "table": table_name, "before": before_cnt, "after": after_cnt})
    return {"allTablesPreserved": len(before) > 0 and len(shrunk) == 0, "shrunkTables": shrunk, "before": before, "after": after}


def _stop_daemon_and_confirm_dead(
    mobe_bin: Path, cli_env: dict[str, str], expected_pid: Any
) -> tuple[bool, dict[str, Any]]:
    res, payload = wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
    deadline = time.monotonic() + STOP_CONFIRM_TIMEOUT_SECONDS
    pid_dead = not wr._is_pid_alive(expected_pid) if type(expected_pid) is int and expected_pid > 0 else None
    while pid_dead is False and time.monotonic() < deadline:
        time.sleep(0.3)
        pid_dead = not wr._is_pid_alive(expected_pid)
    status_running: bool | None = None
    if pid_dead is None:
        while time.monotonic() < deadline:
            st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=15.0)
            info = ap._extract_daemon_info(st_payload) if st_res.returncode == 0 else {}
            status_running = info.get("running") is True
            if not status_running:
                break
            time.sleep(0.5)
    stopped_ok = res.returncode == 0 and (pid_dead is True if pid_dead is not None else status_running is False)
    return stopped_ok, {
        **_cli_error_fields(res, payload), "ok": stopped_ok, "pid": expected_pid,
        "pidDead": pid_dead, "statusRunning": status_running, "stopPayloadOk": isinstance(payload, dict) and payload.get("ok") is True,
    }


def _seed_local_messages(
    mobe_bin: Path, cli_env: dict[str, str], *, ack_mode: str = "mixed"
) -> tuple[bool, list[dict[str, Any]], dict[str, Any]]:
    agents: dict[str, Any] = {}
    for name in ("probe-alpha", "probe-beta"):
        a_res, a_payload = wr._safe_mobe_json(mobe_bin, ["agent", "create", "--name", name, "--json"], env=cli_env, timeout=30.0)
        agents[name] = _cli_error_fields(a_res, a_payload)
        if a_res.returncode != 0:
            return False, [], {"ok": False, "step": f"agent_create_{name}", **agents[name], "agents": agents}

    ack_flags = (True, True, True) if ack_mode == "all" else ((False, True, True) if ack_mode == "leave_one_unread" else (False, True, False))
    specs = (
        (None, "probe-beta", "probe-msg-1", "cross-version body one", ack_flags[0]),
        (None, "probe-beta", "probe-msg-2", "cross-version body two", ack_flags[1]),
        ("probe-alpha", "probe-beta", "probe-msg-3", "cross-version body three", ack_flags[2]),
    )
    seeded: list[dict[str, Any]] = []
    for on_behalf, recipient, summary, body, should_ack in specs:
        argv = ["message", "send", "--from", OPERATOR_IDENTITY]
        if on_behalf is not None:
            argv.extend(["--on-behalf-of", on_behalf])
        argv.extend(["--to", recipient, "--summary", summary, body, "--json"])
        s_res, s_payload = wr._safe_mobe_json(mobe_bin, argv, env=cli_env, timeout=30.0)
        deliveries = s_payload.get("deliveries") if isinstance(s_payload, dict) else None
        first = deliveries[0] if isinstance(deliveries, list) and deliveries and isinstance(deliveries[0], dict) else {}
        msg_id = first.get("messageId")
        conv_id = first.get("conversationId")
        if s_res.returncode != 0 or first.get("accepted") is not True or not isinstance(msg_id, str) or not msg_id:
            return False, seeded, {"ok": False, "step": f"send_{summary}", **_cli_error_fields(s_res, s_payload), "agents": agents}

        if should_ack:
            k_res, k_payload = wr._safe_mobe_json(
                mobe_bin, ["message", "ack", msg_id, "--from", OPERATOR_IDENTITY, "--on-behalf-of", recipient, "--json"], env=cli_env, timeout=30.0
            )
            if k_res.returncode != 0 or not isinstance(k_payload, dict) or k_payload.get("acknowledged") is not True:
                return False, seeded, {"ok": False, "step": f"seed_ack_{summary}", **_cli_error_fields(k_res, k_payload), "agents": agents}

        st_res, st_payload = wr._safe_mobe_json(
            mobe_bin, ["message", "status", "--from", OPERATOR_IDENTITY, "--message-id", msg_id, "--json"], env=cli_env, timeout=30.0
        )
        state_before = st_payload.get("state") if isinstance(st_payload, dict) else None
        if st_res.returncode != 0 or not isinstance(state_before, str):
            return False, seeded, {"ok": False, "step": f"seed_status_{summary}", **_cli_error_fields(st_res, st_payload), "agents": agents}
        mode = "acked" if should_ack else ("on_behalf" if on_behalf else "unread")
        seeded.append({
            "messageId": msg_id, "conversationId": conv_id if isinstance(conv_id, str) and conv_id else None,
            "onBehalfOf": on_behalf, "recipient": recipient, "summary": summary, "body": body,
            "mode": mode, "stateBefore": state_before, "expectedPending": not should_ack,
        })
    return True, seeded, {"ok": True, "agents": agents, "count": len(seeded), "ackMode": ack_mode}


def _verify_local_messages_after_update(
    mobe_bin: Path, cli_env: dict[str, str], seeded: list[dict[str, Any]]
) -> dict[str, Any]:
    i_res, i_payload = wr._safe_mobe_json(mobe_bin, ["message", "inbox", "probe-beta", "--json"], env=cli_env, timeout=30.0)
    raw_entries = i_payload.get("entries") if isinstance(i_payload, dict) else None
    inbox_ok = i_res.returncode == 0 and isinstance(raw_entries, list)
    inbox_by_id: dict[str, dict[str, Any]] = {
        str(r["messageId"]): r for r in (raw_entries or []) if isinstance(r, dict) and isinstance(r.get("messageId"), str)
    }

    c_res, c_payload = wr._safe_mobe_json(
        mobe_bin, ["message", "conversation", "list", "--from", OPERATOR_IDENTITY, "--json"], env=cli_env, timeout=30.0
    )
    raw_convs = c_payload.get("conversations") if isinstance(c_payload, dict) else None
    conv_list_ok = c_res.returncode == 0 and isinstance(raw_convs, list)
    conv_ids = sorted({
        str(row["conversationId"]) for row in (raw_convs or [])
        if isinstance(row, dict) and isinstance(row.get("conversationId"), str) and row["conversationId"]
    })

    history_by_id: dict[str, dict[str, Any]] = {}
    history_errors: list[dict[str, Any]] = []
    for cid in conv_ids:
        h_res, h_payload = wr._safe_mobe_json(
            mobe_bin, ["message", "history", "--conversation", cid, "--from", OPERATOR_IDENTITY, "--json"], env=cli_env, timeout=30.0
        )
        h_entries = h_payload.get("entries") if isinstance(h_payload, dict) else None
        if h_res.returncode != 0 or not isinstance(h_entries, list):
            history_errors.append({"conversationId": cid, **_cli_error_fields(h_res, h_payload)})
        else:
            for row in h_entries:
                if isinstance(row, dict) and isinstance(row.get("messageId"), str):
                    history_by_id[str(row["messageId"])] = row

    items: list[dict[str, Any]] = []
    matched = 0
    for spec in seeded:
        msg_id = spec["messageId"]
        st_res, st_payload = wr._safe_mobe_json(
            mobe_bin, ["message", "status", "--from", OPERATOR_IDENTITY, "--message-id", msg_id, "--json"], env=cli_env, timeout=30.0
        )
        state_after = st_payload.get("state") if isinstance(st_payload, dict) else None
        inbox_row = inbox_by_id.get(msg_id)
        hist_row = history_by_id.get(msg_id)
        inbox_match = (inbox_row is not None) is spec["expectedPending"]
        inbox_body_ok = (not spec["expectedPending"]) or (isinstance(inbox_row, dict) and inbox_row.get("message") == spec["body"])
        history_body_ok = isinstance(hist_row, dict) and hist_row.get("message") == spec["body"]
        body_match = history_body_ok and inbox_body_ok
        state_match = st_res.returncode == 0 and state_after == spec["stateBefore"]
        ok = body_match and state_match and inbox_match
        if ok:
            matched += 1
        item: dict[str, Any] = {
            "messageId": msg_id, "mode": spec["mode"], "ok": ok,
            "stateBefore": spec["stateBefore"], "stateAfter": state_after,
            "stateMatch": state_match, "bodyMatch": body_match, "historyBodyMatch": history_body_ok, "inboxMatch": inbox_match,
        }
        if st_res.returncode != 0:
            item["statusError"] = _cli_error_fields(st_res, st_payload)
        items.append(item)
    return {
        "ok": inbox_ok and conv_list_ok and not history_errors and len(seeded) > 0 and matched == len(seeded),
        "inboxQueryOk": inbox_ok, "inboxError": None if inbox_ok else _cli_error_fields(i_res, i_payload),
        "conversationListOk": conv_list_ok, "conversationListError": None if conv_list_ok else _cli_error_fields(c_res, c_payload),
        "historyErrors": history_errors, "checkedCount": len(seeded), "matchedCount": matched, "items": items,
    }


def _run_data_integrity_controls(
    *, mobe_home: Path, before_digests: dict[str, bytes], settings_before: bytes | None, sqlite_before_count: int
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="mobe-data-ctrl-") as raw_tmp:
        ctrl_root = Path(raw_tmp)

        del_copy = ctrl_root / "delete-copy"
        shutil.copytree(mobe_home, del_copy)
        preferred = ("state/inbox.sqlite3", "settings.json")
        target_rel = next((k for k in preferred if k in before_digests and (del_copy / k).is_file()), None)
        if target_rel is None:
            target_rel = next((k for k in sorted(before_digests) if (del_copy / k).is_file()), None)
        if target_rel is None:
            del_ctrl = {"ok": False, "targetFile": None, "reason": "no user file found to delete"}
        else:
            (del_copy / target_rel).unlink()
            del_eval = wusp._evaluate_strict_data_integrity(
                mobe_home=del_copy, before_digests=before_digests, settings_before=settings_before, sqlite_before_count=sqlite_before_count
            )
            missing_list = del_eval.get("missingHomeFiles") or []
            del_ctrl = {
                "ok": del_eval.get("dataIntact") is False and target_rel in missing_list,
                "targetFile": target_rel, "dataIntact": del_eval.get("dataIntact"),
                "namedInMissing": target_rel in missing_list, "reason": del_eval.get("dataIntactReason"),
            }

        corrupt_copy = ctrl_root / "corrupt-copy"
        shutil.copytree(mobe_home, corrupt_copy)
        identity_rel = next(
            (k for k in sorted(before_digests) if ("identity" in k.lower() or "node" in k.lower()) and (corrupt_copy / k).is_file()),
            None,
        )
        if identity_rel is None:
            corrupt_ctrl = {"ok": False, "targetFile": None, "reason": "no identity file found to corrupt"}
        else:
            id_path = corrupt_copy / identity_rel
            id_path.write_bytes(id_path.read_bytes() + b"\nCORRUPT")
            corrupt_eval = wusp._evaluate_strict_data_integrity(
                mobe_home=corrupt_copy, before_digests=before_digests, settings_before=settings_before, sqlite_before_count=sqlite_before_count
            )
            corrupt_ctrl = {
                "ok": corrupt_eval.get("dataIntact") is False and corrupt_eval.get("identityUnchanged") is False,
                "targetFile": identity_rel, "dataIntact": corrupt_eval.get("dataIntact"),
                "identityUnchanged": corrupt_eval.get("identityUnchanged"), "reason": corrupt_eval.get("dataIntactReason"),
            }

    return {
        "controlsPassed": del_ctrl["ok"] is True and corrupt_ctrl["ok"] is True,
        "deleteUserFileControl": del_ctrl, "corruptIdentityControl": corrupt_ctrl,
    }


def _evaluate_old_still_works(
    *, files_before: dict[str, int], files_after: dict[str, int], mobe_exe_before: bool, mobe_exe_after: bool,
    status_res: ap.CmdResult, status_daemon: dict[str, Any], version_res: ap.CmdResult, version_payload: dict[str, Any] | None,
    upgrade_status_res: ap.CmdResult, upgrade_status_payload: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    diff = wr._diff_tool_inventory(files_before, files_after, mobe_exe_before=mobe_exe_before, mobe_exe_after=mobe_exe_after)
    files_identical = mobe_exe_after and diff["missingCount"] == 0 and diff["addedCount"] == 0 and diff["sizeChangedCount"] == 0
    daemon_serving = status_res.returncode == 0 and status_daemon.get("running") is True and status_daemon.get("version") == BASELINE_VERSION
    version_ok = version_res.returncode == 0 and isinstance(version_payload, dict) and version_payload.get("packageVersion") == BASELINE_VERSION
    upgrade_status_ok = upgrade_status_res.returncode == 0 and isinstance(upgrade_status_payload, dict) and upgrade_status_payload.get("ok") is True
    commands_work = version_ok and upgrade_status_ok
    old_works = bool(files_identical and daemon_serving and commands_work)
    detail = {
        "filesIdentical": files_identical, "daemonServing": daemon_serving, "commandsWork": commands_work,
        "versionOk": version_ok, "upgradeStatusOk": upgrade_status_ok,
        "toolFileDiffSummary": {k: diff[k] for k in ("beforeCount", "afterCount", "missingCount", "addedCount", "sizeChangedCount", "firstMissingOrChanged")},
    }
    return old_works, detail


def _poll_manual_post_upgrade(
    *, mobe_bin: Path, cli_env: dict[str, str], target: ap.TargetWheel, initial_pid: Any, initial_epoch: Any
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any], dict[str, bool]]:
    receipt_file = ap._receipt_path(cli_env)
    deadline = time.monotonic() + wr.POST_WAIT_TIMEOUT_SECONDS
    final_receipt: dict[str, Any] | None = None
    final_version: dict[str, Any] | None = None
    final_daemon: dict[str, Any] = {}
    checks = {"receiptMatchesTarget": False, "cliVersionMatchesTarget": False, "differentDaemonServesTarget": False}
    while True:
        final_receipt = ap._project_receipt(ap._read_json_file(receipt_file))
        v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        final_version = ap._project_version(v_payload, v_res)
        d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        final_daemon = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {}

        receipt_ok = isinstance(final_receipt, dict) and final_receipt.get("version") == target.version and final_receipt.get("sha256") == target.sha256
        version_ok = v_res.returncode == 0 and isinstance(final_version, dict) and final_version.get("packageVersion") == target.version
        new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
        different_proc = (
            isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid
            and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
        )
        daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target.version and different_proc
        checks = {"receiptMatchesTarget": receipt_ok, "cliVersionMatchesTarget": version_ok, "differentDaemonServesTarget": daemon_ok}
        if all(checks.values()) or time.monotonic() >= deadline:
            return final_receipt, final_version, final_daemon, checks
        time.sleep(wr.POST_POLL_INTERVAL_SECONDS)


def _evaluate_cross_version_result(
    *, case_id: str, with_agent: bool, update_checks: dict[str, bool], data_report: dict[str, Any],
    sqlite_rows_report: dict[str, Any], messages_report: dict[str, Any] | None, messages_untested_code: str | None,
    controls_report: dict[str, Any], extra_alive_after_update: bool | None, old_still_works: bool | None,
) -> dict[str, Any]:
    if controls_report.get("controlsPassed") is not True:
        return {
            "status": "VOID", "failedStep": "data_integrity_controls", "oldStillWorks": old_still_works,
            "reason": f"{case_id}: negative data-integrity control did not report failure",
        }
    messages_untested = messages_report is None
    all_checks = {
        **update_checks,
        "dataIntact": data_report.get("dataIntact") is True,
        "sqliteTablesPreserved": sqlite_rows_report.get("allTablesPreserved") is True,
        **({} if messages_untested else {"messagesIntact": messages_report.get("ok") is True}),
        **({"extraProcessStillRunning": extra_alive_after_update is True} if with_agent else {}),
    }
    unmet = [k for k, ok in all_checks.items() if not ok]
    if not unmet:
        if messages_untested:
            return {
                "status": "PASS_WITHOUT_MESSAGES", "checks": all_checks, "oldStillWorks": None,
                "reason": f"{case_id}: update, files, SQLite tables, and controls passed; messages UNTESTED (code={messages_untested_code})",
            }
        return {
            "status": "PASS", "checks": all_checks, "oldStillWorks": None,
            "reason": f"{case_id}: upgraded from {BASELINE_VERSION} cleanly; data, SQLite tables, and local messages intact"
            + ("; extra tool python still running" if with_agent else ""),
        }
    return {
        "status": "FAIL", "checks": all_checks, "oldStillWorks": old_still_works,
        "failedStep": "cross_version_update", "reason": f"{case_id} failed: unmet={', '.join(unmet)}; oldStillWorks={old_still_works}",
    }


def _check_old_still_works_live(
    *, mobe_bin: Path, tool_dir: Path, cli_env: dict[str, str], files_before: dict[str, int], mobe_exe_before: bool
) -> tuple[bool, dict[str, Any]]:
    files_after = wr._inventory_tool_folder(tool_dir / "mobe")
    st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
    up_res, up_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env, timeout=30.0)
    old_works, detail = _evaluate_old_still_works(
        files_before=files_before, files_after=files_after, mobe_exe_before=mobe_exe_before, mobe_exe_after=mobe_bin.is_file(),
        status_res=st_res, status_daemon=ap._extract_daemon_info(st_payload) if st_res.returncode == 0 else {},
        version_res=v_res, version_payload=v_payload, upgrade_status_res=up_res, upgrade_status_payload=up_payload,
    )
    cli_errors = {
        k: _cli_error_fields(r, p) for k, r, p in (("daemonStatus", st_res, st_payload), ("version", v_res, v_payload), ("upgradeStatus", up_res, up_payload))
        if r.returncode != 0
    }
    if cli_errors:
        detail["cliErrors"] = cli_errors
    return old_works, detail


def _run_second_update_leftover_check(
    *, wheel_path: Path, base_env: dict[str, str], cli_env: dict[str, str], tool_dir: Path,
    first_right_after: dict[str, Any], first_after_followup: dict[str, Any],
) -> tuple[bool | None, dict[str, Any]]:
    extra_proc: subprocess.Popen[str] | None = None
    mobe_bin: Path | None = None
    report: dict[str, Any] = {"ok": False}
    try:
        with _LoopbackSingleWheelServer(wheel_path, BASELINE_SHA256, track=TARGET_TRACK) as srv:
            ok_reinstall, mobe_bin, tool_dir2, report["reinstallBaseline"] = _install_baseline_with_public_installer(
                base_env, loopback_dl_base=srv.base_url
            )
        if not ok_reinstall or mobe_bin is None or tool_dir2 is None:
            report["failedStep"] = "reinstall_baseline"
            return None, report
        report["beforeSecondUpdate"] = _scan_upgrade_leftovers(tool_dir2)

        st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=cli_env, timeout=180.0)
        report["startBaseline"] = _cli_error_fields(st_res, st_payload)
        if st_res.returncode != 0:
            report["failedStep"] = "start_baseline"
            return None, report

        extra_proc = wusp._spawn_sleeper(wr._tool_python_path(tool_dir2), base_env)
        time.sleep(0.5)
        u_res, u_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=wr.UPGRADE_TIMEOUT_SECONDS)
        report["secondUpgrade"] = mp._project_manual_upgrade(u_payload, u_res)
        report["afterSecondUpdate"] = _scan_upgrade_leftovers(tool_dir2)
        second_ok = u_res.returncode == 0 and isinstance(u_payload, dict) and u_payload.get("ok") is True and u_payload.get("upgraded") is True

        wusp._terminate_proc(extra_proc, base_env)
        extra_proc = None
        fu_res, fu_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=FOLLOWUP_UPGRADE_TIMEOUT_SECONDS)
        report["secondFollowUp"] = mp._project_manual_upgrade(fu_payload, fu_res)
        report["afterSecondFollowUp"] = _scan_upgrade_leftovers(tool_dir2)

        report["ok"] = second_ok
        if not second_ok:
            report["failedStep"] = "second_upgrade"
            return None, report
        piled_up = report["afterSecondUpdate"]["count"] > first_right_after["count"]
        report["piledUpAfterSecondUpdate"] = piled_up
        report["piledUpAfterFollowUp"] = report["afterSecondFollowUp"]["count"] > first_after_followup["count"]
        return piled_up, report
    except Exception as error:
        report["errorType"] = type(error).__name__
        return None, report
    finally:
        wusp._terminate_proc(extra_proc, base_env)
        if mobe_bin is not None:
            wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)


def _run_case(case_id: str, target: ap.TargetWheel, step_box: dict[str, str]) -> dict[str, Any]:
    is_deferred = case_id == "scheduled-unread-deferred"
    is_scheduled = case_id in ("scheduled-clean", "scheduled-with-agent", "scheduled-unread-deferred")
    with_agent = case_id in ("scheduled-with-agent", "manual-with-agent")
    ack_mode = "all" if case_id in ("scheduled-clean", "scheduled-with-agent") else ("leave_one_unread" if is_deferred else "mixed")
    result = wr._base_record(case_id, target)
    result["baseline"] = {"version": BASELINE_VERSION, "sha256": BASELINE_SHA256}
    result["oldStillWorks"] = None
    result["leftoversPileUp"] = None
    result["orgData"] = "UNTESTED"
    result["orgDataReason"] = ORG_DATA_UNTESTED_REASON

    if target.version == BASELINE_VERSION or target.sha256 == BASELINE_SHA256:
        result.update(
            status="VOID",
            failedStep="target_check",
            reason=f"public internal target {target.version} matches baseline {BASELINE_VERSION}; no newer build published yet",
        )
        return result

    base_env = ap._clean_base_env()
    with tempfile.TemporaryDirectory(prefix="mobe-baseline-dl-") as raw_dl_dir:
        step_box["step"] = "download_baseline"
        wheel_path, dl_info = _download_baseline_wheel(Path(raw_dl_dir))
        result["baselineDownload"] = dl_info
        if wheel_path is None:
            result.update(status="VOID", failedStep="download_baseline", reason=f"could not fetch baseline wheel ({dl_info.get('code')})")
            return result

        step_box["step"] = "install_baseline"
        with _LoopbackSingleWheelServer(wheel_path, BASELINE_SHA256, track=TARGET_TRACK) as srv:
            ok_base, mobe_bin, tool_dir, result["baselineInstall"] = _install_baseline_with_public_installer(base_env, loopback_dl_base=srv.base_url)
        if not ok_base or mobe_bin is None or tool_dir is None:
            result.update(status="VOID", failedStep="install_baseline", reason="failed to install baseline 0.5.6.3+gce98c1e with public installer")
            return result

        mobe_home = ap._make_fresh_mobe_home(case_id)
        state_dir = mobe_home / "state"
        cli_env, tool_dir = wr._build_cli_env(base_env, mobe_home)

        step_box["step"] = "initial_version"
        v_res, v_before = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
        result["initialVersion"] = ap._project_version(v_before, v_res)
        if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != BASELINE_VERSION:
            result.update(status="VOID", failedStep="initial_version", reason=f"installed version is not {BASELINE_VERSION}")
            return result

        step_box["step"] = "set_track"
        t_res, t_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "updateTrack", TARGET_TRACK, "--json"], env=cli_env)
        result["setTrack"] = ap._project_config_set(t_payload, t_res)
        if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != TARGET_TRACK:
            result.update(status="FAIL", failedStep="set_track", exitCode=t_res.returncode, reason="mobe config set updateTrack internal failed")
            return result

        clock_state = ap.ClockShiftState()
        daemon_env = dict(cli_env)
        expected_local_date: str | None = None
        init_attempted = False
        initial_pid: Any = None
        extra_proc: subprocess.Popen[str] | None = None
        try:
            step_box["step"] = "init"
            init_attempted = True
            i_res, i_payload = wr._safe_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=cli_env, timeout=180.0)
            result["initResult"] = ap._project_init(i_payload, i_res)
            if i_res.returncode != 0 or not isinstance(i_payload, dict):
                result.update(status="VOID", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
                return result

            step_box["step"] = "seed_settings"
            f_res, f_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "forwarding.mode", "off", "--json"], env=cli_env)
            result["seedForwardingMode"] = ap._project_config_set(f_payload, f_res)
            r_res, r_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "dispatch.reminder", wr.RECOVERY_SETTING_VALUE, "--json"], env=cli_env)
            if r_res.returncode != 0:
                result["seedDispatchReminderError"] = _cli_error_fields(r_res, r_payload)

            step_box["step"] = "seed_messages"
            seed_ok, seeded_messages, seed_report = _seed_local_messages(mobe_bin, cli_env, ack_mode=ack_mode)
            result["messageSeedBefore"] = seed_report
            messages_untested_code: str | None = None
            if not seed_ok:
                messages_untested_code = _first_error_code(seed_report)
                result["messages"] = "UNTESTED"
                result["messagesUntestedCode"] = messages_untested_code

            st0_res, st0_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
            seed_pid = ap._extract_daemon_info(st0_payload).get("pid") if st0_res.returncode == 0 else None

            step_box["step"] = "stop_before_snapshot"
            stopped_before, result["stopBeforeSnapshot"] = _stop_daemon_and_confirm_dead(mobe_bin, cli_env, seed_pid)
            if not stopped_before:
                result.update(status="VOID", failedStep="stop_before_snapshot", reason="daemon could not be stopped cleanly before baseline snapshot")
                return result

            step_box["step"] = "snapshot_before"
            settings_before = wr._file_digest(mobe_home / "settings.json")
            home_data_before = wr._snapshot_home_data(mobe_home)
            sqlite_before = wusp._count_sqlite_files(mobe_home)
            sqlite_rows_before = _snapshot_sqlite_table_rows(mobe_home)

            if is_scheduled:
                step_box["step"] = "clock_shift"
                py_bin = wr._tool_python_path(tool_dir)
                py_bin = py_bin if py_bin.is_file() else Path(sys.executable)
                tz_value = ap._compute_posix_tz_for_target(datetime.now(UTC))
                tz_moved, tz_probe = ap._prove_tz_works(py_bin, cli_env, tz_value)
                if tz_moved:
                    daemon_env["TZ"] = tz_value
                    result["clock"] = {"method": "tz_env", "tzProbe": tz_probe}
                    if isinstance(tz_probe.get("targetLocal"), str):
                        expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
                else:
                    clock_ok, clock_state, shift_details = ap._set_system_clock_to_1515(py_bin, cli_env)
                    result["clock"] = {"method": "system_clock", "tzProbe": tz_probe, "systemClockShift": shift_details}
                    if not clock_ok:
                        result.update(status="BLOCKED", failedStep="clock_shift", reason="could not shift clock before 15:17")
                        return result
                    if isinstance(shift_details.get("afterLocal"), str):
                        expected_local_date = shift_details["afterLocal"].split("T", 1)[0]

            step_box["step"] = "start_after_snapshot"
            start_res, start_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=daemon_env, timeout=180.0)
            result["startAfterSnapshot"] = _cli_error_fields(start_res, start_payload)
            if start_res.returncode != 0:
                result.update(status="VOID", failedStep="start_after_snapshot", exitCode=start_res.returncode, reason="daemon could not restart after baseline snapshot")
                return result
            daemon_started_mono = time.monotonic()

            step_box["step"] = "initial_daemon_status"
            st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
            initial_daemon = ap._extract_daemon_info(st_payload)
            result["initialDaemon"] = initial_daemon
            if st_res.returncode != 0 or initial_daemon.get("running") is not True:
                if st_res.returncode != 0:
                    result["initialDaemonError"] = _cli_error_fields(st_res, st_payload)
                result.update(status="VOID", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="restarted baseline daemon is not serving")
                return result
            initial_pid, initial_epoch = initial_daemon.get("pid"), initial_daemon.get("epoch")

            if is_scheduled:
                step_box["step"] = "upgrade_status_before"
                up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
                for _ in range(2):
                    sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
                    if isinstance(sched, dict) and sched.get("nextRunAt"):
                        break
                    time.sleep(1.0)
                    up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
                result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
                next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
                if not next_ok:
                    result.update(status="VOID", failedStep="upgrade_status_before", reason=next_detail)
                    return result

            files_before = wr._inventory_tool_folder(tool_dir / "mobe")
            mobe_exe_before = mobe_bin.is_file()
            result["leftoversBefore"] = _scan_upgrade_leftovers(tool_dir)

            if with_agent:
                step_box["step"] = "spawn_extra_process"
                extra_proc = wusp._spawn_sleeper(wr._tool_python_path(tool_dir), base_env)
                time.sleep(0.5)
                result["extraProcess"] = {"pid": extra_proc.pid, "aliveBeforeUpdate": wr._is_pid_alive(extra_proc.pid)}
                if not wr._is_pid_alive(extra_proc.pid):
                    result.update(status="VOID", failedStep="spawn_extra_process", reason="extra tool python process did not stay alive before update")
                    return result

            if is_deferred:
                update_checks, update_succeeded = wcvd.run_scheduled_unread_deferred(
                    mobe_bin=mobe_bin, cli_env=cli_env, state_dir=state_dir, target=target, baseline_version=BASELINE_VERSION,
                    operator_identity=OPERATOR_IDENTITY, initial_pid=initial_pid, initial_epoch=initial_epoch,
                    daemon_started_mono=daemon_started_mono, seeded_messages=seeded_messages, result=result,
                    cli_error_fields=_cli_error_fields, poll_manual_post_upgrade=_poll_manual_post_upgrade, step_box=step_box,
                )
            elif is_scheduled:
                step_box["step"] = "wait_scheduled_update"
                ap._poll_until_updated(mobe_bin, cli_env, state_dir, target, initial_pid, initial_epoch, daemon_started_mono, result)
                result["autoRestart"] = wcvd.project_auto_restart(ap._read_json_file(state_dir / "autoupdate-last.json"))
                update_checks = dict(result.get("checks") or {})
                update_succeeded = bool(update_checks) and all(update_checks.values())
            else:
                step_box["step"] = "manual_upgrade"
                u_res, u_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=wr.UPGRADE_TIMEOUT_SECONDS)
                result["manualUpgrade"] = mp._project_manual_upgrade(u_payload, u_res)
                manual_ok = u_res.returncode == 0 and isinstance(u_payload, dict) and u_payload.get("ok") is True and u_payload.get("upgraded") is True
                final_receipt, final_version, final_daemon, post_checks = _poll_manual_post_upgrade(
                    mobe_bin=mobe_bin, cli_env=cli_env, target=target, initial_pid=initial_pid, initial_epoch=initial_epoch,
                )
                result.update(finalReceipt=final_receipt, finalVersion=final_version, finalDaemon=final_daemon)
                update_checks = {"manualCommandOk": manual_ok, **post_checks}
                update_succeeded = all(update_checks.values())

            extra_alive_after: bool | None = None
            if extra_proc is not None:
                extra_alive_after = wr._is_pid_alive(extra_proc.pid)
                result["extraProcess"]["aliveAfterUpdate"] = extra_alive_after

            result["leftoversRightAfter"] = _scan_upgrade_leftovers(tool_dir)

            old_still_works: bool | None = None
            if not update_succeeded:
                step_box["step"] = "check_old_still_works"
                old_still_works, result["oldStillWorksDetail"] = _check_old_still_works_live(
                    mobe_bin=mobe_bin, tool_dir=tool_dir, cli_env=cli_env, files_before=files_before, mobe_exe_before=mobe_exe_before,
                )
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)

            step_box["step"] = "followup_leftover_check"
            if extra_proc is not None:
                wusp._terminate_proc(extra_proc, base_env)
                result["extraProcess"]["endedBeforeFollowUp"] = wr._is_pid_alive(extra_proc.pid) is False
                extra_proc = None
            fu_res, fu_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=FOLLOWUP_UPGRADE_TIMEOUT_SECONDS)
            result["followUpManualUpgrade"] = mp._project_manual_upgrade(fu_payload, fu_res)
            result["leftoversAfterFollowUp"] = _scan_upgrade_leftovers(tool_dir)

            step_box["step"] = "stop_after_update"
            live_pid = (result.get("finalDaemon") or {}).get("pid") if isinstance(result.get("finalDaemon"), dict) else None
            stopped_after, result["stopAfterUpdate"] = _stop_daemon_and_confirm_dead(mobe_bin, cli_env, live_pid)
            if not stopped_after:
                if update_succeeded:
                    result.update(status="VOID", failedStep="stop_after_update", reason="daemon could not be stopped cleanly before post-update snapshot")
                    return result
                for pid in (live_pid, initial_pid):
                    if wr._is_pid_alive(pid):
                        wr._kill_pid(pid, base_env)

            step_box["step"] = "data_integrity_check"
            data_report = wusp._evaluate_strict_data_integrity(
                mobe_home=mobe_home, before_digests=home_data_before, settings_before=settings_before, sqlite_before_count=sqlite_before,
            )
            sqlite_rows_after = _snapshot_sqlite_table_rows(mobe_home)
            sqlite_rows_report = _compare_sqlite_table_rows(sqlite_rows_before, sqlite_rows_after)
            controls_report = _run_data_integrity_controls(
                mobe_home=mobe_home, before_digests=home_data_before, settings_before=settings_before, sqlite_before_count=sqlite_before,
            )
            result["dataIntegrity"] = data_report
            result["dataIntact"] = data_report.get("dataIntact")
            result["sqliteTableRows"] = sqlite_rows_report
            result["dataIntegrityControls"] = controls_report

            messages_report: dict[str, Any] | None = None
            if seed_ok:
                step_box["step"] = "verify_messages_after_update"
                s2_res, s2_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=cli_env, timeout=180.0)
                if s2_res.returncode == 0:
                    messages_report = _verify_local_messages_after_update(mobe_bin, cli_env, seeded_messages)
                    st2_res, st2_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=15.0)
                    st2_pid = ap._extract_daemon_info(st2_payload).get("pid") if st2_res.returncode == 0 else None
                    _stop_daemon_and_confirm_dead(mobe_bin, cli_env, st2_pid)
                else:
                    messages_report = {"ok": False, "checkedCount": len(seeded_messages), "matchedCount": 0, "startError": _cli_error_fields(s2_res, s2_payload)}
                result["messagesAfterUpdate"] = messages_report
                result["messages"] = "PASS" if messages_report.get("ok") is True else "FAIL"

            verdict = _evaluate_cross_version_result(
                case_id=case_id, with_agent=with_agent, update_checks=update_checks, data_report=data_report,
                sqlite_rows_report=sqlite_rows_report, messages_report=messages_report,
                messages_untested_code=messages_untested_code, controls_report=controls_report,
                extra_alive_after_update=extra_alive_after, old_still_works=old_still_works,
            )
            result.update(verdict)
            wr._recheck_target(result, target)

            if case_id == "manual-with-agent":
                step_box["step"] = "second_update_leftover_check"
                piled_up, second_report = _run_second_update_leftover_check(
                    wheel_path=wheel_path, base_env=base_env, cli_env=cli_env, tool_dir=tool_dir,
                    first_right_after=result["leftoversRightAfter"], first_after_followup=result["leftoversAfterFollowUp"],
                )
                result["leftoversPileUp"] = piled_up
                result["secondUpdateLeftoverCheck"] = second_report

            return result
        finally:
            wusp._terminate_proc(extra_proc, base_env)
            if init_attempted:
                wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
                if wr._is_pid_alive(initial_pid):
                    wr._kill_pid(initial_pid, base_env)
                if result.get("status") != "PASS" and "failureDiagnostics" not in result:
                    result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)
            ap._restore_system_clock(clock_state, base_env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Windows cross-version update via the newer staged updater.")
    parser.add_argument("--case", required=True, choices=("scheduled-clean", "scheduled-with-agent", "scheduled-unread-deferred", "manual-with-agent"), help="Case to run.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    args = parser.parse_args(argv)
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    try:
        target = ap._fetch_target_wheel(ap.DEFAULT_INSTALL_BASE, TARGET_TRACK)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "status": "VOID",
            "failedStep": "fetch_target", "errorType": type(error).__name__,
            "orgData": "UNTESTED", "orgDataReason": ORG_DATA_UNTESTED_REASON,
            "reason": f"failed to read target SHA256SUMS ({type(error).__name__})", "times": {"caseStartedAt": ap._utc_now_iso()},
        }
        ap._append_result(results_path, outcome)
        ap._write_summary([outcome])
        return 1

    step_box = {"step": "setup"}
    try:
        outcome = _run_case(args.case, target, step_box)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "status": "FAIL",
            "failedStep": step_box["step"], "errorType": type(error).__name__,
            "oldStillWorks": None, "leftoversPileUp": None,
            "orgData": "UNTESTED", "orgDataReason": ORG_DATA_UNTESTED_REASON,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}", "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
