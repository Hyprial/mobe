# Decision record (file header; no inline comments by repository rule):
# - A terminal lets its user begin another conversation, and a new model or
#   harness gets a new directory below ``model-launch``.  Only the recorded
#   transcript travels from there and the source home is deleted, so
#   ``other_transcripts`` finds every conversation the move would lose, in any of
#   these directories and of any age.  Codex also has ``archived_sessions``.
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


def other_transcripts(spec, home):
    """The bound conversations in the home, without the one that moves."""

    launches = home / "model-launch"
    found = [
        path
        for path in launches.glob("*/claude/projects/*/*.jsonl")
        if re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path.stem)
    ]
    found += (
        path
        for path in launches.glob("*/*sessions/**/rollout-*.jsonl")
        if not _is_subagent_rollout(path)
    )
    found += launches.glob("*/sessions/*.jsonl")
    ref = spec.session_ref
    if spec.model_binding is not None and ref:
        from mobe.core.edge.adapters.harness.pi.interface import pi_session_id

        root = binding_directory(spec, home)
        ending = {
            "claude": f"{ref}.jsonl",
            "codex": f"-{ref}.jsonl",
            "pi": f"_{pi_session_id(ref)}.jsonl",
        }[spec.harness]
        moves = [
            path
            for path in found
            if path.relative_to(launches).parts[0] == root.name
            and path.name.endswith(ending)
        ]
        if len(moves) == 1:
            found.remove(moves[0])
    return sorted(set(found))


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
