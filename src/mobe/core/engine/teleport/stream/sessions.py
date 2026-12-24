# Decision record (file header; no inline comments by repository rule):
# - A terminal lets its user begin another conversation, and the launch row does
#   not follow.  Only the recorded transcript travels from a binding's
#   directory and the source home is deleted, so ``newer_transcript`` finds a
#   conversation the move would lose.  Newer means a later modification time.
# - Sub-agent transcripts are not conversations of the user: Claude names them
#   other than by a session UUID, Codex marks them in the first line's source.
#   A file that cannot be classified counts as a conversation.
"""Carry the selected logical binding's transcript independently of its local projection."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath

from mobe.core.engine.transfer.archive import session_files
from mobe.core.runtime.ports.interface import AgentRuntimeContext, binding_directory
from mobe.kernel import read_private_file, write_private_file_atomic

TRANSCRIPT = "state/teleport-transcript.jsonl"


def _safe_id(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+", value)
        or value in {".", ".."}
    ):
        raise ValueError("Invalid native session identifier")
    return value


def _is_subagent_rollout(path):
    try:
        with path.open("rb") as stream:
            source = json.loads(stream.readline())["payload"]["source"]
    except (ValueError, KeyError, TypeError):
        return False
    return isinstance(source, dict) and "subagent" in source


def _conversations(spec, home):
    """The binding's conversations with their times, and those that are the recorded one."""

    root = binding_directory(spec, home)
    ref = spec.session_ref
    if spec.harness == "claude":
        found = [
            path
            for path in (root / "claude/projects").glob("*/*.jsonl")
            if re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path.stem)
        ]
        recorded = f"{ref}.jsonl"
    elif spec.harness == "codex":
        found = [
            path
            for path in (root / "sessions").rglob("rollout-*.jsonl")
            if not _is_subagent_rollout(path)
        ]
        recorded = f"-{ref}.jsonl"
    elif spec.harness == "pi":
        from mobe.core.edge.adapters.harness.pi.interface import pi_session_id

        found = list((root / "sessions").glob("*.jsonl"))
        recorded = f"_{pi_session_id(ref)}.jsonl" if ref else ""
    else:
        raise ValueError("Unsupported transcript format")
    times = {path: path.stat().st_mtime_ns for path in found}
    return times, [path for path in times if ref and path.name.endswith(recorded)]


def recorded_transcript_saved(spec, home):
    """Whether the recorded conversation of the binding has a file."""

    return bool(_conversations(spec, home)[1])


def newer_transcript(spec, home):
    """The newest conversation of the binding, when it is not the recorded one."""

    times, recorded = _conversations(spec, home)
    kept = max((times[path] for path in recorded), default=-1)
    others = [path for path, when in times.items() if when > kept]
    return max(others, key=times.__getitem__, default=None)


def pi_conversation_saved(spec, home):
    """Whether Pi has written the recorded conversation, wherever its sign-in keeps it."""

    if not spec.session_ref:
        return False
    if spec.model_binding is not None:
        root = binding_directory(spec, home) / "sessions"
    else:
        root = AgentRuntimeContext.session_root_for(home, "pi")
    try:
        session_files.pi_session_file_in_dir(root, spec.session_ref)
    except session_files.SessionFileNotFound:
        return False
    return True


def export_transcript(spec, home):
    root = binding_directory(spec, home)
    ref = spec.session_ref
    if not ref:
        return {}, {}
    if spec.harness == "claude":
        projects = root / "claude/projects"
        path = session_files.claude_session_file_in_session_root(
            projects, spec.cwd or str(home / "workspace"), _safe_id(ref)
        )
        location = {}
    elif spec.harness == "codex":
        path = session_files.codex_rollout_file_in_session_root(
            root / "sessions", _safe_id(ref)
        )
        location = {"rollout": path.relative_to(root / "sessions").as_posix()}
    elif spec.harness == "pi":
        path = session_files.pi_session_file_in_dir(root / "sessions", ref)
        location = {"filename": path.name}
    else:
        raise ValueError("Unsupported transcript format")
    if path.resolve(strict=True) != path or not path.is_relative_to(root):
        raise ValueError("Session transcript outside the binding directory")
    data, _ = read_private_file(path, mode=path.stat().st_mode & 0o777)
    return location, {TRANSCRIPT: (data, 0o600)}


def install_transcript(spec, home, location):
    root = binding_directory(spec, home)
    ref = spec.session_ref
    if not ref:
        return
    data, _ = read_private_file(home / TRANSCRIPT)
    if spec.harness == "claude":
        target = session_files.claude_session_target_in_session_root(
            root / "claude/projects", spec.cwd, _safe_id(ref)
        )
    elif spec.harness == "codex":
        relative = PurePosixPath(location["rollout"])
        if (
            len(relative.parts) != 4
            or not re.fullmatch(r"\d{4}/\d{2}/\d{2}", relative.parent.as_posix())
            or not re.fullmatch(r"rollout-[a-zA-Z0-9._:-]+\.jsonl", relative.name)
            or not relative.name.endswith("-" + _safe_id(ref) + ".jsonl")
        ):
            raise ValueError("Invalid rollout location")
        target = root / "sessions" / relative
    elif spec.harness == "pi":
        from mobe.core.edge.adapters.harness.pi.interface import pi_session_id

        name = location["filename"]
        native_id = pi_session_id(ref)
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]+\.jsonl", name) or not name.endswith(
            f"_{native_id}.jsonl"
        ):
            raise ValueError("Invalid Pi transcript location")
        line, sep, rest = data.partition(b"\n")
        header = json.loads(line)
        if header.get("type") != "session" or header.get("id") != native_id:
            raise ValueError("Invalid Pi session header")
        header["cwd"] = spec.cwd
        data = (
            json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
            + sep
            + rest
        )
        target = root / "sessions" / name
    else:
        raise ValueError("Unsupported transcript format")
    if target.resolve() != target or not target.is_relative_to(root):
        raise ValueError("Invalid target transcript location")
    write_private_file_atomic(target, data, exclusive=True)
    (home / TRANSCRIPT).unlink()


def prepare_native_session(harness: str, home, cwd, session_ref: str | None) -> None:
    """Repoint a native Pi transcript's header cwd to the landed workspace."""

    if harness != "pi" or not session_ref:
        return
    session_dir = AgentRuntimeContext.session_root_for(home, "pi")
    path = session_files.pi_session_file_in_dir(session_dir, session_ref)
    if path.resolve(strict=True) != path or not path.is_relative_to(session_dir):
        raise ValueError("Session transcript outside the native session directory")
    data, _ = read_private_file(path, mode=path.stat().st_mode & 0o777)
    line, sep, rest = data.partition(b"\n")
    header = json.loads(line)
    if not isinstance(header, dict) or header.get("type") != "session":
        raise ValueError("Invalid Pi session header")
    header["cwd"] = str(cwd)
    updated = (
        json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
        + sep
        + rest
    )
    write_private_file_atomic(path, updated)
