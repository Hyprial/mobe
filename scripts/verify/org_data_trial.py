#!/usr/bin/env python3
# Small isolated feasibility trial for 0.5.6.2 organization persistence on
# hosted GitHub Linux and Windows runners.
#
# Scope and test wiring:
# - Installs the public 0.5.6.2 wheel from https://dl.hyprial.com (track
#   stable) using the installer from the v0.5.6.2 tag in this checkout, into
#   isolated UV_TOOL_DIR / UV_TOOL_BIN_DIR / XDG_CONFIG_HOME paths under --root.
# - Never modifies product code or the installed 0.5.6.2 package, never copies
#   an existing home, never logs in, and never connects to staging or
#   production auth/relay services.
# - Layer 1 wiring (synthetic ready home): invokes the installed 0.5.6.2 tool
#   Python to run the product's own four writers (mint_node_id,
#   write_settings_identity with synthetic https://issuer.example.test,
#   write_device_record, OperationService.accept_initialize/mark_initialize)
#   and writes .test-ready-home cross-platform without POSIX-only os.fchmod.
# - Layer 2 wiring (Phase 1 only): installs a scoped sitecustomize.py fenced
#   to sys.argv[1:3] == ["daemon", "run"], the isolated MOBE_HOME and
#   HARNESS_STATE_DIR, MOBE_NETWORK_ISOLATED=1, and mobe.__file__ inside
#   UV_TOOL_DIR. It activates tests.support.org_registry_claim.registry_claim_fixture
#   only around run_off_turn_create_claim while keeping the real daemon
#   network_isolated=True (no Tailnet, no BetterAuth, no relay traffic).
# - Before Phase 3 restart, sitecustomize.py is deleted and PYTHONPATH is
#   removed, so the restart and post-restart `mobe org list --json` run on the
#   unmodified 0.5.6.2 daemon with zero test wiring active.
# - Public-repo log discipline: every subprocess captures stdout/stderr; the
#   script prints only one JSON object containing verdicts, booleans, error
#   codes, table row counts, and SHA-256 digests (zero invites, keys, tokens,
#   emails, URLs, or local filesystem paths).
"""Isolated 0.5.6.2 org create and restart persistence trial."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any

BASELINE_TAG = "v0.5.6.2"
BASELINE_VERSION = "0.5.6.2"
DEFAULT_INSTALL_BASE = "https://dl.hyprial.com"
DEFAULT_ORG_NAME = "trial-org"
DEFAULT_OWNER = "trial-owner"
SYNTHETIC_ISSUER = "https://issuer.example.test"
SQLITE_HEADER = b"SQLite format 3\x00"
INSTALL_TIMEOUT_SECONDS = 600.0
COMMAND_TIMEOUT_SECONDS = 120.0
TIMEOUT_EXIT_CODE = 124

_PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
_SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_ENUM_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass(frozen=True)
class CmdResult:
    """Bounded subprocess outcome without unhandled timeout exceptions."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def sha256_text(value: str) -> str:
    """Return lowercase SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sanitize_code(value: Any) -> str | None:
    """Allow only short identifier-shaped error or status codes in public logs."""
    if isinstance(value, str) and _SAFE_CODE_RE.fullmatch(value):
        return value
    return None


def _sanitize_enum(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_ENUM_RE.fullmatch(value):
        return value
    return None


def _default_forbidden_homes() -> tuple[Path, ...]:
    candidates: list[Path] = [Path.home().resolve()]
    for key in ("HOME", "USERPROFILE"):
        raw = os.environ.get(key)
        if raw:
            candidates.append(Path(raw).expanduser().resolve())
    try:
        import pwd

        candidates.append(Path(pwd.getpwuid(os.getuid()).pw_dir).resolve())
    except (ImportError, KeyError, AttributeError):
        pass
    deduped: list[Path] = []
    for item in candidates:
        if item not in deduped:
            deduped.append(item)
    return tuple(deduped)


def validate_isolated_root(
    root: Path | str, *, forbidden_homes: tuple[Path, ...] | None = None
) -> Path:
    """Resolve root and refuse any path inside the caller's real home."""
    resolved = Path(root).expanduser().resolve()
    homes = _default_forbidden_homes() if forbidden_homes is None else tuple(
        Path(item).expanduser().resolve() for item in forbidden_homes
    )
    for home in homes:
        if resolved == home or resolved.is_relative_to(home):
            raise ValueError("isolated root must reside outside real user home")
    return resolved


def build_isolated_env(base_env: Mapping[str, str], root: Path) -> dict[str, str]:
    """Construct a proxy-free isolated environment rooted under root."""
    resolved = root.resolve()
    env = {
        key: value
        for key, value in base_env.items()
        if key not in _PROXY_VARS and key != "PYTHONPATH"
    }
    user_home = resolved / "user-home"
    xdg_config = resolved / "xdg-config"
    xdg_data = resolved / "xdg-data"
    xdg_cache = resolved / "xdg-cache"
    local_appdata = resolved / "localappdata"
    appdata = resolved / "appdata"
    tmp_dir = resolved / "tmp"
    uv_tools = resolved / "uv-tools"
    uv_bin = resolved / "uv-bin"
    env.update(
        {
            "HOME": str(user_home),
            "XDG_CONFIG_HOME": str(xdg_config),
            "XDG_DATA_HOME": str(xdg_data),
            "XDG_CACHE_HOME": str(xdg_cache),
            "LOCALAPPDATA": str(local_appdata),
            "APPDATA": str(appdata),
            "TMPDIR": str(tmp_dir),
            "TEMP": str(tmp_dir),
            "TMP": str(tmp_dir),
            "UV_TOOL_DIR": str(uv_tools),
            "UV_TOOL_BIN_DIR": str(uv_bin),
            "MOBE_HOME": str(resolved / "home"),
            "HARNESS_STATE_DIR": str(resolved / "state"),
            "MOBE_NETWORK_ISOLATED": "1",
            "MOBE_SERVICE_AUTOINSTALL": "0",
            "MOBE_DAEMON_AUTOSTART": "0",
            "MOBE_USAGE_DISABLE": "1",
            "NO_COLOR": "1",
            "PYTHONUTF8": "1",
        }
    )
    if sys.platform == "win32" or "USERPROFILE" in base_env:
        env["USERPROFILE"] = str(user_home)
    return env


def _ensure_support_dirs(root: Path) -> None:
    for rel in (
        "user-home",
        "xdg-config",
        "xdg-data",
        "xdg-cache",
        "localappdata",
        "appdata",
        "tmp",
        "uv-tools",
        "uv-bin",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)


def _prepend_path(env: dict[str, str], directories: list[Path]) -> dict[str, str]:
    updated = dict(env)
    parts = [str(item) for item in directories]
    if updated.get("PATH"):
        parts.append(updated["PATH"])
    updated["PATH"] = os.pathsep.join(dict.fromkeys(parts))
    return updated


def _run_cmd(
    argv: list[str],
    *,
    env: Mapping[str, str],
    cwd: Path | None = None,
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> CmdResult:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return CmdResult(returncode=TIMEOUT_EXIT_CODE, stdout=out, stderr=err, timed_out=True)
    return CmdResult(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        timed_out=False,
    )


def _parse_last_json_object(text: str) -> dict[str, Any] | None:
    for candidate in (text.strip(), *(line.strip() for line in reversed(text.splitlines()))):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _run_mobe_json(
    mobe_bin: Path,
    args: list[str],
    *,
    env: Mapping[str, str],
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> tuple[CmdResult, dict[str, Any] | None]:
    res = _run_cmd([str(mobe_bin), *args], env=env, timeout=timeout)
    return res, _parse_last_json_object(res.stdout)


def install_scoped_registry_fixture(
    env: dict[str, str], root: Path, repo_root: Path, tool_dir: Path
) -> Path:
    """Write a Phase-1-only sitecustomize.py fenced to this isolated daemon."""
    resolved_root = root.resolve()
    resolved_tool = tool_dir.resolve()
    resolved_repo = repo_root.resolve()
    if (
        Path(env["MOBE_HOME"]).resolve() != resolved_root / "home"
        or Path(env["HARNESS_STATE_DIR"]).resolve() != resolved_root / "state"
        or env.get("MOBE_NETWORK_ISOLATED") != "1"
    ):
        raise ValueError("scoped registry fixture requires isolated MOBE_HOME, HARNESS_STATE_DIR, and MOBE_NETWORK_ISOLATED=1")

    hook_dir = resolved_root / "org-registry-fixture"
    hook_dir.mkdir(parents=True, exist_ok=True)
    startup = hook_dir / "sitecustomize.py"
    code = (
        "import os\n"
        "from pathlib import Path\n"
        "import sys\n\n"
        "def _activate() -> None:\n"
        "    if sys.argv[1:3] != ['daemon', 'run']:\n"
        "        return\n"
        f"    expected_home = Path({str(resolved_root / 'home')!r}).resolve()\n"
        f"    expected_state = Path({str(resolved_root / 'state')!r}).resolve()\n"
        f"    expected_tool = Path({str(resolved_tool)!r}).resolve()\n"
        "    if (\n"
        "        Path(os.environ.get('MOBE_HOME', '')).resolve() != expected_home\n"
        "        or Path(os.environ.get('HARNESS_STATE_DIR', '')).resolve() != expected_state\n"
        "        or os.environ.get('MOBE_NETWORK_ISOLATED') != '1'\n"
        "    ):\n"
        "        return\n"
        "    import mobe\n"
        "    if not Path(mobe.__file__).resolve().is_relative_to(expected_tool):\n"
        "        raise SystemExit('refused: mobe did not load from installed tool dir')\n"
        "    from tests.support.org_registry_claim import registry_claim_fixture\n"
        "    registry_claim_fixture().start()\n\n"
        "_activate()\n"
    )
    startup.write_text(code, encoding="utf-8", newline="\n")
    env["PYTHONPATH"] = os.pathsep.join([str(hook_dir), str(resolved_repo)])
    return startup


def remove_scoped_registry_fixture(env: dict[str, str], root: Path) -> None:
    """Remove Phase-1-only sitecustomize.py and PYTHONPATH before Phase 3."""
    env.pop("PYTHONPATH", None)
    hook_dir = root.resolve() / "org-registry-fixture"
    if hook_dir.exists():
        shutil.rmtree(hook_dir, ignore_errors=True)


def classify_installer_failure(stderr: str) -> str:
    """Map installer stderr to a closed set of public-safe failure codes."""
    lower = stderr.lower()
    if "http 404" in lower or "sha256sums missing" in lower:
        return "sha256sums_404"
    if "sha-256 mismatch" in lower or "sha256 mismatch" in lower:
        return "sha256_mismatch"
    if "uv tool install failed" in lower:
        return "uv_install_failed"
    if "installed version mismatch" in lower:
        return "version_mismatch"
    if "uv tool dir" in lower:
        return "tool_dir_error"
    return "installer_failed"


def _prepare_synthetic_home_code() -> str:
    return (
        "import hashlib, json, os, sys\n"
        "from pathlib import Path\n"
        "from uuid import uuid4\n"
        "try:\n"
        "    import mobe\n"
        "    from mobe.core.app.onboarding.operations import OperationService\n"
        "    from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface\n"
        "    from mobe.identity import DeviceRecord, HomeBinding, write_device_record, write_settings_identity\n"
        "    from mobe.kernel.impl.primitives.node_identity import mint_node_id\n"
        "    home = Path(sys.argv[1]).resolve()\n"
        "    state = Path(sys.argv[2]).resolve()\n"
        "    tool_dir = Path(sys.argv[3]).resolve()\n"
        "    owner = sys.argv[4]\n"
        "    issuer = sys.argv[5]\n"
        "    mobe_from_tool = Path(mobe.__file__).resolve().is_relative_to(tool_dir)\n"
        "    if not mobe_from_tool:\n"
        "        print(json.dumps({'ok': False, 'errorType': 'ToolDirMismatch'}))\n"
        "        raise SystemExit(1)\n"
        "    home.mkdir(parents=True, exist_ok=True)\n"
        "    state.mkdir(parents=True, exist_ok=True)\n"
        "    user_id = uuid4().hex\n"
        "    device_uid = uuid4().hex\n"
        "    node_id = mint_node_id(home)\n"
        "    write_settings_identity(\n"
        "        owner,\n"
        "        mode='oidc',\n"
        "        issuer=issuer,\n"
        "        user_id=user_id,\n"
        "        username=owner,\n"
        "        home_account=HomeBinding(issuer=issuer, user_id=user_id, owner=owner),\n"
        "        environ={},\n"
        "        mobe_home=home,\n"
        "    )\n"
        "    write_device_record(\n"
        "        home,\n"
        "        DeviceRecord(\n"
        "            device_id=node_id,\n"
        "            owner=owner,\n"
        "            server_public='nodekey:test-ready-server-public',\n"
        "            client_public='nodekey:test-ready-client-public',\n"
        "            key_generation=1,\n"
        "            device_uid=device_uid,\n"
        "            name='test-ready-device',\n"
        "        ),\n"
        "    )\n"
        "    service = OperationService.open(state / 'onboarding')\n"
        "    ctx = CallContext(\n"
        "        surface=Surface('home-binding', 'host-control', 'view', 'test-ready-1'),\n"
        "        phase='bootstrap',\n"
        "        caller='local-bootstrap',\n"
        "        owner=owner,\n"
        "    )\n"
        "    rec = service.accept_initialize(\n"
        "        ctx,\n"
        "        'test-ready-initialize-key-0001',\n"
        "        f'op-init-{uuid4().hex[:12]}',\n"
        "        f'rcpt-init-{uuid4().hex[:12]}',\n"
        "        promotion=lambda _record: None,\n"
        "    )\n"
        "    service.mark_initialize(ctx, rec.operation_id, 'completed')\n"
        "    marker = home / '.test-ready-home'\n"
        "    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL\n"
        "    if hasattr(os, 'O_NOFOLLOW'):\n"
        "        flags |= os.O_NOFOLLOW\n"
        "    fd = os.open(marker, flags, 0o600)\n"
        "    try:\n"
        "        if hasattr(os, 'fchmod'):\n"
        "            os.fchmod(fd, 0o600)\n"
        "        with os.fdopen(fd, 'wb', closefd=True) as handle:\n"
        "            fd = -1\n"
        "            handle.write(f'test-ready-home\\nowner={owner}\\nnode_id={node_id}\\n'.encode('utf-8'))\n"
        "            handle.flush()\n"
        "            os.fsync(handle.fileno())\n"
        "    finally:\n"
        "        if fd != -1:\n"
        "            os.close(fd)\n"
        "    print(json.dumps({\n"
        "        'ok': True,\n"
        "        'mobeFromToolDir': mobe_from_tool,\n"
        "        'nodeIdDigest': hashlib.sha256(node_id.encode('utf-8')).hexdigest()[:16],\n"
        "    }))\n"
        "except Exception as exc:\n"
        "    print(json.dumps({'ok': False, 'errorType': type(exc).__name__}))\n"
        "    raise SystemExit(1)\n"
    )


def _encode_sqlite_cell(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"b64": base64.b64encode(value).decode("ascii")}
    return value


def _is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(len(SQLITE_HEADER)) == SQLITE_HEADER
    except OSError:
        return False


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def snapshot_sqlite_tables(root: Path) -> list[dict[str, Any]]:
    """Collect per-table row counts and SHA-256 digests without leaking paths or values."""
    resolved = root.resolve()
    found: list[tuple[str, str, Path]] = []
    for scope in ("home", "state"):
        base = resolved / scope
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            current = Path(dirpath)
            for name in sorted(filenames):
                candidate = current / name
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                if _is_sqlite_file(candidate):
                    rel = candidate.relative_to(base).as_posix()
                    found.append((scope, rel, candidate))

    snapshots: list[dict[str, Any]] = []
    for scope, rel, db_path in found:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            table_entries: list[dict[str, Any]] = []
            for table in tables:
                quoted = _quote_ident(table)
                rows = conn.execute(f"SELECT * FROM {quoted}").fetchall()
                canonical_rows = sorted(
                    json.dumps(
                        [_encode_sqlite_cell(cell) for cell in row],
                        separators=(",", ":"),
                        sort_keys=True,
                        ensure_ascii=True,
                    )
                    for row in rows
                )
                hasher = hashlib.sha256()
                for encoded in canonical_rows:
                    hasher.update(encoded.encode("utf-8"))
                    hasher.update(b"\n")
                table_entries.append(
                    {
                        "table": table,
                        "rows": len(rows),
                        "sha256": hasher.hexdigest(),
                    }
                )
        finally:
            conn.close()
        snapshots.append(
            {
                "scope": scope,
                "db": db_path.name,
                "pathDigest": sha256_text(f"{scope}:{rel}")[:12],
                "tables": table_entries,
            }
        )
    return snapshots


def compare_sqlite_snapshots(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[str, Any]:
    """Compare two SQLite inventories by table row counts and SHA-256 digests."""
    def _index(items: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
        mapping: dict[str, tuple[int, str]] = {}
        for entry in items:
            scope = str(entry["scope"])
            db_name = str(entry["db"])
            for table in entry["tables"]:
                key = f"{scope}:{db_name}:{table['table']}"
                mapping[key] = (int(table["rows"]), str(table["sha256"]))
        return mapping

    idx_before = _index(before)
    idx_after = _index(after)
    changed = sorted(
        key
        for key in (idx_before.keys() | idx_after.keys())
        if idx_before.get(key) != idx_after.get(key)
    )
    return {
        "dbCountBefore": len(before),
        "dbCountAfter": len(after),
        "tableCountBefore": len(idx_before),
        "tableCountAfter": len(idx_after),
        "changedTables": changed,
    }


def summarize_daemon_start(
    payload: dict[str, Any] | None, res: CmdResult
) -> tuple[dict[str, Any], tuple[str | None, int | None]]:
    """Summarize daemon start without exposing local paths or raw text."""
    if not isinstance(payload, dict):
        return (
            {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out},
            (None, None),
        )
    source = payload["daemon"] if isinstance(payload.get("daemon"), dict) else payload
    epoch = source.get("epoch") if isinstance(source.get("epoch"), str) else None
    pid = source.get("pid") if isinstance(source.get("pid"), int) else None
    summary: dict[str, Any] = {
        "ok": payload.get("ok") is True and res.returncode == 0,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "running": source.get("running") is True,
        "phase": _sanitize_enum(source.get("phase")),
        "version": _sanitize_enum(source.get("version")),
        "epochDigest": sha256_text(epoch)[:16] if epoch else None,
        "code": sanitize_code(payload.get("code")),
    }
    return summary, (epoch, pid)


def summarize_org_create(
    payload: dict[str, Any] | None, res: CmdResult, *, expected_name: str
) -> tuple[dict[str, Any], tuple[str, str] | None]:
    """Summarize org.create with hashes and booleans only."""
    if not isinstance(payload, dict):
        return (
            {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out},
            None,
        )
    org = payload.get("org") if isinstance(payload.get("org"), str) and payload.get("org") else None
    space_id = payload.get("spaceId") if isinstance(payload.get("spaceId"), str) and payload.get("spaceId") else None
    acl_space_id = payload.get("aclSpaceId") if isinstance(payload.get("aclSpaceId"), str) and payload.get("aclSpaceId") else None
    ok = payload.get("ok") is True and res.returncode == 0 and org is not None and space_id is not None
    summary: dict[str, Any] = {
        "ok": ok,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "code": sanitize_code(payload.get("code")),
        "orgDigest": sha256_text(org)[:16] if org else None,
        "spaceIdDigest": sha256_text(space_id)[:16] if space_id else None,
        "aclSpaceIdDigest": sha256_text(acl_space_id)[:16] if acl_space_id else None,
        "nameMatches": payload.get("name") == expected_name,
        "tailnetInitialized": payload.get("tailnetInitialized") is True,
        "publishedIsNone": payload.get("published") is None,
    }
    created_ref = (org, space_id) if ok and org is not None and space_id is not None else None
    return summary, created_ref


def summarize_org_list(
    payload: dict[str, Any] | None,
    res: CmdResult,
    *,
    expected_org: str,
    expected_space_id: str,
    expected_name: str,
) -> dict[str, Any]:
    """Summarize org.list with counts, match booleans, and safe enums only."""
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    orgs = payload.get("orgs") if isinstance(payload.get("orgs"), list) else []
    left_orgs = payload.get("leftOrgs") if isinstance(payload.get("leftOrgs"), list) else []
    matched = next(
        (
            row
            for row in orgs
            if isinstance(row, dict) and row.get("org") == expected_org
        ),
        None,
    )
    return {
        "ok": payload.get("ok") is True and res.returncode == 0,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "code": sanitize_code(payload.get("code")),
        "orgCount": len(orgs),
        "leftOrgCount": len(left_orgs),
        "createdOrgPresent": matched is not None,
        "spaceIdMatched": matched is not None and matched.get("spaceId") == expected_space_id,
        "nameMatches": matched is not None and matched.get("name") == expected_name,
        "role": _sanitize_enum(matched.get("role")) if matched is not None else None,
        "state": _sanitize_enum(matched.get("state")) if matched is not None else None,
        "devices": matched.get("devices") if matched is not None and isinstance(matched.get("devices"), int) else None,
    }


def _extract_tag_installer(repo_root: Path, dest_dir: Path, base_env: Mapping[str, str]) -> Path:
    installer_name = "install.ps1" if sys.platform == "win32" else "install.sh"
    res = _run_cmd(
        ["git", "show", f"{BASELINE_TAG}:{installer_name}"],
        env=base_env,
        cwd=repo_root,
        timeout=30.0,
    )
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"could not extract {BASELINE_TAG}:{installer_name}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / installer_name
    path.write_text(res.stdout, encoding="utf-8", newline="\n")
    return path


def _install_baseline_0562(
    repo_root: Path, root: Path, env: dict[str, str], base_env: Mapping[str, str]
) -> tuple[bool, Path | None, Path | None, Path | None, dict[str, Any]]:
    uv_path = shutil.which("uv", path=env.get("PATH"))
    if not uv_path:
        return False, None, None, None, {"ok": False, "code": "uv_missing"}
    installer_dir = root / "tmp" / "installer-0562"
    try:
        installer = _extract_tag_installer(repo_root, installer_dir, base_env)
    except RuntimeError:
        return False, None, None, None, {"ok": False, "code": "tag_installer_missing"}

    install_env = {
        **_prepend_path(env, [root / "uv-bin", Path(uv_path).parent]),
        "MOBE_TRACK": "stable",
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

    res = _run_cmd(argv, env=install_env, timeout=INSTALL_TIMEOUT_SECONDS)
    info: dict[str, Any] = {
        "ok": res.returncode == 0,
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "code": None if res.returncode == 0 else classify_installer_failure(res.stderr),
    }
    if res.returncode != 0:
        return False, None, None, None, info

    tool_dir = (root / "uv-tools").resolve()
    tool_bin_dir = (root / "uv-bin").resolve()
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    tool_python = tool_dir / "mobe" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not mobe_bin.is_file():
        info.update(ok=False, code="mobe_binary_missing")
        return False, None, None, None, info
    if not tool_python.is_file():
        info.update(ok=False, code="tool_python_missing")
        return False, None, None, None, info
    return True, mobe_bin, tool_python, tool_dir, info


def run_trial(repo_root: Path, root: Path, *, org_name: str = DEFAULT_ORG_NAME) -> dict[str, Any]:
    """Run the isolated 0.5.6.2 install, org create, stop, restart, and verify sequence."""
    resolved_root = validate_isolated_root(root)
    if resolved_root.exists():
        shutil.rmtree(resolved_root)
    resolved_root.mkdir(parents=True, exist_ok=True)
    _ensure_support_dirs(resolved_root)

    base_env = {k: v for k, v in os.environ.items() if k not in _PROXY_VARS}
    env = build_isolated_env(base_env, resolved_root)
    steps: dict[str, Any] = {}
    result: dict[str, Any] = {
        "verdict": "FAIL",
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "targetVersion": BASELINE_VERSION,
        "steps": steps,
        "wiring": {
            "phase1": [
                "synthetic_ready_home_via_0562_product_writers",
                "scoped_sitecustomize_org_registry_claim_fixture",
            ],
            "phase3WiringActive": False,
        },
    }

    mobe_bin: Path | None = None
    daemon_may_run = False
    try:
        installed, mobe_bin, tool_python, tool_dir, install_step = _install_baseline_0562(
            repo_root, resolved_root, env, base_env
        )
        steps["install0562"] = install_step
        if not installed or mobe_bin is None or tool_python is None or tool_dir is None:
            return result

        cli_env = _prepend_path(env, [mobe_bin.parent])
        ver_res, ver_payload = _run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
        pkg_version = _sanitize_enum(ver_payload.get("packageVersion")) if isinstance(ver_payload, dict) else None
        steps["version"] = {
            "ok": isinstance(ver_payload, dict) and ver_payload.get("ok") is True and ver_res.returncode == 0,
            "returncode": ver_res.returncode,
            "timedOut": ver_res.timed_out,
            "packageVersion": pkg_version,
            "installKind": _sanitize_enum(ver_payload.get("installKind")) if isinstance(ver_payload, dict) else None,
            "track": _sanitize_enum(ver_payload.get("track")) if isinstance(ver_payload, dict) else None,
        }
        if not steps["version"]["ok"] or pkg_version != BASELINE_VERSION:
            result["verdict"] = "BLOCKED"
            steps["version"]["code"] = "baseline_version_mismatch"
            return result

        prep_res = _run_cmd(
            [
                str(tool_python),
                "-c",
                _prepare_synthetic_home_code(),
                str(resolved_root / "home"),
                str(resolved_root / "state"),
                str(tool_dir),
                DEFAULT_OWNER,
                SYNTHETIC_ISSUER,
            ],
            env=cli_env,
            timeout=60.0,
        )
        prep_payload = _parse_last_json_object(prep_res.stdout)
        steps["prepareSyntheticHome"] = {
            "ok": prep_res.returncode == 0 and isinstance(prep_payload, dict) and prep_payload.get("ok") is True,
            "returncode": prep_res.returncode,
            "timedOut": prep_res.timed_out,
            "mobeFromToolDir": isinstance(prep_payload, dict) and prep_payload.get("mobeFromToolDir") is True,
            "nodeIdDigest": _sanitize_enum(prep_payload.get("nodeIdDigest")) if isinstance(prep_payload, dict) else None,
            "errorType": _sanitize_enum(prep_payload.get("errorType")) if isinstance(prep_payload, dict) else None,
        }
        if not steps["prepareSyntheticHome"]["ok"]:
            return result

        phase1_env = dict(cli_env)
        install_scoped_registry_fixture(phase1_env, resolved_root, repo_root, tool_dir)

        start1_res, start1_payload = _run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=phase1_env)
        start1_summary, (epoch1, pid1) = summarize_daemon_start(start1_payload, start1_res)
        steps["phase1DaemonStart"] = start1_summary
        if not start1_summary["ok"]:
            return result
        daemon_may_run = True

        create_res, create_payload = _run_mobe_json(
            mobe_bin, ["org", "create", org_name, "--json"], env=phase1_env
        )
        create_summary, created_ref = summarize_org_create(
            create_payload, create_res, expected_name=org_name
        )
        steps["phase1OrgCreate"] = create_summary
        if not create_summary["ok"] or created_ref is None:
            return result
        created_org, created_space_id = created_ref

        list1_res, list1_payload = _run_mobe_json(mobe_bin, ["org", "list", "--json"], env=phase1_env)
        list1_summary = summarize_org_list(
            list1_payload,
            list1_res,
            expected_org=created_org,
            expected_space_id=created_space_id,
            expected_name=org_name,
        )
        steps["phase1OrgList"] = list1_summary

        stop1_res, stop1_payload = _run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=phase1_env)
        steps["phase1DaemonStop"] = {
            "ok": stop1_res.returncode == 0 and isinstance(stop1_payload, dict) and stop1_payload.get("ok") is True,
            "returncode": stop1_res.returncode,
            "timedOut": stop1_res.timed_out,
            "code": sanitize_code(stop1_payload.get("code")) if isinstance(stop1_payload, dict) else None,
        }
        if not steps["phase1DaemonStop"]["ok"]:
            return result
        daemon_may_run = False

        remove_scoped_registry_fixture(phase1_env, resolved_root)
        sqlite_before = snapshot_sqlite_tables(resolved_root)

        phase3_env = dict(cli_env)
        phase3_env.pop("PYTHONPATH", None)
        start3_res, start3_payload = _run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=phase3_env)
        start3_summary, (epoch3, pid3) = summarize_daemon_start(start3_payload, start3_res)
        steps["phase3DaemonStart"] = start3_summary
        if not start3_summary["ok"]:
            return result
        daemon_may_run = True

        list3_res, list3_payload = _run_mobe_json(mobe_bin, ["org", "list", "--json"], env=phase3_env)
        list3_summary = summarize_org_list(
            list3_payload,
            list3_res,
            expected_org=created_org,
            expected_space_id=created_space_id,
            expected_name=org_name,
        )
        steps["phase3OrgList"] = list3_summary

        stop3_res, stop3_payload = _run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=phase3_env)
        steps["phase3DaemonStop"] = {
            "ok": stop3_res.returncode == 0 and isinstance(stop3_payload, dict) and stop3_payload.get("ok") is True,
            "returncode": stop3_res.returncode,
            "timedOut": stop3_res.timed_out,
            "code": sanitize_code(stop3_payload.get("code")) if isinstance(stop3_payload, dict) else None,
        }
        if steps["phase3DaemonStop"]["ok"]:
            daemon_may_run = False

        status3_res, status3_payload = _run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=phase3_env)
        daemon_obj = status3_payload.get("daemon") if isinstance(status3_payload, dict) and isinstance(status3_payload.get("daemon"), dict) else {}
        steps["phase3DaemonStopped"] = {
            "ok": status3_res.returncode == 0 and isinstance(status3_payload, dict) and status3_payload.get("ok") is True and daemon_obj.get("running") is False,
            "running": daemon_obj.get("running") is True,
        }

        sqlite_after = snapshot_sqlite_tables(resolved_root)
        sqlite_diff = compare_sqlite_snapshots(sqlite_before, sqlite_after)
        epoch_changed = (
            (epoch1 is not None and epoch3 is not None and epoch1 != epoch3)
            or (pid1 is not None and pid3 is not None and pid1 != pid3)
        )
        result["persistence"] = {
            "createdOrgMatchedBeforeRestart": bool(
                list1_summary.get("ok")
                and list1_summary.get("createdOrgPresent")
                and list1_summary.get("spaceIdMatched")
                and list1_summary.get("nameMatches")
            ),
            "createdOrgMatchedAfterRestart": bool(
                list3_summary.get("ok")
                and list3_summary.get("createdOrgPresent")
                and list3_summary.get("spaceIdMatched")
                and list3_summary.get("nameMatches")
                and list3_summary.get("role") == "owner"
                and list3_summary.get("state") == "active"
            ),
            "daemonRestarted": epoch_changed,
            "sqliteBeforeRestart": sqlite_before,
            "sqliteAfterRestart": sqlite_after,
            "sqliteComparison": sqlite_diff,
        }

        all_passed = (
            result["persistence"]["createdOrgMatchedBeforeRestart"]
            and result["persistence"]["createdOrgMatchedAfterRestart"]
            and result["persistence"]["daemonRestarted"]
            and steps["phase3DaemonStop"]["ok"]
            and steps["phase3DaemonStopped"]["ok"]
            and create_summary["tailnetInitialized"] is False
            and create_summary["publishedIsNone"] is True
            and sqlite_diff["dbCountBefore"] > 0
            and sqlite_diff["dbCountAfter"] > 0
        )
        result["verdict"] = "PASS" if all_passed else "FAIL"
        return result
    finally:
        if daemon_may_run and mobe_bin is not None:
            cleanup_env = _prepend_path(env, [mobe_bin.parent])
            cleanup_env.pop("PYTHONPATH", None)
            _run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cleanup_env, timeout=30.0)


def _default_root() -> Path:
    token = secrets.token_hex(4)
    if sys.platform == "win32":
        runner_temp = os.environ.get("RUNNER_TEMP")
        base = Path(runner_temp) if runner_temp else Path(tempfile.gettempdir())
        return base / f"mobe-org-trial-{token}"
    return Path("/tmp") / f"mobe-org-trial-{token}"


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint emitting a single sanitized JSON report."""
    parser = argparse.ArgumentParser(description="Isolated 0.5.6.2 org create and restart persistence trial.")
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
