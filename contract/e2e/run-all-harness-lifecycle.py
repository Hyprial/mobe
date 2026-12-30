#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - Every program runs in a terminal and reaches its model through an isolated Magpie (_terminal_agents.py). The
#   process number comes from the daemon, because a terminal's program is not a child of the daemon.
# - After ``kill -9`` nothing restarts the program by itself. The next message does, in the same session.
# - ``agent stop`` removes the saved start settings, so the next start is a new conversation. Another program or
#   another model for the same Agent is therefore stop, ``agent model configure``, start.
"""E2E-013: the life of Claude, Pi and Codex Agents, with another program and another model on the way.

One lifecycle per program (create, start, registration, answered message); a skill
of Pi's project; two messages in order while a program is busy; another program
for a living Agent (same entity, empty context, same adapter binding); another
model for the same program; ``kill -9`` and the next message; a stopped Agent that
stays stopped over a daemon restart.

A real Lark part proves that a direct message reaches the bound Agent, which sends
an image and a file in the same turn and answers through the reply bridge (PR #110,
docs/reference/p3-mcp.md "Correlated Lark reply bridge"). ``harness_reply`` is
text-only; a reply with an attachment must be refused before lookup or
acknowledgement.

Needs the three programs on PATH, MOBE_E2E_MAGPIE and DEEPSEEK_API_KEY.
``--scripted-model`` needs no key and reports BLOCKED for what needs a real model.
"""

from __future__ import annotations

import argparse as argparse
import hashlib as hashlib
import json as json
import os
import re
import shlex as shlex
import shutil as shutil
import signal as signal
import socket as socket
import subprocess as subprocess
import tempfile as tempfile
import time as time
from xml.etree import ElementTree
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4 as uuid4

import sys

# Stand on its own when loaded by path (spec_from_file_location in the CI
# baseline tests), not only when run as a script: the sibling helper module
# lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness_lifecycle import processes as _processes_impl  # noqa: E402
from _harness_lifecycle import lark_auth as _lark_auth_impl  # noqa: E402
from _harness_lifecycle import lark_messages as _lark_messages_impl  # noqa: E402
from _harness_lifecycle import configuration as _configuration_impl  # noqa: E402
from _harness_lifecycle.phases import worker as _worker_impl  # noqa: E402
from _harness_lifecycle.phases import queue as _queue_impl  # noqa: E402
from _harness_lifecycle.phases import migration as _migration_impl  # noqa: E402
from _harness_lifecycle.phases import recovery as _recovery_impl  # noqa: E402
from _harness_lifecycle.phases import lark as _lark_impl  # noqa: E402
from _harness_lifecycle import scenario as _scenario_impl  # noqa: E402

from _diagnostic_text import clip, one_line
from _daemon_runner import (desired_state_document as desired_state_document,
    IsolatedDaemon,
    mobe_executable as mobe_executable,
    short_temp_root as short_temp_root,
    teardown_guard as teardown_guard,
)
from _terminal_agents import (
    end_private_hc as end_private_hc,
    ModelPrerequisite as ModelPrerequisite,
    configure_model as configure_model,
    connector_row as connector_row,
    git_workspace as git_workspace,
    program_folder as program_folder,
    model_under_test as model_under_test,
    stage_private_hc as stage_private_hc,
)

# Canonical XML module exposed through the live entry context (also patchable).
ET = ElementTree

SCENARIO = "E2E-013"

REPLY_TIMEOUT = float(os.environ.get("MOBE_E2E013_REPLY_TIMEOUT", "240"))
LARK_REPLY_TIMEOUT = float(os.environ.get("MOBE_E2E013_LARK_REPLY_TIMEOUT", "240"))

MORPH_NAME = "e2e013-morph"
PIN_PROBE_ADAPTER = "e2e013-pin-probe"

# -- Lark leg (dedicated test App only; production Apps are a red line) ------
LARK_APP_NAME = "mobe-e2e"
LARK_APP_ID = "cli_aaf9ea19d4b8dbe4"
LARK_SECRET_PATH = Path.home() / ".mobe" / "secrets" / "lark-mobe-e2e.json"
#: CI credential injection (e2e-macos-credentialed.yml).  When both are set the
#: Lark leg takes the App credential from the environment and never opens
#: the production secret file; a wrong injected id blocks loudly.
LARK_APP_ID_ENV_VAR = "MOBE_E2E_LARK_APP_ID"
LARK_APP_SECRET_ENV_VAR = "MOBE_E2E_LARK_APP_SECRET"
LARK_CLI = Path(os.environ.get("MOBE_E2E_LARK_CLI", "").strip() or "/opt/homebrew/bin/lark-cli")
LARK_CHANNEL_ACTOR = f"adapter:lark:{LARK_APP_NAME}"
LARK_OUTBOUND_ROUTE = "e2e013-agent-outbound"
ONIT_TIMEOUT = 60.0


def pi_transcripts(root: Path) -> list[Path]:
    """Pi's own session files. They are in the Agent's private folder inside the test home."""

    return sorted(
        path for path in root.rglob("*.jsonl") if "sessions" in path.parts and not path.name.startswith("rollout-")
    )


# CLI probe-sender persona (registered at daemon start; Allen b).
DRIVER = "e2e013-driver"

# A valid 1x1 transparent PNG.  The agent sends this exact artifact so the
# user-side download can be compared byte-for-byte, not merely observed.
TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000100ffff03000006000557bfabd400"
    "00000049454e44ae426082"
)

_NATIVE_ID_PATTERN = re.compile(r"(?<![0-9A-Za-z])(?:oc|ou|om)_[0-9A-Za-z_-]+")


def redact_native_ids(value: str) -> str:
    """Replace Lark chat/user/message ids with stable non-sensitive labels."""

    import hashlib

    def label(match: re.Match[str]) -> str:
        raw = match.group(0)
        kind = {"oc": "chat", "ou": "user", "om": "message"}[raw[:2]]
        return f"{kind}#{hashlib.sha256(raw.encode()).hexdigest()[:12]}"

    return _NATIVE_ID_PATTERN.sub(label, value)


@dataclass(frozen=True, slots=True)
class HarnessCase:
    harness: str
    name: str
    nickname: str
    cwd: Path
    args: tuple[str, ...]
    marker: str


@dataclass(frozen=True, slots=True)
class Result:
    status: str
    check: str
    detail: str


class Report:
    def __init__(self) -> None:
        self.results: list[Result] = []
        #: Values that must never appear in any report line (e.g. app secret).
        self.forbidden: list[str] = []

    def add(self, status: str, check: str, detail: str) -> None:
        clean = one_line(detail)
        clean = redact_native_ids(clean)
        for value in self.forbidden:
            if value and value in clean:
                clean = clean.replace(value, "[REDACTED]")
        clean = clip(clean)
        self.results.append(Result(status, check, clean))
        print(f"RESULT {status} {SCENARIO} {check} {clean}", flush=True)

    def block(self, checks: tuple[str, ...], reason: str) -> None:
        for check in checks:
            self.add("BLOCKED", check, reason)

    def secrets_clean(self) -> bool:
        joined = "\n".join(
            f"{item.status} {item.check} {item.detail}" for item in self.results
        )
        return not any(value and value in joined for value in self.forbidden)

    def exit_code(self) -> int:
        counts = {
            status: sum(item.status == status for item in self.results)
            for status in ("PASS", "FAIL", "BLOCKED")
        }
        overall = "FAIL" if counts["FAIL"] else (
            "BLOCKED" if counts["BLOCKED"] else "PASS"
        )
        print(
            "RESULT "
            f"{overall} {SCENARIO} all-harness-lifecycle "
            f"pass={counts['PASS']} fail={counts['FAIL']} "
            f"blocked={counts['BLOCKED']}",
            flush=True,
        )
        return 1 if counts["FAIL"] else (2 if counts["BLOCKED"] else 0)


# -- CLI/IPC helpers ---------------------------------------------------------


def run_cli(
    daemon: IsolatedDaemon, *args: str, timeout: float = 90.0
) -> tuple[int, dict[str, Any] | None, str]:
    return _processes_impl.run_cli({'json': json, 'subprocess': subprocess}, daemon, *args, timeout=timeout)


def start_failure_status(diagnostic: str) -> str:
    """Separate missing live prerequisites from Python/CLI contract failures."""
    return _processes_impl.start_failure_status({}, diagnostic)


def daemon_ipc_response(
    root: Path, method: str, params: dict[str, Any]
) -> dict[str, Any]:
    """One request over the isolated daemon's own socket (never production's).

    This exposes both success and typed-error frames.  The success wrapper is
    used for ``message.pending.list``; E2E-013 also inspects one intentional
    ``message.reply`` failure to pin the text-only harness_reply boundary.
    """
    return _processes_impl.daemon_ipc_response({'json': json, 'socket': socket, 'uuid4': uuid4}, root, method, params)


def daemon_ipc(root: Path, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return _processes_impl.daemon_ipc({'daemon_ipc_response': daemon_ipc_response}, root, method, params)


def pending_for(root: Path, actor: str) -> list[dict[str, Any]]:
    return _processes_impl.pending_for({'daemon_ipc': daemon_ipc}, root, actor)


# -- daemon observation helpers ----------------------------------------------


class ProbeObservationError(RuntimeError):
    """The probe's own observation channel failed — NOT a product result.

    探针失效 ≠ 被测失败:pid 易主、回读 API 连续失败这类问题只能说明
    探针没看到东西,不能说明被测行为失败。混报会让人修错方向(把观测
    层抖动当成产品回归去修产品),所以调用点必须把这类错误单独归
    BLOCKED,永远不归 FAIL,也绝不允许记绿。
    """


class ReadbackExhausted(ProbeObservationError):
    """A Lark read-back failed every retry; delivery is unproven either way."""


def wait_running(daemon: IsolatedDaemon, harness: str, name: str, timeout: float = 45.0) -> dict[str, Any]:
    return _processes_impl.wait_running({'connector_row': connector_row}, daemon, harness, name, timeout)


def process_command(pid: int) -> str | None:
    """The live command line of ``pid``, or None when the pid is dead."""
    return _processes_impl.process_command({'subprocess': subprocess}, pid)


def program_cwd(daemon: IsolatedDaemon, harness: str, name: str) -> tuple[int, Path]:
    """The program's process number and folder, or ProbeObservationError when the process changed meanwhile."""
    return _processes_impl.program_cwd({'ProbeObservationError': ProbeObservationError, 'connector_row': connector_row, 'process_command': process_command, 'process_cwd': process_cwd}, daemon, harness, name)


def process_cwd(pid: int) -> Path:
    """The OS-level working directory of ``pid`` via lsof (macOS has no /proc)."""
    return _processes_impl.process_cwd({'Path': Path, 'subprocess': subprocess}, pid)


def agent_record(daemon: IsolatedDaemon, name: str) -> dict[str, Any]:
    return _processes_impl.agent_record({}, daemon, name)


def target_status(daemon: IsolatedDaemon, uri: str) -> str | None:
    return _processes_impl.target_status({'target_row': target_row}, daemon, uri)


def target_row(daemon: IsolatedDaemon, uri: str) -> dict[str, Any] | None:
    return _processes_impl.target_row({}, daemon, uri)


def desired_entry(root: Path, harness: str, name: str) -> dict[str, Any]:
    return _processes_impl.desired_entry({'desired_state_document': desired_state_document}, root, harness, name)


def desired_absent(root: Path, harness: str, name: str) -> bool:
    """True when schema-v1 desired state carries no entry for this worker."""
    return _processes_impl.desired_absent({'desired_state_document': desired_state_document}, root, harness, name)


def assert_desired_exact(
    root: Path, *, harness: str, name: str, nickname: str, cwd: Path, args: tuple[str, ...], model: str
) -> None:
    return _processes_impl.assert_desired_exact({'desired_entry': desired_entry}, root, harness=harness, name=name, nickname=nickname, cwd=cwd, args=args, model=model)


# -- roundtrip ---------------------------------------------------------------


def roundtrip(
    daemon: IsolatedDaemon,
    root: Path,
    *,
    to: str,
    prompt: str,
    conversation: str,
    timeout: float,
) -> str:
    """Send one probe, await the correlated reply, ack it, return its text."""
    return _processes_impl.roundtrip({'DRIVER': DRIVER, 'pending_for': pending_for}, daemon, root, to=to, prompt=prompt, conversation=conversation, timeout=timeout)


# -- lark-cli helpers (user impersonation only; never a production App) ------


_e2e_lark_profile_name: str | None = None


def e2e_lark_profile() -> str:
    """The lark-cli profile bound to the approved E2E test App.

    lark-cli has no --app-id flag: the App identity rides on named profiles,
    and without an explicit --profile every call would run as whatever
    profile happens to be the local default (which is not the E2E App).  The
    name is resolved from `lark-cli profile list` once per run and cached;
    `profile list` itself never takes --profile.
    """

    global _e2e_lark_profile_name
    if _e2e_lark_profile_name is None:
        _e2e_lark_profile_name = _lookup_e2e_lark_profile()
    return _e2e_lark_profile_name


def _lookup_e2e_lark_profile() -> str:
    return _lark_auth_impl._lookup_e2e_lark_profile({'LARK_APP_ID': LARK_APP_ID, 'LARK_CLI': LARK_CLI, 'clip': clip, 'json': json, 'one_line': one_line, 'os': os, 'redact_native_ids': redact_native_ids, 'subprocess': subprocess})


def lark_cli(*arguments: str, cwd: Path | None = None) -> dict[str, Any]:
    return _lark_auth_impl.lark_cli({'LARK_CLI': LARK_CLI, 'clip': clip, 'e2e_lark_profile': e2e_lark_profile, 'json': json, 'one_line': one_line, 'os': os, 'redact_native_ids': redact_native_ids, 'subprocess': subprocess}, *arguments, cwd=cwd)


def _lark_user_identity() -> tuple[dict[str, Any], dict[str, Any]]:
    return _lark_auth_impl._lark_user_identity({'lark_cli': lark_cli})


def _lark_user_valid(auth: dict[str, Any], user: dict[str, Any]) -> bool:
    # #141: the top-level `verified` is deliberately NOT a criterion -- it
    # reflects the default/auto identity, so a ready bot makes it True while
    # the user identity is 'missing'.  Judge the user identity itself.
    return _lark_auth_impl._lark_user_valid({}, auth, user)


def _lark_reauth_check_summary() -> str:
    """Best-effort: walk the lark-cli device flow to 'one click away' and
    push the link to the configured route (mobe adapter user-auth check).  Never
    raises; the summary it returns goes into the BLOCKED message so a red
    gate says '凭据问题,链接已推给 X' instead of looking like a product
    failure."""
    return _lark_auth_impl._lark_reauth_check_summary({'Path': Path, '__file__': __file__, 'json': json, 'os': os, 'subprocess': subprocess})


def verify_lark_user() -> None:
    return _lark_auth_impl.verify_lark_user({'_lark_reauth_check_summary': _lark_reauth_check_summary, '_lark_user_identity': _lark_user_identity, '_lark_user_valid': _lark_user_valid, 'lark_cli': lark_cli})


def _bot_open_id(app_id: str, app_secret: str) -> str:
    """The test App bot's own open_id, the p2p DM match key (E2E-004 parity)."""
    return _lark_auth_impl._bot_open_id({'json': json}, app_id, app_secret)


def resolve_bot_dm_chat_id() -> str:
    """The caller's own p2p DM with the test App's bot, resolved by open_id.

    Same contract as E2E-004: a DM chat id is a per-developer private value
    and is never committed; a p2p entry's `p2p_target_id` is the peer's
    open_id, so the DM is the chat whose `p2p_target_id` equals the test
    App bot's open_id -- the bot's display name is arbitrary and never
    consulted -- and exactly one candidate must remain.
    """
    return _lark_auth_impl.resolve_bot_dm_chat_id({'LARK_APP_ID': LARK_APP_ID, 'LARK_APP_NAME': LARK_APP_NAME, 'LARK_SECRET_PATH': LARK_SECRET_PATH, '_bot_open_id': _bot_open_id, 'lark_cli': lark_cli, 'load_test_app_secret': load_test_app_secret})


def find_first_string(value: Any, key: str) -> str | None:
    return _lark_messages_impl.find_first_string({'find_first_string': find_first_string}, value, key)


def lark_read_with_retry(
    description: str,
    read: Callable[[], Any],
    *,
    attempts: int = 3,
) -> Any:
    """Run a Lark READ-BACK with bounded backoff, logging every attempt.

    Why retry is safe here — and only here: the retried operation is pure
    OBSERVATION (reading back what the platform already holds).  The action
    under test (the send) is NEVER retried, so a retry can never mask a
    product regression; it only keeps a single network blip from turning
    "the read-back API hiccuped" into a red run that reads exactly like
    "the message never arrived" (runs 987/928).  Every attempt is logged;
    when the budget is exhausted the failure is still loud, raised as
    ReadbackExhausted so the caller can classify it as an observation-layer
    problem rather than a delivery failure.
    """
    return _lark_messages_impl.lark_read_with_retry({'ReadbackExhausted': ReadbackExhausted, 'subprocess': subprocess, 'time': time}, description, read, attempts=attempts)


def _transcript_text(transcript: Path | None) -> str:
    return _lark_messages_impl._transcript_text({}, transcript)


def attachment_send_receipt(transcript: Path | None, source: Path) -> bool:
    """Local proof the adapter actually delivered THIS run's attachment."""
    return _lark_messages_impl.attachment_send_receipt({'_transcript_text': _transcript_text}, transcript, source)


def reply_send_receipt(transcript: Path | None, marker: str) -> bool:
    """Local proof the pinned worker produced its reply via harness_reply."""
    return _lark_messages_impl.reply_send_receipt({'_transcript_text': _transcript_text}, transcript, marker)


def lark_user_send(chat_id: str, text: str, idempotency_key: str) -> str:
    return _lark_messages_impl.lark_user_send({'find_first_string': find_first_string, 'lark_cli': lark_cli}, chat_id, text, idempotency_key)


def onit_reactions(message_id: str) -> list[dict[str, Any]]:
    return _lark_messages_impl.onit_reactions({'lark_cli': lark_cli, 'lark_read_with_retry': lark_read_with_retry}, message_id)


def bot_reply_with_marker(
    chat_id: str, marker: str, since_ms: int
) -> dict[str, Any] | None:
    """A bot-sent message in the chat carrying ``marker``, newest first."""
    return _lark_messages_impl.bot_reply_with_marker({'json': json, 'lark_cli': lark_cli, 'lark_read_with_retry': lark_read_with_retry}, chat_id, marker, since_ms)


def _lark_get_message_once(message_id: str) -> dict[str, Any]:
    return _lark_messages_impl._lark_get_message_once({'lark_cli': lark_cli}, message_id)


def lark_get_message(message_id: str) -> dict[str, Any]:
    """messages-mget with read-back retry (consistency lag counts too)."""
    return _lark_messages_impl.lark_get_message({'_lark_get_message_once': _lark_get_message_once, 'lark_read_with_retry': lark_read_with_retry}, message_id)


def _lark_message_content(message: dict[str, Any]) -> dict[str, Any]:
    return _lark_messages_impl._lark_message_content({'ET': ET, 'json': json, 're': re}, message)


def bot_resource_message(
    chat_id: str,
    kind: str,
    since_ms: int,
    *,
    file_name: str | None = None,
    route_transcript: Path | None = None,
    route_source: Path | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Return this turn's user-visible resource and its platform key.

    Current lark-cli versions render ``create_time`` at minute precision, so
    the numeric timestamp guard cannot always exclude an older image.  Images
    also have no visible file name and every E2E-013 run intentionally uses
    the same tiny PNG.  When route evidence is supplied, require the candidate
    message id to occur beside this run's source path and resourceDeliveries
    in the pinned agent transcript before selecting it.
    """
    return _lark_messages_impl.bot_resource_message({'_lark_message_content': _lark_message_content, 'lark_cli': lark_cli, 'lark_get_message': lark_get_message, 'lark_read_with_retry': lark_read_with_retry, 'transcript_has_route_delivery': transcript_has_route_delivery}, chat_id, kind, since_ms, file_name=file_name, route_transcript=route_transcript, route_source=route_source)


def assert_downloaded_resource(
    root: Path,
    *,
    message: dict[str, Any],
    resource_key: str,
    kind: str,
    source: Path,
) -> str:
    return _lark_messages_impl.assert_downloaded_resource({'lark_cli': lark_cli}, root, message=message, resource_key=resource_key, kind=kind, source=source)


def transcript_has_route_delivery(
    transcript: Path, *, source: Path, native_message_id: str
) -> bool:
    """Whether the agent transcript has flushed complete route evidence."""
    return _lark_messages_impl.transcript_has_route_delivery({}, transcript, source=source, native_message_id=native_message_id)


# -- disposable channel configuration ----------------------------------------


def write_json(path: Path, value: object) -> None:
    return _configuration_impl.write_json({'json': json}, path, value)


def write_channel_config(
    home: Path,
    *,
    include_real_lark: bool,
    lark_chat_id: str | None = None,
    lark_secret: str | None = None,
) -> None:
    """Write the disposable gateways before ``mobe init`` loads them.

    The probe gateway exists only for pin semantics and is never started;
    its credential is fabricated.  The real test-App gateway rides only when
    the Lark prerequisites hold; its credential is written fresh from the
    preflight-resolved secret (env injection in CI, the approved local file
    in developer runs) and is never printed.  Inbound DM routing is by the
    adapter binding in the agent's cell document; the sole direct route is
    resolved from this user's live p2p DM and is
    used only for the bound agent's proactive image/file sends.
    """
    return _configuration_impl.write_channel_config({'LARK_APP_ID': LARK_APP_ID, 'LARK_APP_NAME': LARK_APP_NAME, 'LARK_OUTBOUND_ROUTE': LARK_OUTBOUND_ROUTE, 'PIN_PROBE_ADAPTER': PIN_PROBE_ADAPTER, 'json': json, 'write_json': write_json}, home, include_real_lark=include_real_lark, lark_chat_id=lark_chat_id, lark_secret=lark_secret)


def write_probe_skill(workspace: Path) -> str:
    """Put the CFGPROBE skill with a word of this run into Pi's project and return the word."""
    return _configuration_impl.write_probe_skill({'uuid4': uuid4}, workspace)


def load_test_app_secret() -> str | None:
    """Test-App secret: env injection (CI) first, production file second.

    A partially-set or foreign injected id raises ValueError so the caller
    reports a loud BLOCKED instead of falling back to another credential
    source; the check runs before any file access.
    """
    return _lark_auth_impl.load_test_app_secret({'LARK_APP_ID': LARK_APP_ID, 'LARK_APP_ID_ENV_VAR': LARK_APP_ID_ENV_VAR, 'LARK_APP_SECRET_ENV_VAR': LARK_APP_SECRET_ENV_VAR, 'LARK_SECRET_PATH': LARK_SECRET_PATH, 'json': json, 'os': os})


# -- phases ------------------------------------------------------------------


HARNESS_CHECKS = (
    "agent-create",
    "launch",
    "ps-running",
    "worker-cwd",
    "registration",
    "desired-state",
    "message-reply",
)
SKILL_CHECKS = ("skill.pi-loaded",)


def fifo_checks(harness: str) -> tuple[str, str, str]:
    return _configuration_impl.fifo_checks({}, harness)


MORPH_CHECKS = (
    "morph.agent-create",
    "morph.pin-setup",
    "morph.launch-claude",
    "morph.context-seed",
    "morph.record-before-switch",
    "morph.down-claude",
    "morph.switch-start-pi",
    "morph.handover-notice",
    "morph.same-entity",
    "morph.last-harness-updated",
    "morph.pin-survives-switch",
    "morph.post-switch-roundtrip",
    "morph.context-zeroed",
    "morph.down-pi",
)
MODEL_SWITCH_CHECKS = (
    "model-switch.down",
    "model-switch.restart",
    "model-switch.no-handover",
    "model-switch.desired-state",
    "model-switch.message-reply",
)
LIVENESS_CHECKS = (
    "liveness.worker-pid",
    "liveness.stopped",
    "liveness.session-kept",
    "liveness.next-message-answered",
    "liveness.same-session-new-process",
)
LARK_CHECKS = (
    "lark.adapter-online",
    "lark.pin",
    "lark.inbound-onit",
    "lark.pinned-agent-received",
)
LARK_BRIDGE_CHECKS = ("lark.native-reply", "lark.reply-terminal-state")
LARK_AGENT_ATTACHMENT_CHECKS = (
    "lark.agent-image-outbound",
    "lark.agent-file-outbound",
    "lark.harness-reply-attachment-rejected",
)
TEARDOWN_CHECKS = (
    "teardown.down",
    "teardown.process-terminated",
    "teardown.desired-state-removed",
    "teardown.deregistered",
    "teardown.record-persists",
    "teardown.no-revival-after-restart",
)


def start_worker(
    daemon: IsolatedDaemon, report: Report, *, harness: str, name: str, nickname: str | None, cwd: Path,
    args: tuple[str, ...], check: str, model: str,
) -> dict[str, Any] | None:
    return _worker_impl.start_worker({'configure_model': configure_model, 'run_cli': run_cli, 'start_failure_status': start_failure_status}, daemon, report, harness=harness, name=name, nickname=nickname, cwd=cwd, args=args, check=check, model=model)


def run_harness_case(daemon: IsolatedDaemon, root: Path, case: HarnessCase, report: Report, *, model: Any) -> None:
    return _worker_impl.run_harness_case({
        'HARNESS_CHECKS': HARNESS_CHECKS,
        'ProbeObservationError': ProbeObservationError,
        'REPLY_TIMEOUT': REPLY_TIMEOUT,
        'assert_desired_exact': assert_desired_exact,
        'json': json,
        'program_cwd': program_cwd,
        'roundtrip': roundtrip,
        'run_cli': run_cli,
        'start_worker': start_worker,
        'target_status': target_status,
        'time': time,
        'wait_running': wait_running,
    }, daemon, root, case, report, model=model)


def run_skill_probe_phase(
    daemon: IsolatedDaemon, root: Path, case: HarnessCase, report: Report, token: str
) -> None:
    return _worker_impl.run_skill_probe_phase({'REPLY_TIMEOUT': REPLY_TIMEOUT, 'roundtrip': roundtrip, 'time': time}, daemon, root, case, report, token)


def run_fifo_phase(daemon: IsolatedDaemon, root: Path, case: HarnessCase, report: Report) -> None:
    return _queue_impl.run_fifo_phase({'DRIVER': DRIVER, 'REPLY_TIMEOUT': REPLY_TIMEOUT, 'fifo_checks': fifo_checks, 'pending_for': pending_for, 'time': time}, daemon, root, case, report)


def run_morph_phase(daemon: IsolatedDaemon, root: Path, report: Report, *, model: Any) -> None:
    return _migration_impl.run_morph_phase({
        'MORPH_CHECKS': MORPH_CHECKS,
        'MORPH_NAME': MORPH_NAME,
        'PIN_PROBE_ADAPTER': PIN_PROBE_ADAPTER,
        'REPLY_TIMEOUT': REPLY_TIMEOUT,
        'agent_record': agent_record,
        'git_workspace': git_workspace,
        'roundtrip': roundtrip,
        'run_cli': run_cli,
        'start_worker': start_worker,
        'time': time,
        'wait_running': wait_running,
    }, daemon, root, report, model=model)


def run_model_switch_phase(
    daemon: IsolatedDaemon, root: Path, case: HarnessCase, report: Report, *, model: Any
) -> None:
    return _migration_impl.run_model_switch_phase({'MODEL_SWITCH_CHECKS': MODEL_SWITCH_CHECKS, 'REPLY_TIMEOUT': REPLY_TIMEOUT, 'assert_desired_exact': assert_desired_exact, 'json': json, 'roundtrip': roundtrip, 'start_worker': start_worker, 'time': time, 'wait_running': wait_running}, daemon, root, case, report, model=model)


def run_liveness_phase(daemon: IsolatedDaemon, root: Path, case: HarnessCase, report: Report) -> None:
    return _recovery_impl.run_liveness_phase({
        'LIVENESS_CHECKS': LIVENESS_CHECKS,
        'REPLY_TIMEOUT': REPLY_TIMEOUT,
        'connector_row': connector_row,
        'desired_entry': desired_entry,
        'os': os,
        'roundtrip': roundtrip,
        'signal': signal,
        'time': time,
        'wait_running': wait_running,
    }, daemon, root, case, report)


def run_lark_phase(
    daemon: IsolatedDaemon,
    root: Path,
    pinned_case: HarnessCase,
    report: Report,
    *,
    chat_id: str,
    skip_reply_bridge: bool,
) -> None:
    return _lark_impl.run_lark_phase({
        'LARK_AGENT_ATTACHMENT_CHECKS': LARK_AGENT_ATTACHMENT_CHECKS,
        'LARK_APP_NAME': LARK_APP_NAME,
        'LARK_BRIDGE_CHECKS': LARK_BRIDGE_CHECKS,
        'LARK_CHANNEL_ACTOR': LARK_CHANNEL_ACTOR,
        'LARK_CHECKS': LARK_CHECKS,
        'LARK_OUTBOUND_ROUTE': LARK_OUTBOUND_ROUTE,
        'LARK_REPLY_TIMEOUT': LARK_REPLY_TIMEOUT,
        'ONIT_TIMEOUT': ONIT_TIMEOUT,
        'ReadbackExhausted': ReadbackExhausted,
        'TINY_PNG': TINY_PNG,
        'assert_downloaded_resource': assert_downloaded_resource,
        'attachment_send_receipt': attachment_send_receipt,
        'bot_reply_with_marker': bot_reply_with_marker,
        'bot_resource_message': bot_resource_message,
        'daemon_ipc_response': daemon_ipc_response,
        'hashlib': hashlib,
        'lark_user_send': lark_user_send,
        'onit_reactions': onit_reactions,
        'pending_for': pending_for,
        'pi_transcripts': pi_transcripts,
        'reply_send_receipt': reply_send_receipt,
        'run_cli': run_cli,
        'shlex': shlex,
        'time': time,
        'transcript_has_route_delivery': transcript_has_route_delivery,
    }, daemon, root, pinned_case, report, chat_id=chat_id, skip_reply_bridge=skip_reply_bridge)


def run_teardown_persistence_phase(
    daemon: IsolatedDaemon,
    root: Path,
    cases: dict[str, HarnessCase],
    available: dict[str, bool],
    report: Report,
) -> None:
    """Teardown semantics: `mobe agent stop` is manual, permanent, and must stick.

    The differential this pins (production incident 2026-08-15: four
    historical workers revived on every daemon restart because they were
    never removed from desired state): E2E-006 proves desired workers DO
    revive; nobody proved a downed worker MUST NOT.  Both halves are
    asserted here against the same restart.
    """
    return _recovery_impl.run_teardown_persistence_phase({
        'TEARDOWN_CHECKS': TEARDOWN_CHECKS,
        'agent_record': agent_record,
        'connector_row': connector_row,
        'desired_absent': desired_absent,
        'json': json,
        'process_command': process_command,
        'target_row': target_row,
        'target_status': target_status,
        'time': time,
        'wait_running': wait_running,
    }, daemon, root, cases, available, report)


# -- main --------------------------------------------------------------------


def preflight_binaries(report: Report) -> dict[str, bool]:
    return _configuration_impl.preflight_binaries({'shutil': shutil}, report)


def preflight_lark(report: Report) -> tuple[str, str] | None:
    """Return (test-App secret, live p2p chat id), else None."""
    return _lark_auth_impl.preflight_lark({'LARK_APP_NAME': LARK_APP_NAME, 'LARK_CLI': LARK_CLI, 'LARK_SECRET_PATH': LARK_SECRET_PATH, 'load_test_app_secret': load_test_app_secret, 'os': os, 'resolve_bot_dm_chat_id': resolve_bot_dm_chat_id, 'subprocess': subprocess, 'verify_lark_user': verify_lark_user}, report)


def main() -> int:
    return _scenario_impl.main({
        'DRIVER': DRIVER,
        'HARNESS_CHECKS': HARNESS_CHECKS,
        'HarnessCase': HarnessCase,
        'IsolatedDaemon': IsolatedDaemon,
        'ModelPrerequisite': ModelPrerequisite,
        'LARK_AGENT_ATTACHMENT_CHECKS': LARK_AGENT_ATTACHMENT_CHECKS,
        'LARK_BRIDGE_CHECKS': LARK_BRIDGE_CHECKS,
        'LARK_CHECKS': LARK_CHECKS,
        'LIVENESS_CHECKS': LIVENESS_CHECKS,
        'MODEL_SWITCH_CHECKS': MODEL_SWITCH_CHECKS,
        'MORPH_CHECKS': MORPH_CHECKS,
        'Path': Path,
        'Report': Report,
        'SKILL_CHECKS': SKILL_CHECKS,
        'TEARDOWN_CHECKS': TEARDOWN_CHECKS,
        '__doc__': __doc__,
        '__file__': __file__,
        'argparse': argparse,
        'fifo_checks': fifo_checks,
        'git_workspace': git_workspace,
        'model_under_test': model_under_test,
        'program_folder': program_folder,
        'stage_private_hc': stage_private_hc,
        'mobe_executable': mobe_executable,
        'preflight_binaries': preflight_binaries,
        'preflight_lark': preflight_lark,
        'run_harness_case': run_harness_case,
        'run_fifo_phase': run_fifo_phase,
        'run_lark_phase': run_lark_phase,
        'run_liveness_phase': run_liveness_phase,
        'run_model_switch_phase': run_model_switch_phase,
        'run_morph_phase': run_morph_phase,
        'run_skill_probe_phase': run_skill_probe_phase,
        'run_teardown_persistence_phase': run_teardown_persistence_phase,
        'short_temp_root': short_temp_root,
        'teardown_guard': teardown_guard,
        'tempfile': tempfile,
        'write_channel_config': write_channel_config,
        'write_probe_skill': write_probe_skill,
    })


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, OSError, KeyError, ValueError) as error:
        print(f"RESULT FAIL {SCENARIO} runner {error}")
        raise SystemExit(1) from error
