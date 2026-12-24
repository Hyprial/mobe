# Shared isolation, redaction, SQLite digest, and safe daemon-log diagnostic
# helpers for scripts/verify/org_data_trial.py.
# Public-repo safety contract:
# - Never emits raw stdout/stderr, local filesystem paths, usernames, invites,
#   keys, tokens, or emails.
# - Daemon failure diagnostics emit only allow-listed error codes, integer exit
#   codes, Python exception class names, and relative `mobe/<file>.py:<line>`
#   (or `sitecustomize.py:<line>` / `tests/support/<file>.py:<line>`) frames.
"""Sanitized helpers for the isolated 0.5.6.2 org-data trial."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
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
MAX_DIAG_BYTES = 256 * 1024
MAX_DIAG_ITEMS = 20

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
_EXC_LINE_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt))\b"
)
_FRAME_MOBE_RE = re.compile(
    r'File "[^"]*[\\/](mobe[\\/][A-Za-z0-9_./\\-]+\.py)", line (\d+)'
)
_FRAME_SUPPORT_RE = re.compile(
    r'File "[^"]*[\\/](tests[\\/]support[\\/][A-Za-z0-9_./\\-]+\.py)", line (\d+)'
)
_FRAME_SITECUSTOMIZE_RE = re.compile(
    r'File "[^"]*[\\/](sitecustomize\.py)", line (\d+)'
)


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


def sanitize_enum(value: Any) -> str | None:
    """Allow only short identifier-shaped enum values in public logs."""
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
    homes = (
        _default_forbidden_homes()
        if forbidden_homes is None
        else tuple(Path(item).expanduser().resolve() for item in forbidden_homes)
    )
    for home in homes:
        if resolved == home or resolved.is_relative_to(home):
            raise ValueError("isolated root must reside outside real user home")
    return resolved


def build_isolated_env(
    base_env: Mapping[str, str],
    root: Path,
    *,
    tool_root: Path | None = None,
) -> dict[str, str]:
    """Construct a proxy-free isolated environment rooted under root."""
    resolved = root.resolve()
    tool_base = resolved if tool_root is None else tool_root.resolve()
    env = {
        key: value
        for key, value in base_env.items()
        if key not in _PROXY_VARS and key != "PYTHONPATH"
    }
    user_home = resolved / "user-home"
    env.update(
        {
            "HOME": str(user_home),
            "XDG_CONFIG_HOME": str(tool_base / "xdg-config"),
            "XDG_DATA_HOME": str(tool_base / "xdg-data"),
            "XDG_CACHE_HOME": str(tool_base / "xdg-cache"),
            "LOCALAPPDATA": str(tool_base / "localappdata"),
            "APPDATA": str(tool_base / "appdata"),
            "TMPDIR": str(resolved / "tmp"),
            "TEMP": str(resolved / "tmp"),
            "TMP": str(resolved / "tmp"),
            "UV_TOOL_DIR": str(tool_base / "uv-tools"),
            "UV_TOOL_BIN_DIR": str(tool_base / "uv-bin"),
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


def ensure_support_dirs(root: Path, *, include_tool_dirs: bool = True) -> None:
    """Create support directories outside MOBE_HOME and HARNESS_STATE_DIR."""
    rels = ["user-home", "tmp"]
    if include_tool_dirs:
        rels += [
            "xdg-config",
            "xdg-data",
            "xdg-cache",
            "localappdata",
            "appdata",
            "uv-tools",
            "uv-bin",
        ]
    for rel in rels:
        (root / rel).mkdir(parents=True, exist_ok=True)


def prepend_path(env: Mapping[str, str], directories: list[Path]) -> dict[str, str]:
    """Prepend directories to PATH without duplicating entries."""
    updated = dict(env)
    parts = [str(item) for item in directories]
    if updated.get("PATH"):
        parts.append(updated["PATH"])
    updated["PATH"] = os.pathsep.join(dict.fromkeys(parts))
    return updated


def run_cmd(
    argv: list[str],
    *,
    env: Mapping[str, str],
    cwd: Path | None = None,
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> CmdResult:
    """Run a bounded subprocess capturing stdout and stderr."""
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


def parse_last_json_object(text: str) -> dict[str, Any] | None:
    """Parse the final JSON object from captured command stdout."""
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


def run_mobe_json(
    mobe_bin: Path,
    args: list[str],
    *,
    env: Mapping[str, str],
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> tuple[CmdResult, dict[str, Any] | None]:
    """Execute mobe CLI and parse its JSON response."""
    res = run_cmd([str(mobe_bin), *args], env=env, timeout=timeout)
    return res, parse_last_json_object(res.stdout)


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
    """Remove Phase-1-only sitecustomize.py and PYTHONPATH before stock restart."""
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


def prepare_synthetic_home_code(*, private_dirs: bool) -> str:
    """Return tool-Python script creating a synthetic device-ready home."""
    mkdir_block = (
        "    from mobe.kernel import secure_private_directory\n"
        "    secure_private_directory(home, create=True, mode=0o700)\n"
        "    secure_private_directory(state, create=True, mode=0o700)\n"
        if private_dirs
        else "    home.mkdir(parents=True, exist_ok=True)\n    state.mkdir(parents=True, exist_ok=True)\n"
    )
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
        f"{mkdir_block}"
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


def _append_unique(bucket: list[str], item: str | None) -> None:
    if item and item not in bucket and len(bucket) < MAX_DIAG_ITEMS:
        bucket.append(item)


def _normalize_frame(rel_path: str, line: str) -> str | None:
    normalized = rel_path.replace("\\", "/")
    if ".." in normalized or normalized.startswith("/"):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_./-]+\.py", normalized):
        return None
    return f"{normalized}:{line}"


def _scan_text_for_diagnostics(
    text: str,
    *,
    exception_types: list[str],
    mobe_frames: list[str],
    events: list[str],
    reason_codes: list[str],
) -> None:
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        for pattern in (_FRAME_MOBE_RE, _FRAME_SUPPORT_RE, _FRAME_SITECUSTOMIZE_RE):
            if (match := pattern.search(raw_line)) is not None:
                _append_unique(mobe_frames, _normalize_frame(match.group(1), match.group(2)))
        if (exc_match := _EXC_LINE_RE.match(raw_line)) is not None:
            _append_unique(exception_types, sanitize_code(exc_match.group(1)))
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            _append_unique(events, sanitize_code(parsed.get("event")))
            _append_unique(reason_codes, sanitize_code(parsed.get("code")))
            _append_unique(reason_codes, sanitize_code(parsed.get("errorType")))
            _append_unique(reason_codes, sanitize_code(parsed.get("reason")))


def extract_safe_daemon_diagnostics(
    state_dir: Path, payload: dict[str, Any] | None, *, stderr_text: str = ""
) -> dict[str, Any]:
    """Extract allow-listed error codes, exception types, and mobe file:line frames only."""
    exception_types: list[str] = []
    mobe_frames: list[str] = []
    events: list[str] = []
    reason_codes: list[str] = []
    daemon_exit_code: int | None = None

    if isinstance(payload, dict):
        _append_unique(reason_codes, sanitize_code(payload.get("code")))
        data = payload.get("data")
        if isinstance(data, dict):
            if isinstance(data.get("exitCode"), int):
                daemon_exit_code = data["exitCode"]
            _append_unique(reason_codes, sanitize_code(data.get("errorType")))
            _append_unique(reason_codes, sanitize_code(data.get("reason")))
            raw_events = data.get("daemonEvents")
            if isinstance(raw_events, list):
                for item in raw_events:
                    _append_unique(events, sanitize_code(item))

    if stderr_text:
        _scan_text_for_diagnostics(
            stderr_text[:MAX_DIAG_BYTES],
            exception_types=exception_types,
            mobe_frames=mobe_frames,
            events=events,
            reason_codes=reason_codes,
        )

    log_candidates: list[Path] = []
    if state_dir.is_dir():
        for name in ("daemon-launch.log",):
            candidate = state_dir / name
            if candidate.is_file():
                log_candidates.append(candidate)
        log_candidates.extend(sorted(p for p in state_dir.glob(".daemon-launch.*.log") if p.is_file()))
        logs_dir = state_dir / "logs"
        if logs_dir.is_dir():
            log_candidates.extend(sorted(p for p in logs_dir.rglob("daemon.jsonl*") if p.is_file()))

    for path in log_candidates[:8]:
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        text = raw_bytes[-MAX_DIAG_BYTES:].decode("utf-8", errors="replace")
        _scan_text_for_diagnostics(
            text,
            exception_types=exception_types,
            mobe_frames=mobe_frames,
            events=events,
            reason_codes=reason_codes,
        )

    return {
        "daemonExitCode": daemon_exit_code,
        "exceptionTypes": exception_types,
        "mobeFrames": mobe_frames,
        "events": events,
        "reasonCodes": reason_codes,
    }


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
                table_entries.append({"table": table, "rows": len(rows), "sha256": hasher.hexdigest()})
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
        "phase": sanitize_enum(source.get("phase")),
        "version": sanitize_enum(source.get("version")),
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
        (row for row in orgs if isinstance(row, dict) and row.get("org") == expected_org),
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
        "role": sanitize_enum(matched.get("role")) if matched is not None else None,
        "state": sanitize_enum(matched.get("state")) if matched is not None else None,
        "devices": matched.get("devices") if matched is not None and isinstance(matched.get("devices"), int) else None,
    }
