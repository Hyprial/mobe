# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - Bounded, redacted harness startup diagnostics moved from
#   core/runtime/harness/protocol/common into core/runtime/ports/harness so
#   harness adapters import them through the runtime.ports public face.
"""Bounded, redacted harness startup diagnostics."""

from __future__ import annotations

import re
from collections.abc import Sequence

from mobe.error.codes import HARNESS_START_FAILED

__all__ = [
    "STDERR_TAIL_BYTES",
    "STDERR_TAIL_LINES",
    "STDERR_TRUNCATION_MARKER",
    "HarnessStartError", "SdkDownloadPending", "SdkNotDownloadedError", "sdk_not_downloaded_reason",
    "summarize_stderr",
]

STDERR_TAIL_BYTES = 4 * 1024
STDERR_TAIL_LINES = 8
STDERR_TRUNCATION_MARKER = "… [truncated]"

_AUTHORIZATION = re.compile(
    r"(\bauthorization\s*:\s*)[^\r\n]+",
    re.IGNORECASE,
)
_BEARER_OR_TOKEN = re.compile(
    r"\b(bearer|token)\s+[^\s,;]+",
    re.IGNORECASE,
)
_NAMED_CREDENTIAL = re.compile(
    r"((?:[\"']?)[a-z0-9_-]*(?:api[_-]?key|access[_-]?key|token|secret|password|"
    r"credential|authorization)[a-z0-9_-]*(?:[\"']?)\s*[:=]\s*)"
    r'(?:"(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\'|[^\s,;]+)',
    re.IGNORECASE,
)


class HarnessStartError(RuntimeError):
    """A launch failure with only bounded, redacted harness diagnostics."""

    def __init__(
        self,
        harness: str,
        argv: Sequence[str],
        reason: str,
        *,
        returncode: int | None = None,
        stderr_tail: str = "",
    ) -> None:
        self.harness = harness
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr_tail = stderr_tail
        message = f"{harness} harness failed to start: {reason}"
        if stderr_tail:
            message += f"\nRecent stderr:\n{stderr_tail}"
        super().__init__(message)


class SdkNotDownloadedError(RuntimeError):
    """The daemon could not download the SDK (#2237); the text holds no program output."""

    code = HARNESS_START_FAILED
    permanent_start_failure = True
    final_start_failure = True
    MARK = "组件没有下载成功"


class SdkDownloadPending(RuntimeError):
    """The SDK is being downloaded; ``sdk_download`` tells when the start can be repeated (#2237)."""

    permanent_start_failure = True
    MARK = "正在下载组件"

    def __init__(self, sdk_download: object) -> None:
        super().__init__(f"{self.MARK}（约 160 MB），下好后会自动启动")
        self.sdk_download = sdk_download


_SDK_MARKS = (SdkDownloadPending.MARK, SdkNotDownloadedError.MARK, "组件下载后仍不完整")


def sdk_not_downloaded_reason(error: str) -> str | None:
    """The daemon-written text about a missing SDK in a recorded error, else ``None``."""
    text = error.removeprefix(f"harness.ensure failed: {HARNESS_START_FAILED}: ")
    return text if text.startswith(_SDK_MARKS) else None


def summarize_stderr(
    stderr: bytes | str,
    *,
    max_lines: int = STDERR_TAIL_LINES,
    max_bytes: int = STDERR_TAIL_BYTES,
) -> str:
    """Return the last non-empty redacted lines within a byte budget."""

    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", errors="replace")
    else:
        text = stderr
    text = _AUTHORIZATION.sub(r"\1[REDACTED]", text)
    text = _BEARER_OR_TOKEN.sub(r"\1 [REDACTED]", text)
    text = _NAMED_CREDENTIAL.sub(r"\1[REDACTED]", text)
    lines = [line.rstrip() for line in text.splitlines() if line.rstrip()]
    if not lines:
        return ""
    recent = "\n".join(lines[-max_lines:])
    encoded = recent.encode("utf-8")
    if len(encoded) <= max_bytes:
        return recent
    marker = f"{STDERR_TRUNCATION_MARKER} ".encode()
    retained = encoded[-(max_bytes - len(marker)) :]
    while retained and retained[0] & 0xC0 == 0x80:
        retained = retained[1:]
    return marker.decode() + retained.decode("utf-8", errors="replace")
