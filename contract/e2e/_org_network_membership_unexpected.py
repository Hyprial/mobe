# Decision record (E2E-034 unexpected-error redaction, 2026-12-11):
# - Isolates pure unexpected-exception classification and errno/role/where/at
#   formatting from run-org-network-membership.py so every E2E-034 code file
#   stays well under the 1000-line structural limit.
# - Pure functions only: performs no filesystem I/O beyond os.fspath/os.fsdecode
#   and lexical posixpath normalization, so path comparison never touches disk,
#   never follows symlinks, and never raises on missing or hostile paths.
# - Strict allowlist redaction: raw paths, exception messages, and tracebacks
#   are never printed, logged, or stored. Errno names come solely from
#   errno.errorcode, None maps to "none" (distinct from "[redacted]" for unknown
#   or invalid errno values), and roles come from a fixed 15-value enum.
# - Traceback walking inspects tb entries (tb.tb_lineno, never frame.f_lineno,
#   because the handler frame's f_lineno points into the except block rather
#   than the raising call). Keeps entries whose code file is in contract/e2e/:
#   where=<stem>.<qualname>:<line> from the innermost entry and
#   at=<stem>.<qualname>:<line> from the outermost entry (omitted when the same
#   entry as where= or when no entry is in contract/e2e/). Name must match
#   [A-Za-z0-9_.<>-]{1,96} (ASCII) and line must be an int in 1..999999; if
#   either fails the whole token becomes [redacted].
"""Redacted errno, path role, and runner traceback location tokens for E2E-034."""

from __future__ import annotations

import errno
import os
import posixpath
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any

REDACTED = "[redacted]"
OUTSIDE_RUNNER = "outside-runner"

_WHERE_RE = re.compile(r"[A-Za-z0-9_.<>-]{1,96}", re.ASCII)
_ERRNO_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,31}", re.ASCII)
_RUNNER_DIR = posixpath.normpath(os.fspath(Path(__file__).parent).replace("\\", "/"))
_MAX_LINENO = 999999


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
    """Map an integer errno to its POSIX name, None to 'none', else [redacted]."""

    if value is None:
        return "none"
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


def _kept_runner_entries(error: BaseException) -> list[TracebackType]:
    kept: list[TracebackType] = []
    tb = error.__traceback__
    while tb is not None:
        co_filename = tb.tb_frame.f_code.co_filename
        if isinstance(co_filename, str) and _is_in_contract_e2e(co_filename):
            kept.append(tb)
        tb = tb.tb_next
    return kept


def _format_location(tb: Any) -> str:
    code = tb.tb_frame.f_code
    normalized = _normalize_path(code.co_filename)
    if normalized is None:
        return REDACTED
    module = PurePosixPath(normalized).stem
    function = getattr(code, "co_qualname", None) or code.co_name
    if not isinstance(module, str) or not module or not isinstance(function, str) or not function:
        return REDACTED
    name = f"{module}.{function}"
    if _WHERE_RE.fullmatch(name) is None:
        return REDACTED
    lineno = tb.tb_lineno
    if not isinstance(lineno, int) or isinstance(lineno, bool) or not (1 <= lineno <= _MAX_LINENO):
        return REDACTED
    return f"{name}:{lineno}"


def extract_location_tokens(error: BaseException) -> tuple[str, str | None]:
    """Return (where, at) tokens from innermost and outermost contract/e2e tb entries."""

    kept = _kept_runner_entries(error)
    if not kept:
        return OUTSIDE_RUNNER, None
    where = _format_location(kept[-1])
    at = _format_location(kept[0]) if len(kept) >= 2 else None
    return where, at


def extract_where_token(error: BaseException) -> str:
    """Return <module>.<co_qualname>:<line> for the innermost contract/e2e entry."""

    where, _ = extract_location_tokens(error)
    return where


def extract_at_token(error: BaseException) -> str | None:
    """Return <module>.<co_qualname>:<line> for the outermost entry when distinct."""

    _, at = extract_location_tokens(error)
    return at


def format_unexpected_error_detail(
    error: BaseException,
    context: PathContext | None = None,
) -> str:
    """Format single-line redacted detail tokens for an unexpected exception."""

    where, at = extract_location_tokens(error)
    tokens: list[str] = []
    if isinstance(error, OSError):
        tokens.append(f"errno={sanitize_errno(error.errno)}")
        tokens.append(f"role={classify_error_role(error, context)}")
    tokens.append(f"where={where}")
    if at is not None:
        tokens.append(f"at={at}")
    return " ".join(tokens)


def build_segment_exception_verdict(
    segment: str,
    error: BaseException,
    started: float,
    evidence: dict[str, Any],
    *,
    config: Any,
    executable: Path,
    root: Path,
    elapsed_fn: Any,
    prereq_cls: type[BaseException],
    failure_cls: type[BaseException],
    verdict_cls: Any,
    unexpected_code_fn: Any,
) -> tuple[Any, dict[str, Any]]:
    """Map a segment exception to a filtered BLOCKED/FAIL verdict and redacted evidence."""

    elapsed = elapsed_fn(started)
    if isinstance(error, prereq_cls):
        blocked_item = getattr(error, "item", "") or "precondition"
        evidence["verdict"] = "BLOCKED"
        evidence["failedItem"] = blocked_item
        evidence["elapsedSeconds"] = elapsed
        return (
            verdict_cls(
                segment, "BLOCKED", step="precondition", item=blocked_item,
                detail=str(error), elapsed_seconds=elapsed,
            ),
            evidence,
        )
    if isinstance(error, failure_cls):
        stop_run = getattr(error, "stop_run", False) is True
        stop_reason = str(getattr(error, "stop_reason", "registry_unavailable") or "registry_unavailable")
        evidence["verdict"] = "FAIL"
        evidence["failedStep"] = getattr(error, "step", "execution")
        evidence["failedItem"] = getattr(error, "item", "check")
        evidence["code"] = getattr(error, "code", "FAILED")
        detail_val = getattr(error, "detail", "")
        cause = getattr(error, "cause", None)
        if isinstance(cause, BaseException) and not detail_val:
            ctx = PathContext(
                sidecar_binary=config.tailcat_binary,
                labrelay_binary=config.labrelay_binary,
                mobe_binary=executable,
                evidence_dir=os.environ.get("MOBE_E2E_ARTIFACTS", "").strip() or None,
                run_root=root,
            )
            cause_tokens = [f"cause={unexpected_code_fn(cause)}"]
            if isinstance(cause, OSError):
                cause_tokens.append(f"errno={sanitize_errno(cause.errno)}")
                cause_tokens.append(f"role={classify_error_role(cause, ctx)}")
            cause_tokens.append(format_unexpected_error_detail(error, ctx))
            detail_val = " ".join(cause_tokens)
        if detail_val:
            evidence["detail"] = detail_val
        if stop_run:
            evidence["stopRun"] = True
            evidence["stopReason"] = stop_reason
            if stop_reason in ("teardown_outcome_unknown", "registry_outcome_unknown"):
                evidence["cleanupIncomplete"] = True
        evidence["elapsedSeconds"] = elapsed
        return (
            verdict_cls(
                segment, "FAIL", step=getattr(error, "step", "execution"),
                item=getattr(error, "item", "check"), code=getattr(error, "code", "FAILED"),
                detail=detail_val, elapsed_seconds=elapsed,
                extra={"stopRun": True, "stopReason": stop_reason} if stop_run else {},
            ),
            evidence,
        )
    code = unexpected_code_fn(error)
    ctx = PathContext(
        sidecar_binary=config.tailcat_binary,
        labrelay_binary=config.labrelay_binary,
        mobe_binary=executable,
        evidence_dir=os.environ.get("MOBE_E2E_ARTIFACTS", "").strip() or None,
        run_root=root,
    )
    detail = format_unexpected_error_detail(error, ctx)
    evidence["verdict"] = "FAIL"
    evidence["failedStep"] = "execution"
    evidence["failedItem"] = "unexpected"
    evidence["code"] = code
    evidence["detail"] = detail
    evidence["elapsedSeconds"] = elapsed
    return (
        verdict_cls(
            segment, "FAIL", step="execution", item="unexpected",
            code=code, detail=detail, elapsed_seconds=elapsed,
        ),
        evidence,
    )
