# Decision record (E2E-034 unexpected-error redaction, 2026-12-11):
# - Isolates pure unexpected-exception classification and errno/role/where
#   formatting from run-org-network-membership.py so every E2E-034 code file
#   stays well under the 1000-line structural limit.
# - Pure functions only: performs no filesystem I/O beyond os.fspath/os.fsdecode
#   and lexical posixpath normalization, so path comparison never touches disk,
#   never follows symlinks, and never raises on missing or hostile paths.
# - Strict allowlist redaction: raw paths, exception messages, and tracebacks
#   are never printed, logged, or stored. Errno names come solely from
#   errno.errorcode, roles come from a fixed 15-value enum, and where= takes
#   only the innermost contract/e2e frame's <stem>.<co_qualname> matching
#   [A-Za-z0-9_.<>-]{1,96} (ASCII), falling back to outside-runner or
#   [redacted].
"""Redacted errno, path role, and runner frame tokens for unexpected E2E-034 errors."""

from __future__ import annotations

import errno
import os
import posixpath
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

REDACTED = "[redacted]"
OUTSIDE_RUNNER = "outside-runner"

_WHERE_RE = re.compile(r"[A-Za-z0-9_.<>-]{1,96}", re.ASCII)
_ERRNO_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,31}", re.ASCII)
_RUNNER_DIR = posixpath.normpath(os.fspath(Path(__file__).parent).replace("\\", "/"))


@dataclass(frozen=True, slots=True)
class PathContext:
    """Known binaries and directory roots used to classify OSError paths into roles."""

    sidecar_binary: str | Path | None = None
    labrelay_binary: str | Path | None = None
    mobe_binary: str | Path | None = None
    evidence_dir: str | Path | None = None
    run_root: str | Path | None = None


def _normalize_path(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        text = os.fsdecode(raw)
    elif isinstance(raw, (str, os.PathLike)):
        converted = os.fspath(raw)
        text = os.fsdecode(converted) if isinstance(converted, bytes) else converted
    else:
        return None
    if not text:
        return None
    return posixpath.normpath(text.replace("\\", "/"))


def _is_at_or_under(path: str, base: str) -> bool:
    if path == base:
        return True
    prefix = "/" if base == "/" else f"{base}/"
    return path.startswith(prefix)


def _relative_parts(path: str, base: str) -> tuple[str, ...] | None:
    if path == base:
        return ()
    prefix = "/" if base == "/" else f"{base}/"
    if not path.startswith(prefix):
        return None
    tail = path[len(prefix) :]
    return tuple(part for part in tail.split("/") if part)


def _is_in_contract_e2e(filename: str) -> bool:
    normalized = _normalize_path(filename)
    if normalized is None:
        return False
    if _is_at_or_under(normalized, _RUNNER_DIR) and normalized != _RUNNER_DIR:
        return True
    parts = [part for part in normalized.split("/") if part]
    return any(
        parts[idx] == "contract" and parts[idx + 1] == "e2e"
        for idx in range(len(parts) - 2)
    )


def sanitize_errno(value: object) -> str:
    """Map an integer errno to its POSIX name from errno.errorcode, else [redacted]."""

    if isinstance(value, int) and not isinstance(value, bool):
        name = errno.errorcode.get(value)
        if isinstance(name, str) and _ERRNO_NAME_RE.fullmatch(name) is not None:
            return name
    return REDACTED


def _classify_run_root_relative(rel: tuple[str, ...]) -> str:
    if len(rel) == 3 and rel[1] == "state" and rel[2] == "daemon.sock":
        return "daemon-socket"
    if len(rel) == 5 and rel[1:] == ("home", "state", "tailcat", "address"):
        return "sidecar-address"
    if len(rel) == 4 and rel[1:] == ("home", "tailnet", "membership.json"):
        return "membership-store"
    if len(rel) == 3 and rel[1:] == ("home", "node-id"):
        return "node-id"
    if len(rel) == 2 and fnmatchcase(rel[0], "echo-*") and rel[1] == "echo-bridge.sock":
        return "echo-socket"
    if len(rel) == 2 and fnmatchcase(rel[1], "probe-context-*.md"):
        return "probe-context"
    if len(rel) >= 2 and rel[1] == "home":
        return "daemon-home"
    if len(rel) >= 2 and rel[1] == "state":
        return "daemon-state"
    return "run-root"


def _classify_normalized_path(path: str, context: PathContext | None) -> str:
    if context is None:
        return "other"
    sidecar = _normalize_path(context.sidecar_binary)
    if sidecar is not None and path == sidecar:
        return "sidecar-binary"
    labrelay = _normalize_path(context.labrelay_binary)
    if labrelay is not None and path == labrelay:
        return "labrelay-binary"
    mobe = _normalize_path(context.mobe_binary)
    if mobe is not None and path == mobe:
        return "mobe-binary"
    evidence = _normalize_path(context.evidence_dir)
    if evidence is not None and _is_at_or_under(path, evidence):
        return "evidence-dir"
    run_root = _normalize_path(context.run_root)
    if run_root is not None:
        rel = _relative_parts(path, run_root)
        if rel is not None:
            return _classify_run_root_relative(rel)
    return "other"


def classify_error_role(error: OSError, context: PathContext | None = None) -> str:
    """Classify error.filename (and filename2) into a fixed public role token."""

    norm1 = _normalize_path(getattr(error, "filename", None))
    norm2 = _normalize_path(getattr(error, "filename2", None))
    if norm1 is None and norm2 is None:
        return "none"
    if norm1 is not None:
        role1 = _classify_normalized_path(norm1, context)
        if role1 != "other":
            return role1
    if norm2 is not None:
        role2 = _classify_normalized_path(norm2, context)
        if role2 != "other":
            return role2
    return "other"


def extract_where_token(error: BaseException) -> str:
    """Return <module>.<co_qualname> for the innermost contract/e2e frame."""

    frames = []
    tb = error.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame)
        tb = tb.tb_next

    for frame in reversed(frames):
        code = frame.f_code
        co_filename = code.co_filename
        if not isinstance(co_filename, str) or not _is_in_contract_e2e(co_filename):
            continue
        normalized = _normalize_path(co_filename)
        if normalized is None:
            return REDACTED
        module = PurePosixPath(normalized).stem
        function = getattr(code, "co_qualname", None) or code.co_name
        if not isinstance(module, str) or not module or not isinstance(function, str) or not function:
            return REDACTED
        candidate = f"{module}.{function}"
        return candidate if _WHERE_RE.fullmatch(candidate) is not None else REDACTED
    return OUTSIDE_RUNNER


def format_unexpected_error_detail(
    error: BaseException,
    context: PathContext | None = None,
) -> str:
    """Format single-line redacted detail tokens for an unexpected exception."""

    where = extract_where_token(error)
    if isinstance(error, OSError):
        err_name = sanitize_errno(error.errno)
        role = classify_error_role(error, context)
        return f"errno={err_name} role={role} where={where}"
    return f"where={where}"
